"""Real PostgreSQL policy publication, first-claim races and HTTP boundaries.

Only POLICY_CONFIGURATION_TEST_DATABASE_URL (a disposable database) is used.
Each module owns a random schema and drops it on completion.
"""

import importlib.util
import json
import os
import queue
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from app import deps as deps_module
from app.db import Base, get_db
from app.deps import AuthContext
from app.enums import AccessLevel, ProjectRole, ResourceType, RunStatus
from app.error_handlers import register_error_handlers
from app.middleware import RequestContextMiddleware
from app.models import (
    ApiToken,
    AuditEvent,
    CollectionSource,
    ComparisonResourceChange,
    Endpoint,
    Finding,
    FindingOccurrence,
    Project,
    ProjectMember,
    Resource,
    RunComparison,
    ScanRun,
    User,
)
from app.policy_contract import CATALOGUE_HASH, POLICY_IDS, configuration_hash, default_configuration
from app.policy_models import PolicyEvaluationSnapshot, ProjectPolicyConfiguration, ProjectPolicyRevision
from app.routers import policy_configuration as router_module
from app.security import hash_external_token, make_access_token
from app.services.policy_configuration import current_configuration, publish_configuration
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "worker"))
from worker.policy_configuration import freeze_policy_snapshot

from worker import monitoring


