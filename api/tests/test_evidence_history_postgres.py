"""Optional real-PostgreSQL contract checks; use an isolated test database."""

import asyncio
import json
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app import deps as deps_module
from app.config import get_settings
from app.db import Base, get_db
from app.deps import AuthContext
from app.enums import AccessLevel, ProjectRole, ResourceType, RunStatus
from app.error_handlers import register_error_handlers
from app.middleware import RequestContextMiddleware
from app.models import (
    ApiToken,
    AuditEvent,
    CollectionSource,
    ComparisonItemChange,
    ComparisonResourceChange,
    Endpoint,
    Finding,
    FindingOccurrence,
    Item,
    Project,
    ProjectMember,
    RefreshToken,
    Resource,
    RunComparison,
    ScanRun,
    User,
)
from app.routers import comparisons, reports, source_history
from app.routers import runs as runs_router
from app.security import hash_external_token, make_access_token
from app.services import evidence_reports
from app.services.source_coverage import load_run_coverage_snapshots
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select, text, update
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import Request


@pytest.fixture(scope="module")
def pg_engine():
    url = os.getenv("EVIDENCE_HISTORY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("EVIDENCE_HISTORY_TEST_DATABASE_URL is not configured")
    schema = f"evidence_history_{uuid.uuid4().hex}"
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"},
                           execution_options={"schema_translate_map": {None: schema}})
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def evidence(pg_engine, monkeypatch):
    monkeypatch.setattr(evidence_reports, "SessionLocal", sessionmaker(bind=pg_engine))
    now = datetime.now(tz=UTC)
    with Session(pg_engine, expire_on_commit=False) as db:
        project = Project(name=f"Synthetic coverage review {uuid.uuid4().hex}")
        outsider = Project(name=f"Unrelated project {uuid.uuid4().hex}")
        user = User(email=f"{uuid.uuid4().hex}@example.test", password_hash="unused")
        db.add_all([project, outsider, user])
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=user.id, role=ProjectRole.VIEWER))
        source = CollectionSource(project_id=project.id, source_key=uuid.uuid4().hex,
                                  display_name="Synthetic source", provider="smb")
        db.add(source)
        db.flush()
        runs = []
        for index in range(3):
            run = ScanRun(project_id=project.id, source_id=source.id, name=f"Observation {index}",
                created_at=now + timedelta(seconds=index), status=RunStatus.COMPLETE,
                artifact_sha256="a" * 64, artifact_key="/private/artifacts/never-export",
                summary={"endpoints": 4, "resources": 10 - index * 3, "items": 100 - index * 30, "errors": 0,
                         "_inventory_aggregate": {"legacy_large_value": "z" * 200_000}},
                collection_context={"provider": "smb", "partial": index > 0,
                    "metadata": {"structural_complete": index == 0, "content_complete": index == 0,
                                 "files_included": True, "permissions_assessed": False}})
            db.add(run)
            runs.append(run)
        db.flush()
        comparison = RunComparison(project_id=project.id, source_id=source.id,
            baseline_run_id=runs[0].id, current_run_id=runs[1].id,
            algorithm_version="resource-evidence-v3", options_hash="a" * 64, state="complete",
            compatibility={"status": "incompatible", "structural_interpretable": False,
                           "access_interpretable": False, "content_interpretable": False,
                           "reasons": ["Current collection is partial"]},
            summary={"appeared": 0, "disappeared": 0, "changed": 0, "indeterminate": 1, "total": 1})
        db.add(comparison)
        db.flush()
        finding = Finding(project_id=project.id, source_id=source.id, policy_id="comparison.indeterminate",
            policy_version=1, dedupe_key=uuid.uuid4().hex, title="Coverage declined", description="Synthetic evidence",
            severity="medium", latest_run_id=runs[1].id, latest_comparison_id=comparison.id,
            evidence={"state": "indeterminate", "summary": "<script>alert('fixture')</script>",
                      "artifact_key": "/private/hidden", "password": "hidden-value"})
        db.add(finding)
        db.flush()
        db.add(FindingOccurrence(finding_id=finding.id, run_id=runs[1].id, comparison_id=comparison.id,
            occurrence_key=uuid.uuid4().hex, policy_id=finding.policy_id, policy_version=1,
            evidence_state="indeterminate", evidence={"summary": "Original observation"}))
        db.commit()
        auth = AuthContext(user_id=user.id, token_id=None, token_project_id=None, token_role=None,
                           token_scopes=None, session_version=user.session_version)
        yield SimpleNamespace(db=db, project=project, outsider=outsider, source=source, runs=runs,
                              comparison=comparison, finding=finding, auth=auth, engine=pg_engine)


