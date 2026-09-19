import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.comparison_contract import COMPARISON_ALGORITHM_VERSION
from app.db import get_db
from app.deps import AuthContext, get_auth_context
from app.enums import ErrorSeverity, ProjectRole, RunStatus
from app.error_handlers import register_error_handlers
from app.models import CollectionSource, Endpoint, IngestError, ProjectMember, RunComparison, ScanRun
from app.routers import source_history
from app.services.source_coverage import (
    MAX_COVERAGE_RUNS,
    _run_coverage_projection,
    load_comparison_references,
    load_run_coverage_snapshots,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, event, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.sqlite.base import SQLiteCompiler
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    def jsonb_get(document, path):
        # SQLite's JSON_EXTRACT/JSON_QUOTE pair collapses true/false to 1/0.
        # Retain PostgreSQL JSONB types so strict admission tests can actually
        # distinguish a malformed numeric flag from a real boolean.
        value = json.loads(document) if document is not None else None
        for key in re.findall(r'\."([^"]*)"', path):
            value = value.get(key) if isinstance(value, dict) else None
        return json.dumps(value, separators=(",", ":"))

    def compile_jsonb_get(compiler, binary, operator, **kwargs):
        return f"jsonb_get({compiler.process(binary.left, **kwargs)}, {compiler.process(binary.right, **kwargs)})"

    monkeypatch.setattr(SQLiteCompiler, "visit_json_getitem_op_binary", compile_jsonb_get)

    @event.listens_for(engine, "connect")
    def add_byte_length(connection, _record):
        connection.create_function("octet_length", 1, lambda value: len(value.encode("utf-8")) if value is not None else None)
        connection.create_function("jsonb_get", 2, jsonb_get)

    metadata = MetaData()
    for model in (ScanRun, Endpoint, IngestError, CollectionSource, RunComparison, ProjectMember):
        columns = []
        for column in model.__table__.columns:
            column_type = JSON() if isinstance(column.type, JSONB) else column.type
            if column.primary_key and isinstance(column_type, BigInteger):
                column_type = Integer()
            columns.append(Column(column.name, column_type, primary_key=column.primary_key, nullable=column.nullable))
        Table(model.__tablename__, metadata, *columns)
    metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _source(db, *, project_id=None):
    now = datetime.now(tz=UTC)
    source = CollectionSource(
        id=uuid.uuid4(), project_id=project_id or uuid.uuid4(), source_key=uuid.uuid4().hex,
        display_name="Retained collections", provider="smb", target_scope={}, enabled=True,
        coverage={"state": "complete"}, created_at=now, updated_at=now,
    )
    db.add(source)
    db.flush()
    return source


def _context(**metadata_changes):
    return {
        "source": "network_share_collector", "provider": "smb", "collection_mode": "declared_target_inventory",
        "partial": False, "assessed_identity": "identity-fingerprint", "auth_type": "ntlm",
        "metadata": {
            "structural_complete": True, "content_complete": True, "files_included": True,
            "permissions_assessed": False, "permissions_complete": False,
            "inventory_ingest": {"status": "verified"},
            "collection": {"target_scope": {"target_count": 256}}, **metadata_changes,
        },
    }


def _run(db, source, *, summary=None, context=None, status=RunStatus.COMPLETE, created_at=None, linked=True):
    run = ScanRun(
        id=uuid.uuid4(), project_id=source.project_id, source_id=source.id if linked else None,
        name="Collection", created_at=created_at or datetime.now(tz=UTC), status=status,
        target_scope={"target_count": 256},
        summary={"endpoints": 2, "resources": 3, "items": 4, "errors": 0} if summary is None else summary,
        collection_context=_context() if context is None else context,
        ingest_progress={"monitoring_findings": {"state": "complete", "observed": 2, "resolved": 0}},
    )
    db.add(run)
    db.flush()
    return run


def _comparison(db, source, baseline, current, *, state="complete", compatibility=None,
                algorithm=COMPARISON_ALGORITHM_VERSION, created_at=None):
    comparison = RunComparison(
        id=uuid.uuid4(), project_id=source.project_id, source_id=source.id,
        baseline_run_id=baseline.id, current_run_id=current.id, algorithm_version=algorithm,
        options_hash=uuid.uuid4().hex, trigger="manual", state=state,
        compatibility={
            "status": "compatible", "reasons": [], "structural_interpretable": True,
            "content_interpretable": True, "access_interpretable": False,
        } if compatibility is None else compatibility,
        summary={"appeared": 1, "disappeared": 0, "changed": 2, "indeterminate": 0, "total": 3,
                 "exact": True, "resource_summary_exact": True, "item_churn_computed": True},
        progress={}, attempt_count=0, created_at=created_at or datetime.now(tz=UTC),
    )
    db.add(comparison)
    db.flush()
    return comparison


@pytest.fixture
def api(db, monkeypatch):
    application = FastAPI()
    application.include_router(source_history.router)
    register_error_handlers(application)
    actor_id = uuid.uuid4()
    auth = AuthContext(actor_id, None, None, None, None)
    application.dependency_overrides[get_db] = lambda: db
    application.dependency_overrides[get_auth_context] = lambda: auth
    audits = []
    monkeypatch.setattr(source_history, "write_audit_event", lambda *_args, **kwargs: audits.append(kwargs))

    def allow(project_id):
        db.add(ProjectMember(project_id=project_id, user_id=actor_id, role=ProjectRole.VIEWER))
        db.flush()

    with TestClient(application, raise_server_exceptions=False) as client:
        yield SimpleNamespace(client=client, allow=allow, auth=auth, audits=audits)


def test_shared_snapshot_uses_retained_run_evidence_and_projects_only_bounded_fields(db):
    source = _source(db)
    raw_context = _context()
    raw_context["metadata"]["collection"]["arguments"] = ["SENSITIVE-ARGUMENT-SENTINEL"]
    run = _run(db, source, context=raw_context, summary={
        "endpoints": 1, "resources": 2, "items": 3, "errors": 1,
        "_inventory_aggregate": {"payload": "EXCLUDED-AGGREGATE" * 100_000},
    })
    db.add(IngestError(
        run_id=run.id, severity=ErrorSeverity.ERROR, code="SMB_TIMEOUT",
        message="SMB connection to 192.0.2.1:445 timed out.", endpoint_key="192.0.2.1:445",
        fingerprint=uuid.uuid4().hex, created_at=datetime.now(tz=UTC),
    ))
    db.flush()
    snapshots = load_run_coverage_snapshots(db, source.project_id, [run.id, uuid.uuid4()])
    snapshot = snapshots[run.id]
    assert snapshot["counts"] == {
        "endpoints": 1, "resources": 2, "items": 3, "errors": 1,
        "actionable_issues": 0, "connection_observations": 1,
    }
    assert snapshot["expected_declared_targets"] == 256
    assert snapshot["coverage"]["state"] == "complete"
    assert snapshot["coverage"]["dimensions"]["direct_permissions"] == "not_assessed"
    assert snapshot["counts_provisional"] is False
    assert snapshot["monitoring"]["observed"] == 2
    assert "SENSITIVE-ARGUMENT-SENTINEL" not in json.dumps(snapshot)
    assert "EXCLUDED-AGGREGATE" not in json.dumps(snapshot)
    assert set(snapshots) == {run.id}
    assert load_run_coverage_snapshots(db, uuid.uuid4(), [run.id]) == {}
    assert load_run_coverage_snapshots(db, source.project_id, []) == {}
    with pytest.raises(ValueError, match="limited"):
        load_run_coverage_snapshots(db, source.project_id, [uuid.uuid4() for _ in range(MAX_COVERAGE_RUNS + 1)])
    compiled = str(select(*_run_coverage_projection()).compile(dialect=postgresql.dialect()))
    assert "octet_length" in compiled and "CASE WHEN" in compiled
    assert "scan_runs.summary," not in compiled
    assert "scan_runs.collection_context," not in compiled
    assert "scan_runs.ingest_progress," not in compiled


@pytest.mark.parametrize(("status", "expected"), [
    (RunStatus.PENDING_UPLOAD, "in_progress"), (RunStatus.UPLOADED, "in_progress"),
    (RunStatus.INGESTING, "in_progress"), (RunStatus.FAILED, "failed"),
])
def test_nonterminal_or_failed_counts_stay_provisional(db, status, expected):
    source = _source(db)
    run = _run(db, source, status=status)
    snapshot = load_run_coverage_snapshots(db, source.project_id, [run.id])[run.id]
    assert snapshot["counts_provisional"] is True
    assert snapshot["coverage"]["state"] == expected


def test_missing_oversized_and_wrongly_typed_evidence_stays_unknown(db):
    source = _source(db)
    run = _run(db, source, summary={"endpoints": False, "resources": "3", "items": -1}, context={
        "source": "x" * 100_000, "roles": ["x" * 100_000], "partial": "false",
        "metadata": {"structural_complete": "true", "content_complete": [True], "files_included": 1},
    })
    run.target_scope = {"target_count": "256"}
    db.flush()
    snapshot = load_run_coverage_snapshots(db, source.project_id, [run.id])[run.id]
    assert all(snapshot["counts"][field] is None for field in ("endpoints", "resources", "items", "errors"))
    assert snapshot["context_available"] is False
    assert snapshot["context"]["source"] is None
    assert snapshot["context"]["roles"] is None
    assert snapshot["coverage"]["state"] == "unknown"
    assert snapshot["coverage"]["structural_complete"] is None
    assert snapshot["expected_declared_targets"] is None
    assert snapshot["limitations"]


def test_permission_gaps_do_not_look_complete_or_mutate_source_health(db):
    source = _source(db)
    run = _run(db, source, context=_context(permissions_assessed=True, permissions_complete=False))
    snapshot = load_run_coverage_snapshots(db, source.project_id, [run.id])[run.id]
    assert snapshot["coverage"]["state"] == "partial"
    assert snapshot["coverage"]["dimensions"]["structural"] == "complete"
    assert snapshot["coverage"]["dimensions"]["direct_permissions"] == "partial"
    assert any("Direct permissions" in reason for reason in snapshot["coverage"]["reasons"])
    assert source.coverage == {"state": "complete"}


def test_history_keyset_and_latest_comparison_keep_actual_baseline(db, api):
    source = _source(db)
    api.allow(source.project_id)
    now = datetime.now(tz=UTC)
    baseline = _run(db, source, created_at=now - timedelta(days=3))
    intermediate = _run(db, source, created_at=now - timedelta(days=2))
    current = _run(db, source, created_at=now - timedelta(days=1))
    _run(db, source, linked=False)  # Active/unlinked attempts must not be invented as source history.
    _run(db, _source(db, project_id=source.project_id))
    _comparison(db, source, intermediate, current, created_at=now - timedelta(hours=2))
    latest = _comparison(db, source, baseline, current, created_at=now - timedelta(hours=1), state="queued")
    url = f"/projects/{source.project_id}/sources/{source.id}/history"
    response = api.client.get(url, params={"limit": 1})
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["history_scope"] == "retained_source_runs"
    assert page["items"][0]["run"]["id"] == str(current.id)
    assert page["items"][0]["comparison"]["id"] == str(latest.id)
    assert page["items"][0]["comparison"]["baseline_run"]["id"] == str(baseline.id)
    assert page["items"][0]["comparison"]["state"] == "queued"
    assert page["next_cursor"]
    second = api.client.get(url, params={"limit": 1, "cursor": page["next_cursor"]}).json()
    assert second["items"][0]["run"]["id"] == str(intermediate.id)
    assert second["items"][0]["comparison"] is None
    assert any("missing comparison" in reason for reason in second["limitations"])
    assert api.audits[-1]["action"] == "SOURCE_HISTORY_VIEWED"
    assert api.client.get(url, params={"limit": 101}).status_code == 422
    assert api.client.get(url, params={"cursor": "broken"}).status_code == 400


def test_empty_retained_history_and_project_permissions_are_explicit(db, api):
    source = _source(db)
    url = f"/projects/{source.project_id}/sources/{source.id}/history"
    assert api.client.get(url).status_code == 403
    api.allow(source.project_id)
    response = api.client.get(url)
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["next_cursor"] is None
    assert any("Deleted runs" in value for value in response.json()["limitations"])
    outside = _source(db)
    assert api.client.get(f"/projects/{source.project_id}/sources/{outside.id}/history").status_code == 404
    api.auth.token_id = uuid.uuid4()
    api.auth.token_project_id = source.project_id
    api.auth.token_role = ProjectRole.VIEWER
    api.auth.token_scopes = ["read:sources", "read:runs"]
    assert api.client.get(url).status_code == 403
    api.auth.token_scopes.append("read:inventory")
    assert api.client.get(url).status_code == 200


def test_source_run_reference_projects_only_scalars_and_preserves_status(db, api, monkeypatch):
    source = _source(db)
    api.allow(source.project_id)
    run = _run(db, source, status=RunStatus.INGESTING, summary={
        "_inventory_aggregate": {"excluded": "x" * 300_000},
    }, context={"excluded_context": "x" * 300_000})
    statements = []
    execute = db.execute

    def record(statement, *args, **kwargs):
        if "scan_runs" in str(statement):
            statements.append(statement)
        return execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", record)
    url = f"/projects/{source.project_id}/sources/{source.id}/runs/{run.id}"
    response = api.client.get(url)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert set(payload) == {"id", "source_id", "name", "status", "created_at"}
    assert payload["id"] == str(run.id) and payload["source_id"] == str(source.id)
    assert payload["status"] == "INGESTING"
    assert payload["created_at"] == run.created_at.isoformat()
    assert len(statements) == 1
    assert list(statements[0].selected_columns.keys()) == ["id", "source_id", "name", "status", "created_at"]
    assert api.audits[-1]["action"] == "SOURCE_RUN_REFERENCE_VIEWED"


def test_source_run_reference_enforces_membership_source_project_retention_and_scopes(db, api):
    source = _source(db)
    run = _run(db, source)
    url = f"/projects/{source.project_id}/sources/{source.id}/runs/{run.id}"
    assert api.client.get(url).status_code == 403
    api.allow(source.project_id)
    assert api.client.get(url).status_code == 200
    other_source = _source(db, project_id=source.project_id)
    assert api.client.get(f"/projects/{source.project_id}/sources/{other_source.id}/runs/{run.id}").status_code == 404
    outside = _run(db, _source(db))
    assert api.client.get(f"/projects/{source.project_id}/sources/{source.id}/runs/{outside.id}").status_code == 404
    unlinked = _run(db, source, linked=False)
    assert api.client.get(f"/projects/{source.project_id}/sources/{source.id}/runs/{unlinked.id}").status_code == 404
    api.auth.token_id = uuid.uuid4()
    api.auth.token_project_id = source.project_id
    api.auth.token_role = ProjectRole.VIEWER
    api.auth.token_scopes = ["read:sources", "read:runs"]
    assert api.client.get(url).status_code == 403
    api.auth.token_scopes.append("read:inventory")
    assert api.client.get(url).status_code == 200
    db.delete(run)
    db.commit()
    assert api.client.get(url).status_code == 404


def test_reduced_collection_deltas_do_not_override_stored_comparison_authority(db, api):
    source = _source(db)
    api.allow(source.project_id)
    baseline = _run(db, source, summary={"endpoints": 100, "resources": 20, "items": 1000, "errors": 0})
    current = _run(db, source, summary={"endpoints": 1, "resources": 1, "items": 2, "errors": 0}, context={
        **_context(structural_complete=False), "partial": True,
    })
    compatibility = {"status": "incompatible", "reasons": ["Collection scope is incomplete."],
                     "structural_interpretable": False, "content_interpretable": False, "access_interpretable": False}
    comparison = _comparison(db, source, baseline, current, compatibility=compatibility)
    response = api.client.get(f"/projects/{source.project_id}/comparisons/{comparison.id}/coverage")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["observed_count_deltas"] == {"endpoints": -99, "resources": -19, "items": -998}
    assert payload["delta_semantics"] == "observed_inventory_counts_only"
    assert payload["compatibility"]["structural_interpretable"] is False
    assert payload["conclusions_available"] is False
    assert payload["current"]["coverage"]["state"] == "partial"
    assert api.audits[-1]["action"] == "COMPARISON_COVERAGE_VIEWED"


@pytest.mark.parametrize(("state", "algorithm", "expected"), [
    ("complete", COMPARISON_ALGORITHM_VERSION, True),
    ("queued", COMPARISON_ALGORITHM_VERSION, False),
    ("failed", COMPARISON_ALGORITHM_VERSION, False),
    ("complete", "obsolete-v1", False),
])
def test_comparison_coverage_marks_preliminary_failed_and_legacy_authority(db, api, state, algorithm, expected):
    source = _source(db)
    api.allow(source.project_id)
    comparison = _comparison(db, source, _run(db, source), _run(db, source), state=state, algorithm=algorithm)
    response = api.client.get(f"/projects/{source.project_id}/comparisons/{comparison.id}/coverage")
    assert response.status_code == 200, response.text
    assert response.json()["conclusions_available"] is expected
    assert response.json()["comparison_state"] == state
    assert response.json()["algorithm"]["version"] == algorithm


def test_unavailable_cross_project_baseline_and_oversized_compatibility_fail_closed(db, api):
    source = _source(db)
    api.allow(source.project_id)
    outside = _run(db, _source(db))
    current = _run(db, source, summary={})
    comparison = _comparison(db, source, outside, current, compatibility={"status": "compatible", "reasons": ["x" * 100_000]})
    references = load_comparison_references(db, source.project_id, [comparison.id])
    assert references[comparison.id]["baseline_run"] is None
    assert references[comparison.id]["compatibility_available"] is False
    assert load_comparison_references(db, uuid.uuid4(), [comparison.id]) == {}
    response = api.client.get(f"/projects/{source.project_id}/comparisons/{comparison.id}/coverage")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["baseline"] is None
    assert payload["conclusions_available"] is False
    assert all(value is None for value in payload["observed_count_deltas"].values())
    assert payload["compatibility"]["status"] == "unknown"
    assert outside.name not in json.dumps(payload["baseline"])
    assert api.client.get(f"/projects/{source.project_id}/comparisons/{uuid.uuid4()}/coverage").status_code == 404


def test_history_database_failure_is_unavailable_not_empty_history(db, api, monkeypatch):
    source = _source(db)
    api.allow(source.project_id)
    original = db.execute

    def fail_after_authorization(statement, *args, **kwargs):
        if "collection_sources" in str(statement):
            raise OperationalError("SELECT", {}, RuntimeError("dependency unavailable"))
        return original(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", fail_after_authorization)
    response = api.client.get(f"/projects/{source.project_id}/sources/{source.id}/history")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert "items" not in response.json()