@pytest.fixture(scope="module")
def pg_engine():
    url = os.getenv("POLICY_CONFIGURATION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("POLICY_CONFIGURATION_TEST_DATABASE_URL is not configured")
    schema = f"policy_contract_{uuid.uuid4().hex}"
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"},
                           execution_options={"schema_translate_map": {None: schema}})
    try:
        # Exercise the actual migration for new tables/triggers, rather than a
        # metadata-only approximation of immutable history.
        Base.metadata.create_all(engine, tables=[table for table in Base.metadata.tables.values() if table.name not in {
            "policy_configuration_runtime", "project_policy_configurations", "project_policy_revisions", "policy_evaluation_snapshots"}])
        path = Path(__file__).resolve().parents[1] / "alembic/versions/0023_policy_configuration.py"
        spec = importlib.util.spec_from_file_location("policy_migration", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.exec_driver_sql(migration.UPGRADE_SQL)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def context(pg_engine, monkeypatch):
    monkeypatch.setattr(deps_module, "_persist_api_token_last_used", lambda *_args: None)
    with Session(pg_engine, expire_on_commit=False) as db:
        project = Project(name=f"Synthetic policy project {uuid.uuid4().hex}")
        other = Project(name=f"Synthetic unrelated project {uuid.uuid4().hex}")
        user = User(email=f"{uuid.uuid4().hex}@example.test", password_hash="unused")
        db.add_all([project, other, user])
        db.flush()
        membership = ProjectMember(project_id=project.id, user_id=user.id, role=ProjectRole.ADMIN)
        db.add(membership)
        source = CollectionSource(project_id=project.id, source_key=uuid.uuid4().hex, display_name="Synthetic source", provider="smb")
        db.add(source)
        db.flush()
        run = ScanRun(project_id=project.id, source_id=source.id, name="Synthetic retained evidence", status=RunStatus.COMPLETE)
        baseline = ScanRun(project_id=project.id, source_id=source.id, name="Synthetic baseline", status=RunStatus.COMPLETE)
        foreign_run = ScanRun(project_id=other.id, name="Foreign retained evidence", status=RunStatus.COMPLETE)
        db.add_all([run, baseline, foreign_run])
        db.flush()
        endpoint = Endpoint(run_id=run.id, endpoint_key="synthetic", provider="smb")
        db.add(endpoint)
        db.flush()
        db.add_all([Resource(run_id=run.id, endpoint_id=endpoint.id, resource_type=ResourceType.SMB_SHARE,
            name=f"Evidence {index}", provider="smb", access_level=AccessLevel.READABLE,
            identity_key=str(index) * 64, access_capabilities={"create_file": {"status": "allowed"}}) for index in range(3)])
        comparison = RunComparison(project_id=project.id, source_id=source.id, baseline_run_id=baseline.id,
            current_run_id=run.id, algorithm_version="resource-evidence-v3", options_hash="a" * 64, state="complete")
        db.add(comparison)
        db.flush()
        for index, (change, structural, access, categories) in enumerate([
            ("appeared", "appeared", "not_assessed", ["structure"]),
            ("disappeared", "disappeared", "not_assessed", ["structure"]),
            ("changed", "unchanged", "changed", ["permission_evidence"]),
            ("indeterminate", "indeterminate", "indeterminate", []),
        ]):
            db.add(ComparisonResourceChange(comparison_id=comparison.id, identity_key=str(index) * 64,
                change_type=change, structural_state=structural, access_state=access, content_state="not_assessed",
                change_categories=categories, provider="smb", resource_type="smb_share", match_basis="identity",
                match_quality="strong", access_interpretation="Synthetic bounded evidence"))
        db.commit()
        auth = AuthContext(user_id=user.id, token_id=None, token_project_id=None, token_role=None,
                           token_scopes=None, session_version=user.session_version)

    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    app.include_router(router_module.router)

    def database():
        with Session(pg_engine) as session:
            try:
                yield session
            except Exception:
                session.rollback()
                raise

    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield SimpleNamespace(project=project.id, other=other.id, user=user.id, run=run.id, foreign_run=foreign_run.id,
            source=source.id, comparison=comparison.id,
            auth=auth, client=client, headers={"Authorization": "Bearer " + make_access_token(str(user.id), user.session_version)},
            engine=pg_engine)
    with Session(pg_engine) as db:
        db.delete(db.get(Project, project.id))
        db.delete(db.get(Project, other.id))
        db.delete(db.get(User, user.id))
        db.commit()


def _url(context, suffix=""):
    return f"/projects/{context.project}/policy-configuration{suffix}"


def _publish(context, **kwargs):
    with Session(context.engine) as db:
        result = publish_configuration(db, project_id=context.project, auth=context.auth,
            expected_revision=kwargs.pop("expected_revision", 0), policies=kwargs.pop("policies", []),
            note="Synthetic test", **kwargs)
        db.commit()
        return result


def _raw(context):
    connection = context.engine.raw_connection()
    return connection, connection.driver_connection


def test_real_ddl_http_publication_history_and_rollback_preserve_revisions(context):
    response = context.client.get(_url(context), headers=context.headers)
    assert response.status_code == 200
    baseline = response.json()
    assert baseline["revision"] == 0 and len(baseline["policies"]) == 7
    assert response.headers["cache-control"] == "private, no-store"
    changed = context.client.put(_url(context), headers=context.headers,
        json={"expected_revision": 0, "policies": [{"id": POLICY_IDS[0], "enabled": False, "severity": "low"}], "note": "Bounded note"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["revision"] == 1
    assert changed.json()["policies"][0]["enabled"] is False
    stale = context.client.put(_url(context), headers=context.headers, json={"expected_revision": 0})
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "POLICY_CONFIGURATION_STALE"
    rollback = context.client.post(_url(context, "/rollback"), headers=context.headers,
        json={"expected_revision": 1, "target_revision": 0})
    assert rollback.status_code == 200 and rollback.json()["revision"] == 2
    assert rollback.json()["configuration_hash"] == baseline["configuration_hash"]
    history = context.client.get(_url(context, "/history?limit=1"), headers=context.headers).json()
    assert [row["revision"] for row in history["items"]] == [2]
    assert history["next_cursor"] == "2"
    page2 = context.client.get(_url(context, "/history?limit=1&cursor=2"), headers=context.headers).json()
    assert page2["items"][0]["policies"][0]["enabled"] is False
    assert page2["next_cursor"] is None
    with Session(context.engine) as db:
        assert db.scalar(select(func.count()).select_from(ProjectPolicyRevision).where(ProjectPolicyRevision.project_id == context.project)) == 2
        audits = db.scalars(select(AuditEvent).where(AuditEvent.project_id == context.project,
            AuditEvent.object_type == "policy_configuration").order_by(AuditEvent.id)).all()
        assert [row.action for row in audits] == ["POLICY_CONFIGURATION_UPDATED", "POLICY_CONFIGURATION_ROLLED_BACK"]
        assert [row.metadata_json["revision"] for row in audits] == [1, 2]
        assert all("configuration" not in row.metadata_json and "note" not in row.metadata_json for row in audits)
        with pytest.raises(DBAPIError) as immutable:
            db.execute(update(ProjectPolicyRevision).where(ProjectPolicyRevision.project_id == context.project).values(note="rewritten"))
        assert immutable.value.orig.sqlstate == "P0001"
        assert immutable.value.orig.diag.message_primary == "Policy history is immutable"
        db.rollback()


@pytest.mark.parametrize("role", list(ProjectRole))
@pytest.mark.parametrize("scope", ["read:findings", "read:*", "read:inventory"])
def test_real_token_read_scope_project_boundary_and_no_token_mutations(context, role, scope):
    raw = "synthetic_" + uuid.uuid4().hex
    with Session(context.engine) as db:
        db.add(ApiToken(project_id=context.project, user_id=context.user, token_hash=hash_external_token(raw),
                        name="Synthetic read token", role=role, scopes=[scope]))
        db.commit()
    headers = {"Authorization": "Bearer " + raw}
    for suffix in ["", "/history"]:
        response = context.client.get(_url(context, suffix), headers=headers)
        assert response.status_code == (403 if scope == "read:inventory" else 200)
    foreign = context.client.get(f"/projects/{context.other}/policy-configuration", headers=headers)
    assert foreign.status_code == 403
    for method, suffix, body in [("put", "", {"expected_revision": 0}),
        ("post", "/rollback", {"expected_revision": 0, "target_revision": 0}),
        ("post", "/preview", {"subject": {"kind": "run", "id": str(context.run)}})]:
        assert getattr(context.client, method)(_url(context, suffix), headers=headers, json=body).status_code == 403


@pytest.mark.parametrize("role", list(ProjectRole))
def test_real_session_write_role_matrix(context, role):
    with Session(context.engine) as db:
        db.execute(update(ProjectMember).where(ProjectMember.project_id == context.project).values(role=role))
        db.commit()
    response = context.client.put(_url(context), headers=context.headers, json={"expected_revision": 0})
    assert response.status_code == (200 if role == ProjectRole.ADMIN else 403)


def test_preview_is_bounded_nonmutating_foreign_safe_and_threshold_aware(context):
    with Session(context.engine) as db:
        counts = {table: db.scalar(select(func.count()).select_from(table)) for table in [Finding, AuditEvent, ProjectPolicyRevision]}
    body = {"subject": {"kind": "run", "id": str(context.run)}, "limit": 2,
            "policies": [{"id": POLICY_IDS[2], "thresholds": {"minimum_allowed_capabilities": 2}}]}
    response = context.client.post(_url(context, "/preview"), headers=context.headers, json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    smb = next(item for item in payload["policies"] if item["id"] == POLICY_IDS[2])
    assert smb["matched"] == 0 and smb["suppressed"] == 2
    assert payload["coverage"]["truncated"] is True
    assert payload["coverage"]["complete"] is False
    assert payload["coverage"]["examined"] == 2
    body["subject"]["id"] = str(context.foreign_run)
    assert context.client.post(_url(context, "/preview"), headers=context.headers, json=body).status_code == 404
    with Session(context.engine) as db:
        for table, count in counts.items():
            assert db.scalar(select(func.count()).select_from(table)) == count


def test_preview_oversized_json_remains_unknown_before_decoding(context):
    with Session(context.engine) as db:
        db.execute(update(Resource).where(Resource.run_id == context.run).values(access_capabilities={"untrusted": "x" * 20000}))
        db.commit()
    response = context.client.post(_url(context, "/preview"), headers=context.headers,
        json={"subject": {"kind": "run", "id": str(context.run)}})
    assert response.status_code == 200
    assert response.json()["coverage"]["oversized_rows"] == 3
    assert "x" * 100 not in response.text
    assert all(item["unknown"] == 3 for item in response.json()["policies"][:3])


def test_first_claim_snapshot_reuses_exact_configuration_and_rejects_foreign_subject(context):
    _publish(context, policies=[{"id": POLICY_IDS[0], "enabled": False}])
    raw, conn = _raw(context)
    try:
        snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
        conn.commit()
        assert snapshot["revision"] == 1 and snapshot["legacy_default"] is False
        _publish(context, expected_revision=1, policies=[{"id": POLICY_IDS[0], "enabled": True}])
        assert freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run)) == snapshot
        conn.rollback()
        with pytest.raises(ValueError, match="belong"):
            freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.foreign_run))
        conn.rollback()
        with pytest.raises(psycopg.Error) as immutable:
            conn.execute("UPDATE policy_evaluation_snapshots SET configuration_revision=7 WHERE id=%s", (snapshot["id"],))
        assert immutable.value.sqlstate == "P0001"
        assert immutable.value.diag.message_primary == "Policy history is immutable"
        conn.rollback()
    finally:
        raw.close()