@pytest.mark.parametrize("change, expected_status", [("unchanged", None), ("revoked", 401), ("scope_removed", 403), ("member_removed", 401)])
def test_upload_commit_rechecks_database_authorization_after_streaming(evidence, monkeypatch, change, expected_status):
    e = evidence
    member = e.db.get(ProjectMember, {"project_id": e.project.id, "user_id": e.auth.user_id})
    member.role = ProjectRole.OPERATOR
    token = ApiToken(
        user_id=e.auth.user_id, project_id=e.project.id, name="Synthetic uploader", role=ProjectRole.OPERATOR,
        scopes=["write:runs"], token_hash=uuid.uuid4().hex,
    )
    run = ScanRun(project_id=e.project.id, name="Synthetic pending upload", status=RunStatus.PENDING_UPLOAD)
    e.db.add_all([token, run])
    e.db.commit()
    auth = AuthContext(e.auth.user_id, token.id, e.project.id, ProjectRole.OPERATOR, ["write:runs"])
    run_id = run.id

    # Authentication precedes a long stream. An administrator changes the
    # authorization in another transaction before the pointer is committed.
    with Session(e.engine) as concurrent:
        if change == "revoked":
            concurrent.execute(update(ApiToken).where(ApiToken.id == token.id).values(revoked_at=datetime.now(tz=UTC)))
        elif change == "scope_removed":
            concurrent.execute(update(ApiToken).where(ApiToken.id == token.id).values(scopes=["read:runs"]))
        elif change == "member_removed":
            concurrent.execute(delete(ProjectMember).where(ProjectMember.project_id == e.project.id, ProjectMember.user_id == e.auth.user_id))
        concurrent.commit()
    e.db.rollback()
    deleted = []
    monkeypatch.setattr(runs_router, "SessionLocal", sessionmaker(bind=e.engine))
    monkeypatch.setattr(runs_router, "_delete_artifact_quietly", deleted.append)
    def commit_upload():
        runs_router._commit_uploaded_artifact(
            e.project.id, run_id, auth, "synthetic-unselected-artifact.ndjson", 20, "a" * 64,
            "application/x-ndjson", 100, {},
        )
    if expected_status is not None:
        with pytest.raises(HTTPException) as exc:
            commit_upload()
        assert exc.value.status_code == expected_status
    else:
        commit_upload()
    with Session(e.engine) as check:
        retained = check.get(ScanRun, run_id)
        event = check.execute(select(AuditEvent).where(AuditEvent.object_id == str(run_id))).scalar_one_or_none()
        if expected_status is None:
            assert retained.status == RunStatus.UPLOADED
            assert retained.artifact_key == "synthetic-unselected-artifact.ndjson"
            assert event.action == "ARTIFACT_UPLOADED"
        else:
            assert retained.status == RunStatus.PENDING_UPLOAD
            assert retained.artifact_key is None
            assert event is None
    assert deleted == (["synthetic-unselected-artifact.ndjson"] if expected_status is not None else [])