def test_legacy_cutover_uses_defaults_without_rewriting_history(context):
    with Session(context.engine) as db:
        db.execute(update(ScanRun).where(ScanRun.id == context.run).values(created_at=datetime.now(tz=UTC) - timedelta(days=1)))
        db.commit()
    _publish(context, policies=[{"id": POLICY_IDS[0], "enabled": False}])
    raw, conn = _raw(context)
    try:
        snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
        conn.commit()
        assert snapshot["legacy_default"] is True and snapshot["revision"] == 0
        assert snapshot["configuration"] == default_configuration()
    finally:
        raw.close()


def _wait_for_lock(engine, pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with engine.connect() as observer:
            waiting = observer.execute(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}).scalar()
        if waiting == "Lock":
            return
        time.sleep(0.01)
    pytest.fail("synthetic second connection did not reach the expected row-lock wait")


@pytest.mark.parametrize("revocation", ["session", "membership"])
def test_publisher_rechecks_actual_second_connection_revocation_after_lock_wait(context, revocation):
    _publish(context)
    # Keep an initial-auth User in the waiting session's identity map. A stale
    # db.get() must not authorize the later publication.
    waiting = Session(context.engine)
    loaded_user = waiting.get(User, context.user)
    assert loaded_user.session_version == context.auth.session_version
    pid = waiting.scalar(text("SELECT pg_backend_pid()"))
    with Session(context.engine) as holder:
        holder.execute(select(ProjectPolicyConfiguration).where(ProjectPolicyConfiguration.project_id == context.project).with_for_update()).scalar_one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(publish_configuration, waiting, project_id=context.project, auth=context.auth,
                expected_revision=1, policies=[], note="Must not publish")
            _wait_for_lock(context.engine, pid)
            if revocation == "session":
                holder.execute(update(User).where(User.id == context.user).values(session_version=2))
            else:
                holder.execute(update(ProjectMember).where(ProjectMember.project_id == context.project).values(role=ProjectRole.VIEWER))
            holder.commit()
            with pytest.raises(HTTPException) as exc:
                future.result(timeout=5)
            assert exc.value.status_code == (401 if revocation == "session" else 403)
    waiting.rollback()
    waiting.close()
    with Session(context.engine) as db:
        assert current_configuration(db, context.project)[1] == 1


def test_first_claim_waits_for_publisher_and_later_claims_reuse_snapshot(context):
    _publish(context)
    raw, worker = _raw(context)
    pid = worker.execute("SELECT pg_backend_pid()").fetchone()[0]
    try:
        with Session(context.engine) as publisher:
            publisher.execute(select(ProjectPolicyConfiguration).where(ProjectPolicyConfiguration.project_id == context.project).with_for_update()).scalar_one()
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(freeze_policy_snapshot, worker, project_id=str(context.project), run_id=str(context.run))
                _wait_for_lock(context.engine, pid)
                publish_configuration(publisher, project_id=context.project, auth=context.auth, expected_revision=1,
                    policies=[{"id": POLICY_IDS[0], "enabled": False}], note="Concurrent publication")
                publisher.commit()
                snapshot = future.result(timeout=5)
                worker.commit()
        assert snapshot["revision"] == 2 and snapshot["configuration"]["policies"][0]["enabled"] is False
        other_raw, other_worker = _raw(context)
        try:
            assert freeze_policy_snapshot(other_worker, project_id=str(context.project), run_id=str(context.run)) == snapshot
            other_worker.commit()
        finally:
            other_raw.close()
        with Session(context.engine) as db:
            assert db.scalar(select(func.count()).select_from(PolicyEvaluationSnapshot).where(PolicyEvaluationSnapshot.run_id == context.run)) == 1
    finally:
        raw.close()


def test_actual_simultaneous_first_claims_converge_on_one_snapshot(context):
    barrier = threading.Barrier(2)

    def claim():
        raw, conn = _raw(context)
        try:
            barrier.wait(timeout=5)
            snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
            conn.commit()
            return snapshot
        finally:
            raw.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        one, two = [future.result(timeout=5) for future in [executor.submit(claim), executor.submit(claim)]]
    assert one == two