def test_retained_history_pages_and_deltas_do_not_assert_access_removal(evidence):
    e = evidence
    request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 123)})
    first = source_history.source_history(e.project.id, e.source.id, request, limit=2, cursor=None,
                                         db=e.db, auth=e.auth)
    second = source_history.source_history(e.project.id, e.source.id, request, limit=2, cursor=first["next_cursor"],
                                          db=e.db, auth=e.auth)
    assert [row["run"]["id"] for row in first["items"] + second["items"]] == [str(run.id) for run in reversed(e.runs)]
    assert second["next_cursor"] is None
    assert "_inventory_aggregate" not in str(first)
    coverage = source_history.comparison_coverage(e.project.id, e.comparison.id, request, db=e.db, auth=e.auth)
    assert coverage["observed_count_deltas"] == {"endpoints": 0, "resources": -3, "items": -30}
    assert coverage["conclusions_available"] is False
    assert coverage["current"]["coverage"]["state"] == "partial"
    assert coverage["compatibility"]["access_interpretable"] is False
    assert load_run_coverage_snapshots(e.db, e.outsider.id, [run.id for run in e.runs]) == {}


def test_finding_report_uses_consistent_read_only_snapshot_and_public_evidence(evidence):
    e = evidence
    with evidence_reports.report_snapshot() as snapshot:
        assert snapshot.execute(text("SHOW transaction_isolation")).scalar_one() == "repeatable read"
        assert snapshot.execute(text("SHOW transaction_read_only")).scalar_one() == "on"
        # Establish the snapshot, then concurrently change mutable lifecycle.
        assert snapshot.execute(select(Finding.revision).where(Finding.id == e.finding.id)).scalar_one() == 1
        with Session(e.engine) as concurrent:
            concurrent.execute(update(Finding).where(Finding.id == e.finding.id).values(status="acknowledged", revision=2))
            concurrent.commit()
        report = evidence_reports.build_report(snapshot, e.project.id, e.finding.id, "finding", e.auth)
        assert report["sections"]["finding"]["revision"] == 1
        assert report["sections"]["finding"]["status"] == "open"
    with evidence_reports.report_snapshot() as snapshot:
        newer = evidence_reports.build_report(snapshot, e.project.id, e.finding.id, "finding", e.auth)
        assert newer["sections"]["finding"]["revision"] == 2
        assert newer["report_id"] != report["report_id"]
    body = evidence_reports.render_html(report).decode()
    assert "&lt;script&gt;" in body and "<script>" not in body
    assert "hidden-value" not in body and "/private/" not in body
    assert report["sections"]["runs"][0]["artifact"]["sha256"] == "a" * 64
    with evidence_reports.report_snapshot() as snapshot, pytest.raises(HTTPException) as denied:
        evidence_reports.build_report(snapshot, e.outsider.id, e.finding.id, "finding", e.auth)
    assert denied.value.status_code == 403


def test_compressed_oversized_rows_are_omitted_before_decoding(evidence):
    e = evidence
    row = ComparisonResourceChange(comparison_id=e.comparison.id, identity_key="oversized", change_type="indeterminate",
        provider="smb", resource_type="smb_share", match_basis="identity", match_quality="exact",
        structural_state="indeterminate", access_state="indeterminate", content_state="indeterminate",
        access_interpretation="Partial coverage", before_snapshot={"legacy_value": "x" * 200_000})
    e.db.add(row)
    e.db.commit()
    storage, expanded = e.db.execute(text("SELECT pg_column_size(before_snapshot), octet_length(before_snapshot::text) FROM comparison_resource_changes WHERE id=:id"), {"id": row.id}).one()
    assert storage < evidence_reports.REPORT_ROW_MAX_BYTES < expanded
    with evidence_reports.report_snapshot() as snapshot:
        report = evidence_reports.build_report(snapshot, e.project.id, e.comparison.id, "comparison", e.auth)
    manifest = report["section_manifest"]["resource_changes"]
    assert manifest["included"] == 0 and manifest["unavailable"] == 1
    assert manifest["reasons"] == ["row_byte_limit"] and report["truncated"] is True