def _runtime():
    from app.policy_contract import POLICY_BY_ID
    runtime = monitoring.MonitoringRuntime(policies=POLICY_BY_ID, consumer_name="synthetic-test", evaluation_batch_size=2,
        write_audit=lambda *_args, **_kwargs: None, provider=lambda context: context.get("provider", "smb"),
        checkpoint=lambda **_kwargs: None,
        upsert=lambda conn, **kwargs: monitoring.upsert_finding(conn, runtime=runtime, **kwargs),
        resolve=lambda conn, **kwargs: monitoring.resolve_absent_state_findings(conn, runtime=runtime, **kwargs),
        persist=lambda conn, run_id, progress: monitoring.persist_finding_evaluation_progress(conn, run_id, progress, runtime=runtime))
    return runtime


def test_native_worker_retains_configuration_provenance_and_immutable_occurrences(context):
    _publish(context, policies=[{"id": POLICY_IDS[2], "severity": "low"}])
    raw, conn = _raw(context)
    try:
        snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
        conn.commit()
        result = monitoring.evaluate_run_findings(conn, runtime=_runtime(), project_id=str(context.project),
            source_id=str(context.source), run_id=str(context.run), policy_snapshot=snapshot)
        conn.commit()
        assert result["observed"] == 3
        first_occurrences = conn.execute("SELECT id,evidence FROM finding_occurrences ORDER BY id").fetchall()
        assert all(row[1]["policy_configuration"]["revision"] == 1 for row in first_occurrences)
        assert all(row[1]["policy_configuration"]["effective_policy"]["severity"] == "low" for row in first_occurrences)
        assert conn.execute("SELECT DISTINCT severity,policy_version FROM findings").fetchall() == [("low", 1)]
        conn.commit()
        _publish(context, expected_revision=1, policies=[{"id": POLICY_IDS[2], "enabled": False, "severity": "critical"}])
        # A resumed job retains its original snapshot, severity and occurrence bytes.
        result = monitoring.evaluate_run_findings(conn, runtime=_runtime(), project_id=str(context.project),
            source_id=str(context.source), run_id=str(context.run), policy_snapshot=snapshot)
        conn.commit()
        assert result["observed"] == 3  # cumulative durable progress, not three new occurrences
        assert conn.execute("SELECT id,evidence FROM finding_occurrences ORDER BY id").fetchall() == first_occurrences
        assert conn.execute("SELECT DISTINCT severity,policy_version FROM findings").fetchall() == [("low", 1)]
        conn.commit()
    finally:
        raw.close()


@pytest.mark.parametrize("override", [{"enabled": False}, {"thresholds": {"minimum_allowed_capabilities": 2}}])
def test_native_disabled_or_threshold_suppressed_policy_never_resolves_old_finding(context, override):
    raw, conn = _raw(context)
    try:
        snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
        conn.commit()
        monitoring.evaluate_run_findings(conn, runtime=_runtime(), project_id=str(context.project),
            source_id=str(context.source), run_id=str(context.run), policy_snapshot=snapshot)
        conn.commit()
        _publish(context, policies=[{"id": POLICY_IDS[2], **override}])
        with Session(context.engine) as db:
            run = ScanRun(project_id=context.project, source_id=context.source, status=RunStatus.COMPLETE,
                name="Later authoritative empty scope", collection_context={"provider": "smb", "metadata": {"structural_complete": True}})
            db.add(run)
            db.commit()
            run_id = str(run.id)
        new_snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), run_id=run_id)
        conn.commit()
        result = monitoring.evaluate_run_findings(conn, runtime=_runtime(), project_id=str(context.project),
            source_id=str(context.source), run_id=run_id, policy_snapshot=new_snapshot)
        conn.commit()
        assert result == {"observed": 0, "resolved": 0}
        assert conn.execute("SELECT DISTINCT status FROM findings WHERE project_id=%s", (str(context.project),)).fetchall() == [("open",)]
        conn.commit()
    finally:
        raw.close()