def test_item_pivots_preserve_exact_comparison_side_and_resource(evidence):
    e = evidence
    resources, items = [], []
    for run in e.runs[:2]:
        endpoint = Endpoint(run_id=run.id, endpoint_key="192.0.2.1:445")
        e.db.add(endpoint)
        e.db.flush()
        resource = Resource(run_id=run.id, endpoint_id=endpoint.id, resource_type=ResourceType.SMB_SHARE,
                            name="Finance", access_level=AccessLevel.READABLE)
        e.db.add(resource)
        e.db.flush()
        item = Item(run_id=run.id, resource_id=resource.id, path="/quarterly.txt", name="quarterly.txt", is_dir=False)
        e.db.add(item)
        e.db.flush()
        resources.append(resource)
        items.append(item)
    parent = ComparisonResourceChange(comparison_id=e.comparison.id, identity_key="finance", change_type="changed",
        provider="smb", resource_type="smb_share", match_basis="identity", match_quality="exact",
        structural_state="present", access_state="indeterminate", content_state="changed", access_interpretation="Bounded",
        before_resource_id=resources[0].id, after_resource_id=resources[1].id,
        resource_name_before="Finance", resource_name_after="Finance",
        endpoint_key_before="192.0.2.1:445", endpoint_key_after="192.0.2.1:445")
    e.db.add(parent)
    e.db.flush()
    e.db.add(ComparisonItemChange(comparison_id=e.comparison.id, resource_change_id=parent.id, identity_key="quarterly",
        change_type="metadata_changed", provider="smb", before_item_id=items[0].id, after_item_id=items[1].id,
        match_basis="path", match_quality="bounded", evidence_state="bounded",
        before_snapshot={"path": "/quarterly.txt"}, after_snapshot={"path": "/quarterly.txt"}))
    e.db.commit()
    response = comparisons.list_item_changes(e.project.id, e.comparison.id,
        Request({"type": "http", "headers": [], "client": ("127.0.0.1", 123)}),
        change_type=None, resource_change_id=parent.id, q=None, limit=100, cursor=None, db=e.db, auth=e.auth)
    change = response["items"][0]
    assert change["before"]["run_id"] == str(e.runs[0].id)
    assert change["after"]["run_id"] == str(e.runs[1].id)
    assert change["before"]["resource_id"] == resources[0].id
    assert change["after"]["resource_id"] == resources[1].id
    assert change["before"]["endpoint_key"] == "192.0.2.1:445"
    # Actual worker resource snapshots also lack run_id. Both resource and
    # item views must receive the authoritative side for inventory pivots.
    resource_response = comparisons.list_resource_changes(e.project.id, e.comparison.id,
        Request({"type": "http", "headers": [], "client": ("127.0.0.1", 123)}),
        change_type=None, provider=None, category=None, q=None, search=None, limit=100, cursor=None,
        db=e.db, auth=e.auth)
    resource_change = resource_response["items"][0]
    assert resource_change.before["run_id"] == str(e.runs[0].id)
    assert resource_change.after["run_id"] == str(e.runs[1].id)
    assert resource_change.before["resource_id"] == resources[0].id
    assert resource_change.after["resource_id"] == resources[1].id


def test_retention_keeps_occurrence_evidence_without_claiming_available_provenance(evidence):
    e = evidence
    e.db.execute(delete(ScanRun).where(ScanRun.id == e.runs[1].id))
    e.db.commit()
    with evidence_reports.report_snapshot() as snapshot:
        report = evidence_reports.build_report(snapshot, e.project.id, e.finding.id, "finding", e.auth)
    occurrence = report["sections"]["occurrences"][0]
    assert occurrence["run_id"] is None and occurrence["comparison_id"] is None
    assert occurrence["evidence"]["summary"] == "Original observation"
    assert report["sections"]["runs"] == []
    assert any("Deleted runs" in limitation for limitation in report["limitations"])
    assert report["section_manifest"]["occurrences"]["unavailable_provenance"] == 1
    assert report["truncated"] is True