def test_native_comparison_preview_and_worker_share_all_four_event_policies(context):
    response = context.client.post(_url(context, "/preview"), headers=context.headers,
        json={"subject": {"kind": "comparison", "id": str(context.comparison)}})
    assert response.status_code == 200, response.text
    assert [row["matched"] for row in response.json()["policies"]] == [0, 0, 0, 1, 1, 1, 1]
    _publish(context, policies=[{"id": POLICY_IDS[3], "enabled": False}, {"id": POLICY_IDS[4], "severity": "medium"}])
    raw, conn = _raw(context)
    try:
        snapshot = freeze_policy_snapshot(conn, project_id=str(context.project), comparison_id=str(context.comparison))
        conn.commit()
        cursor = observed = 0
        while True:
            count, cursor, more = monitoring.evaluate_comparison_findings(conn, runtime=_runtime(),
                comparison_id=str(context.comparison), project_id=str(context.project), source_id=str(context.source),
                current_run_id=str(context.run), after_id=cursor, limit=1, policy_snapshot=snapshot)
            conn.commit()
            observed += count
            if not more:
                break
        assert observed == 3
        with Session(context.engine) as db:
            occurrences = db.scalars(select(FindingOccurrence).join(Finding).where(Finding.project_id == context.project)).all()
            assert {row.policy_id for row in occurrences} == set(POLICY_IDS[4:])
            assert all(row.policy_version == 1 and row.evidence["policy_configuration"]["revision"] == 1 for row in occurrences)
    finally:
        raw.close()