def test_report_route_releases_auth_connection_before_snapshot_and_audits_generation(evidence, monkeypatch):
    e = evidence
    schema = e.engine.get_execution_options()["schema_translate_map"][None]
    engine = create_engine(e.engine.url, pool_size=1, max_overflow=0, pool_timeout=1,
                           connect_args={"options": f"-csearch_path={schema},public"},
                           execution_options={"schema_translate_map": {None: schema}})
    monkeypatch.setattr(evidence_reports, "SessionLocal", sessionmaker(bind=engine))
    released = []
    lease = SimpleNamespace(renew=lambda: True, release=lambda: released.append(True))
    monkeypatch.setattr(reports.report_admission, "acquire", lambda: lease)
    monkeypatch.setattr(reports.rate_limiter, "check", lambda *args, **kwargs: None)
    try:
        with Session(engine) as request_db:
            response = reports._download_report(e.project.id, e.finding.id, "finding", "json",
                Request({"type": "http", "headers": [], "client": ("127.0.0.1", 123)}), request_db, e.auth)
            report = json.loads(response.body)
            event = request_db.execute(select(AuditEvent).where(
                AuditEvent.project_id == e.project.id, AuditEvent.action == "EVIDENCE_REPORT_GENERATED",
            )).scalar_one()
            assert event.metadata_json["report_id"] == report["report_id"]
            assert response.headers["x-share-sentinel-report-id"] == report["report_id"]
            assert response.headers["cache-control"] == "no-store"
            assert released == []

            async def receive():
                return {"type": "http.disconnect"}

            async def send(message):
                pass

            asyncio.run(response({"type": "http"}, receive, send))
            assert released == [True]
    finally:
        engine.dispose()


@pytest.fixture
def report_http(evidence, monkeypatch):
    """Real ASGI/auth/DB chain; only Redis capacity and rate IO are substituted."""
    e = evidence
    factory = sessionmaker(bind=e.engine)
    monkeypatch.setattr(deps_module, "SessionLocal", factory)
    application = FastAPI()
    application.add_middleware(RequestContextMiddleware)
    application.include_router(reports.router)
    application.include_router(source_history.router)
    register_error_handlers(application)
    request_pids, primary_reads, leases = [], [], []

    def request_database():
        with factory() as db:
            request_pids.append(db.execute(text("SELECT pg_backend_pid()")).scalar_one())
            yield db

    application.dependency_overrides[get_db] = request_database
    monkeypatch.setattr(reports.rate_limiter, "check", lambda *_args, **_kwargs: None)

    def acquire():
        lease = SimpleNamespace(released=0)
        lease.renew = lambda: True
        lease.release = lambda: setattr(lease, "released", lease.released + 1)
        leases.append(lease)
        return lease

    monkeypatch.setattr(reports.report_admission, "acquire", acquire)
    original_load = evidence_reports._load_primary

    def load_primary(*args, **kwargs):
        primary_reads.append(args[1].__tablename__)
        return original_load(*args, **kwargs)

    monkeypatch.setattr(evidence_reports, "_load_primary", load_primary)

    def credential(*, token=False, role=ProjectRole.VIEWER, scopes=None, cookie=False):
        member = e.db.get(ProjectMember, {"project_id": e.project.id, "user_id": e.auth.user_id})
        member.role = role
        if token:
            raw = uuid.uuid4().hex + uuid.uuid4().hex
            row = ApiToken(user_id=e.auth.user_id, project_id=e.project.id, name="Synthetic report reader",
                           role=role, scopes=scopes if scopes is not None else ["read:*"],
                           token_hash=hash_external_token(raw), last_used_at=datetime.now(tz=UTC))
        else:
            row = RefreshToken(user_id=e.auth.user_id, token_hash=uuid.uuid4().hex,
                               expires_at=datetime.now(tz=UTC) + timedelta(hours=1))
        e.db.add(row)
        e.db.commit()
        if not token:
            raw = make_access_token(str(e.auth.user_id), e.auth.session_version, str(row.id))
        if cookie:
            client.cookies.set(get_settings().auth_cookie_name, raw)
            return row, {}
        return row, {"Authorization": f"Bearer {raw}"}

    def audit_count():
        with factory() as db:
            return len(db.execute(select(AuditEvent.id).where(
                AuditEvent.project_id == e.project.id, AuditEvent.action == "EVIDENCE_REPORT_GENERATED",
            )).all())

    with TestClient(application, raise_server_exceptions=False) as client:
        yield SimpleNamespace(evidence=e, client=client, credential=credential, audit_count=audit_count,
                              request_pids=request_pids, primary_reads=primary_reads, leases=leases)


def _report_url(evidence, kind, *, project_id=None, object_id=None, format="json"):
    subject = evidence.finding if kind == "finding" else evidence.comparison
    return f"/projects/{project_id or evidence.project.id}/{kind}s/{object_id or subject.id}/report?format={format}"


@pytest.mark.parametrize("kind", ["finding", "comparison"])
@pytest.mark.parametrize("change", ["version", "revoked", "missing", "expired", "unchanged"])
def test_report_http_snapshot_rechecks_session_committed_on_another_connection(report_http, monkeypatch, kind, change):
    h, e = report_http, report_http.evidence
    session, headers = h.credential()
    original_snapshot = reports.report_snapshot
    with e.engine.connect() as concurrent:
        other_pid = concurrent.execute(text("SELECT pg_backend_pid()")).scalar_one()
        concurrent.rollback()

        @contextmanager
        def changed_before_snapshot():
            # Reaching here proves the real authentication dependency and
            # initial project check already succeeded. The held connection is
            # physically different from the one used by that request.
            assert h.request_pids[-1] != other_pid
            if change == "version":
                concurrent.execute(update(User).where(User.id == e.auth.user_id).values(session_version=2))
            elif change == "missing":
                concurrent.execute(delete(RefreshToken).where(RefreshToken.id == session.id))
            elif change in {"revoked", "expired"}:
                values = ({"revoked_at": datetime.now(tz=UTC)} if change == "revoked" else
                          {"expires_at": datetime.now(tz=UTC) - timedelta(seconds=1)})
                concurrent.execute(update(RefreshToken).where(RefreshToken.id == session.id).values(**values))
            concurrent.commit()
            with original_snapshot() as snapshot:
                yield snapshot

        monkeypatch.setattr(reports, "report_snapshot", changed_before_snapshot)
        response = h.client.get(_report_url(e, kind), headers=headers)

    assert response.status_code == (200 if change == "unchanged" else 401)
    assert h.audit_count() == (1 if change == "unchanged" else 0)
    assert bool(h.primary_reads) is (change == "unchanged")
    assert len(h.leases) == 1 and h.leases[0].released == 1
    if change != "unchanged":
        assert "content-disposition" not in response.headers
        assert e.finding.title not in response.text


@pytest.mark.parametrize("kind", ["finding", "comparison"])
@pytest.mark.parametrize("change", ["revoked", "expired", "scopes", "oversized_scopes", "member_removed", "demoted"])
def test_report_http_snapshot_rechecks_current_scoped_token(report_http, monkeypatch, kind, change):
    h, e = report_http, report_http.evidence
    token, headers = h.credential(token=True, role=ProjectRole.ADMIN)
    original_snapshot = reports.report_snapshot

    @contextmanager
    def changed_before_snapshot():
        with Session(e.engine) as concurrent:
            if change == "member_removed":
                concurrent.execute(delete(ProjectMember).where(ProjectMember.project_id == e.project.id,
                                                               ProjectMember.user_id == e.auth.user_id))
            elif change == "demoted":
                concurrent.execute(update(ProjectMember).where(ProjectMember.project_id == e.project.id,
                    ProjectMember.user_id == e.auth.user_id).values(role=ProjectRole.VIEWER))
            else:
                values = {
                    "revoked": {"revoked_at": datetime.now(tz=UTC)},
                    "expired": {"expires_at": datetime.now(tz=UTC) - timedelta(seconds=1)},
                    "scopes": {"scopes": ["read:runs"]},
                    "oversized_scopes": {"scopes": ["x" * 20_000]},
                }[change]
                concurrent.execute(update(ApiToken).where(ApiToken.id == token.id).values(**values))
            concurrent.commit()
        with original_snapshot() as snapshot:
            yield snapshot

    monkeypatch.setattr(reports, "report_snapshot", changed_before_snapshot)
    response = h.client.get(_report_url(e, kind), headers=headers)
    assert response.status_code == 403
    assert h.audit_count() == 0 and h.primary_reads == []
    assert len(h.leases) == 1 and h.leases[0].released == 1
    assert e.finding.title not in response.text