def test_preview_rechecks_revoked_session_after_evidence_query_on_second_connection(context):
    fired = []

    def revoke(_connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "FROM resources WHERE run_id=" in statement and not fired:
            fired.append(True)
            with context.engine.begin() as revoker:
                revoker.execute(update(User).where(User.id == context.user).values(session_version=2))

    event.listen(context.engine, "after_cursor_execute", revoke)
    try:
        response = context.client.post(_url(context, "/preview"), headers=context.headers,
            json={"subject": {"kind": "run", "id": str(context.run)}})
    finally:
        event.remove(context.engine, "after_cursor_execute", revoke)
    assert fired == [True]
    assert response.status_code == 401
    assert "policies" not in response.json()


def test_two_real_publishers_with_same_expected_revision_have_one_winner(context):
    _publish(context)
    barrier = threading.Barrier(2)

    def publish(severity):
        with Session(context.engine) as db:
            barrier.wait(timeout=5)
            try:
                result = publish_configuration(db, project_id=context.project, auth=context.auth, expected_revision=1,
                    policies=[{"id": POLICY_IDS[0], "severity": severity}], note="Concurrent edit")
                db.commit()
                return result["revision"]
            except HTTPException as exc:
                db.rollback()
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = [future.result(timeout=5) for future in [executor.submit(publish, "low"), executor.submit(publish, "high")]]
    assert sorted(results) == [2, 409]
    with Session(context.engine) as db:
        assert db.scalar(select(func.count()).select_from(ProjectPolicyRevision).where(ProjectPolicyRevision.project_id == context.project)) == 2


@pytest.mark.parametrize("method,suffix,body", [("get", "", None), ("get", "/history", None),
    ("put", "", {"expected_revision": 0}), ("post", "/rollback", {"expected_revision": 0, "target_revision": 0}),
    ("post", "/preview", {"subject": {"kind": "run", "id": str(uuid.UUID(int=1))}})])
def test_policy_http_routes_require_authentication_and_return_private_errors(context, method, suffix, body):
    kwargs = {"json": body} if body is not None else {}
    response = getattr(context.client, method)(_url(context, suffix), **kwargs)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "private, no-store"


def test_current_finding_pointer_and_severity_survive_non_authoritative_historical_observation(context):
    _publish(context, policies=[{"id": POLICY_IDS[3], "severity": "low"}])
    raw, conn = _raw(context)
    try:
        first = freeze_policy_snapshot(conn, project_id=str(context.project), comparison_id=str(context.comparison))
        kwargs = dict(project_id=str(context.project), source_id=str(context.source), policy_id=POLICY_IDS[3],
            subject_key="stable-subject", resource_identity_key="stable-subject", resource_type="smb_share", provider="smb",
            resource_name="Synthetic resource", run_id=str(context.run), comparison_id=str(context.comparison),
            evidence_state="exact", evidence={"summary": {}, "refs": {}}, policy_snapshot=first)
        finding_id, inserted, _ = monitoring.upsert_finding(conn, runtime=_runtime(), **kwargs)
        assert inserted
        conn.commit()
        _publish(context, expected_revision=1, policies=[{"id": POLICY_IDS[3], "severity": "critical"}])
        with Session(context.engine) as db:
            source_comparison = db.get(RunComparison, context.comparison)
            comparison = RunComparison(project_id=context.project, source_id=context.source,
                baseline_run_id=source_comparison.baseline_run_id, current_run_id=context.run,
                algorithm_version=source_comparison.algorithm_version, options_hash="b" * 64, state="complete")
            db.add(comparison)
            db.commit()
            second_id = str(comparison.id)
        second = freeze_policy_snapshot(conn, project_id=str(context.project), comparison_id=second_id)
        monitoring.upsert_finding(conn, runtime=_runtime(), **{**kwargs, "comparison_id": second_id,
            "policy_snapshot": second, "authoritative_state": False})
        conn.commit()
        with Session(context.engine) as db:
            current = db.get(Finding, uuid.UUID(finding_id))
            assert current.severity == "low"
            assert current.evidence["policy_configuration"]["snapshot_id"] == first["id"]
            occurrences = db.scalars(select(FindingOccurrence).where(FindingOccurrence.finding_id == current.id).order_by(FindingOccurrence.id)).all()
            assert [row.evidence["policy_configuration"]["revision"] for row in occurrences] == [1, 2]
    finally:
        raw.close()


@pytest.mark.parametrize("version,digest", [(2, CATALOGUE_HASH), (1, "f" * 64)])
def test_snapshot_unknown_catalogue_version_or_changed_metadata_fails_closed(context, version, digest):
    raw, conn = _raw(context)
    try:
        defaults = default_configuration()
        conn.execute("""INSERT INTO policy_evaluation_snapshots(id,project_id,run_id,configuration_revision,
            configuration_hash,catalogue_version,catalogue_hash,configuration,legacy_default)
            VALUES(%s,%s,%s,0,%s,%s,%s,%s::jsonb,false)""", (str(uuid.uuid4()), str(context.project),
            str(context.run), configuration_hash(defaults), version, digest, json.dumps(defaults)))
        conn.commit()
        with pytest.raises(ValueError, match="catalogue version is unsupported"):
            freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
        conn.rollback()
    finally:
        raw.close()


def test_missing_cutover_marker_stops_first_claim_without_a_default_fallback(context):
    raw, conn = _raw(context)
    try:
        conn.execute("DELETE FROM policy_configuration_runtime")
        with pytest.raises(RuntimeError, match="migration is required"):
            freeze_policy_snapshot(conn, project_id=str(context.project), run_id=str(context.run))
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM policy_evaluation_snapshots WHERE run_id=%s", (str(context.run),)).fetchone() == (0,)
        conn.rollback()
    finally:
        raw.close()


def test_authorized_publication_holds_actor_state_through_commit(context):
    writer = Session(context.engine)
    published = publish_configuration(writer, project_id=context.project, auth=context.auth, expected_revision=0,
        policies=[], note="Publication admitted before concurrent revocation")
    assert published["revision"] == 1
    pid_queue = queue.Queue()

    def revoke():
        with context.engine.begin() as revoker:
            pid_queue.put(revoker.scalar(text("SELECT pg_backend_pid()")))
            revoker.execute(update(User).where(User.id == context.user).values(session_version=2))

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(revoke)
            _wait_for_lock(context.engine, pid_queue.get(timeout=5))
            writer.commit()
            future.result(timeout=5)
    finally:
        writer.rollback()
        writer.close()


@pytest.mark.parametrize("declared", [None, "5", "40000"])
def test_policy_body_budget_applies_before_validation_even_with_false_length(context, declared):
    headers = {**context.headers, "Content-Type": "application/json"}
    if declared is not None:
        headers["Content-Length"] = declared
    response = context.client.put(_url(context), headers=headers,
        content=json.dumps({"expected_revision": 0, "note": "s" * 40000}))
    assert response.status_code == 413
    assert response.headers["cache-control"] == "private, no-store"
    assert "s" * 100 not in response.text


def test_deep_json_returns_a_structured_client_error_without_echoing_body(context):
    response = context.client.put(_url(context), headers={**context.headers, "Content-Type": "application/json"},
        content='{"expected_revision":0,"policies":' + '[' * 1200 + '"private"' + ']' * 1200 + '}')
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_request"
    assert '"private"' not in response.text