@pytest.mark.parametrize("kind", ["finding", "comparison"])
@pytest.mark.parametrize("role", list(ProjectRole))
@pytest.mark.parametrize("format", ["json", "html"])
def test_report_http_session_role_matrix_preserves_safe_output(report_http, kind, role, format):
    h, e = report_http, report_http.evidence
    _, headers = h.credential(role=role, cookie=True)
    response = h.client.get(_report_url(e, kind, format=format), headers=headers)
    assert response.status_code == 200 and h.audit_count() == 1
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].endswith(f'.{format}"')
    assert "hidden-value" not in response.text and "/private/" not in response.text
    if format == "html":
        assert "<script>" not in response.text
        assert "script-src 'none'" in response.headers["content-security-policy"]
    else:
        assert response.json()["kind"] == kind
    assert len(h.leases) == 1 and h.leases[0].released == 1


@pytest.mark.parametrize("kind", ["finding", "comparison"])
@pytest.mark.parametrize("role", list(ProjectRole))
@pytest.mark.parametrize("scopes,expected", [
    ([], 403), (["read:runs"], 403), (["read:inventory"], 403),
    (["read:runs", "read:inventory"], "comparison"),
    (["read:runs", "read:inventory", "read:findings"], 200),
    (["read:*"], 200), (["admin:*"], 200), (["write:findings", "read:runs", "read:inventory"], 200),
    (["*:*"], 200), (["write:*"], 403),
])
def test_report_http_api_token_scope_matrix(report_http, kind, role, scopes, expected):
    h, e = report_http, report_http.evidence
    _, headers = h.credential(token=True, role=role, scopes=scopes)
    response = h.client.get(_report_url(e, kind), headers=headers)
    allowed = expected == 200 or expected == kind
    assert response.status_code == (200 if allowed else 403)
    assert h.audit_count() == int(allowed)
    assert bool(h.primary_reads) is allowed
    assert len(h.leases) == int(allowed)
    assert all(lease.released == 1 for lease in h.leases)


@pytest.mark.parametrize("kind", ["finding", "comparison"])
@pytest.mark.parametrize("actor", ["anonymous", "disabled", "unapproved", "nonmember", "revoked_token", "expired_token", "other_project_token"])
def test_report_http_denied_actor_matrix_reads_no_evidence(report_http, kind, actor):
    h, e = report_http, report_http.evidence
    headers = {}
    if actor != "anonymous":
        is_token = actor.endswith("token")
        row, headers = h.credential(token=is_token)
        if actor in {"disabled", "unapproved"}:
            field = "is_active" if actor == "disabled" else "is_approved"
            e.db.execute(update(User).where(User.id == e.auth.user_id).values(**{field: False}))
        elif actor == "nonmember":
            e.db.execute(delete(ProjectMember).where(ProjectMember.project_id == e.project.id,
                                                    ProjectMember.user_id == e.auth.user_id))
        elif actor == "revoked_token":
            e.db.execute(update(ApiToken).where(ApiToken.id == row.id).values(revoked_at=datetime.now(tz=UTC)))
        elif actor == "expired_token":
            e.db.execute(update(ApiToken).where(ApiToken.id == row.id).values(expires_at=datetime.now(tz=UTC) - timedelta(seconds=1)))
        elif actor == "other_project_token":
            e.db.add(ProjectMember(project_id=e.outsider.id, user_id=e.auth.user_id, role=ProjectRole.VIEWER))
            e.db.execute(update(ApiToken).where(ApiToken.id == row.id).values(project_id=e.outsider.id))
        e.db.commit()
    response = h.client.get(_report_url(e, kind), headers=headers)
    expected = 403 if actor in {"unapproved", "nonmember", "other_project_token"} else 401
    assert response.status_code == expected
    assert h.audit_count() == 0 and h.primary_reads == [] and h.leases == []
    assert e.finding.title not in response.text
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("kind", ["finding", "comparison"])
def test_report_http_project_and_subject_boundaries_are_independent(report_http, kind):
    h, e = report_http, report_http.evidence
    _, headers = h.credential()
    # A legitimate identifier cannot be relabelled with another project.
    response = h.client.get(_report_url(e, kind, project_id=e.outsider.id), headers=headers)
    assert response.status_code == 403 and h.primary_reads == [] and h.leases == []
    # A project member also cannot use an arbitrary/missing subject identifier.
    response = h.client.get(_report_url(e, kind, object_id=uuid.uuid4()), headers=headers)
    assert response.status_code == 404
    assert h.audit_count() == 0 and e.finding.title not in response.text
    assert len(h.leases) == 1 and h.leases[0].released == 1


def test_report_http_invalid_format_keeps_structured_noncacheable_client_error(report_http):
    h, e = report_http, report_http.evidence
    _, headers = h.credential()
    response = h.client.get(_report_url(e, "finding", format="script"), headers=headers)
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
    assert response.headers["cache-control"] == "private, no-store"
    assert h.primary_reads == [] and h.audit_count() == 0 and h.leases == []


@pytest.mark.parametrize("token", [False, True])
def test_ordinary_project_json_is_noncacheable_after_real_authentication(report_http, token):
    h, e = report_http, report_http.evidence
    _, headers = h.credential(token=token)
    response = h.client.get(f"/projects/{e.project.id}/sources/{e.source.id}/history", headers=headers)
    assert response.status_code == 200 and len(response.json()["items"]) == 3
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["pragma"] == "no-cache"


@pytest.mark.parametrize("kind", ["finding", "comparison"])
def test_report_http_existing_cross_project_subject_cannot_be_relabelled(report_http, kind):
    h, e = report_http, report_http.evidence
    _, headers = h.credential()
    # Membership in both projects must not authorize a mismatched project/id
    # pair. Positive controls prove the foreign subject actually exists.
    e.db.add(ProjectMember(project_id=e.outsider.id, user_id=e.auth.user_id, role=ProjectRole.VIEWER))
    if kind == "finding":
        foreign = Finding(project_id=e.outsider.id, policy_id="resource.appeared", policy_version=1,
                          dedupe_key=uuid.uuid4().hex, severity="info", title="Other project private title",
                          description="Synthetic unrelated evidence", evidence={"state": "confirmed"})
    else:
        before = ScanRun(project_id=e.outsider.id, name="Other project baseline", status=RunStatus.COMPLETE)
        after = ScanRun(project_id=e.outsider.id, name="Other project current", status=RunStatus.COMPLETE)
        e.db.add_all([before, after])
        e.db.flush()
        foreign = RunComparison(project_id=e.outsider.id, baseline_run_id=before.id, current_run_id=after.id,
                                algorithm_version="resource-evidence-v3", options_hash="b" * 64,
                                state="complete", summary={"private_label": "Other project private title"},
                                compatibility={"status": "compatible", "structural_interpretable": True})
    e.db.add(foreign)
    e.db.commit()
    for project_id, object_id in [(e.project.id, foreign.id),
                                  (e.outsider.id, e.finding.id if kind == "finding" else e.comparison.id)]:
        response = h.client.get(_report_url(e, kind, project_id=project_id, object_id=object_id), headers=headers)
        assert response.status_code == 404
        assert "Other project private title" not in response.text and e.finding.title not in response.text
    assert h.audit_count() == 0
    response = h.client.get(_report_url(e, kind, project_id=e.outsider.id, object_id=foreign.id), headers=headers)
    assert response.status_code == 200 and response.json()["subject_id"] == str(foreign.id)
    assert len(h.leases) == 3 and all(lease.released == 1 for lease in h.leases)
