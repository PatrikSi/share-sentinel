import uuid
from datetime import UTC, datetime

import pytest
from app.db import get_db
from app.deps import AuthContext, get_auth_context
from app.enums import ErrorSeverity, RunStatus
from app.main import app
from app.models import Endpoint, IngestError, ScanRun
from app.services.run_diagnostics import diagnostic_category_expression, load_run_diagnostic_counts
from fastapi.testclient import TestClient
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    metadata = MetaData()
    # Execute the actual ORM queries against real rows, without creating the
    # unrelated schema or requiring PostgreSQL for the normal unit suite.
    for model in (ScanRun, Endpoint, IngestError):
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


def _run(db, *, context=None, summary=None, project_id=None):
    run = ScanRun(
        id=uuid.uuid4(), project_id=project_id or uuid.uuid4(), name="Existing collection", description=None,
        target_scope={"cidrs": ["192.0.2.0/24"]}, created_at=datetime.now(tz=UTC), status=RunStatus.COMPLETE,
        summary=summary or {"errors": 0}, ingest_progress={"line_offset": 100},
        collection_context=context or {"partial": True, "metadata": {"structural_complete": False}},
    )
    db.add(run)
    db.flush()
    return run


def _error(db, run, *, code="SMB_TIMEOUT", message="SMB connection to 192.0.2.1:445 timed out.",
           endpoint="192.0.2.1:445", resource=None, path=None, severity=ErrorSeverity.ERROR):
    error = IngestError(
        run_id=run.id, severity=severity, code=code, message=message, endpoint_key=endpoint,
        resource_name=resource, path=path, fingerprint=uuid.uuid4().hex, created_at=datetime.now(tz=UTC),
    )
    db.add(error)
    db.flush()
    return error


def _endpoint(db, run, key):
    db.add(Endpoint(run_id=run.id, endpoint_key=key, provider_metadata={}))
    db.flush()


def _category(db, error):
    return db.execute(
        select(diagnostic_category_expression())
        .select_from(IngestError)
        .join(ScanRun, ScanRun.id == IngestError.run_id)
        .where(IngestError.id == error.id)
    ).scalar_one()


@pytest.mark.parametrize(("code", "message", "endpoint", "expected"), [
    ("SMB_TIMEOUT", "SMB connection to 192.0.2.1:445 timed out.", "192.0.2.1:445", "connection_observation"),
    ("SMB_PORT_CLOSED", "SMB tcp/445 refused connection: refused", "192.0.2.1:445", "connection_observation"),
    ("NFS_TIMEOUT", "NFS connection to 192.0.2.1:2049 timed out.", "192.0.2.1:2049", "connection_observation"),
    ("NFS_PORT_CLOSED", "NFS tcp/2049 refused connection: refused", "192.0.2.1:2049", "connection_observation"),
    ("SMB_NETWORK_FAILED", "SMB network failure: [Errno 113] No route to host", "192.0.2.1:445", "connection_observation"),
    ("NFS_CONNECT_FAILED", "NFS connectivity failure: [Errno 101] Network is unreachable", "192.0.2.1:2049", "connection_observation"),
    ("SMB_NETWORK_FAILED", "SMB network failure: [Errno Connection error (192.0.2.1:445)] timed out", "192.0.2.1:445", "connection_observation"),
    ("SMB_NETWORK_FAILED", "SMB network failure: [Errno Connection error (192.0.2.1:445)] [Errno 111] Connection refused", "192.0.2.1:445", "connection_observation"),
    ("SMB_NETWORK_FAILED", "SMB network failure: [Errno Connection error (192.0.2.1:445)] [Errno 110] Connection timed out", "192.0.2.1:445", "connection_observation"),
    ("SMB_NETWORK_FAILED", "SMB network failure: [Errno Connection error (192.0.2.99:445)] timed out", "192.0.2.1:445", "issue"),
    ("SMB_NETWORK_FAILED", "SMB network failure: [Errno 104] Connection reset by peer", "192.0.2.1:445", "issue"),
    ("SMB_NETWORK_FAILED", "SMB NETBIOS transport error: timed out", "192.0.2.1:445", "issue"),
    ("SMB_TIMEOUT", "SMB NETBIOS session timed out: timed out", "192.0.2.1:445", "issue"),
    ("SMB_DNS_FAILED", "Name lookup failed", "192.0.2.1:445", "issue"),
    ("SMB_AUTH_FAILED", "STATUS_LOGON_FAILURE", "192.0.2.1:445", "issue"),
    ("NFS_V4_PROBE_INDETERMINATE", "response_timeout", "192.0.2.1:2049", "issue"),
    ("LIST_TIMEOUT", "timed out", "192.0.2.1:445", "issue"),
    ("SCAN_TIMEOUT", "scan worker failed: timed out", "192.0.2.1:445", "issue"),
    ("JSON_DECODE_ERROR", "Invalid artifact", None, "issue"),
    ("UNKNOWN", "connection timed out", "192.0.2.1:445", "issue"),
    ("SMB_PORT_CLOSED", "1000 connections refused", None, "issue"),
    ("SMB_PORT_CLOSED", "1000 connections refused", "", "issue"),
    ("SMB_PORT_CLOSED", "refused", "192.0.2.1:2049", "issue"),
])
def test_existing_diagnostic_rows_are_conservatively_classified(db, code, message, endpoint, expected):
    error = _error(db, _run(db), code=code, message=message, endpoint=endpoint)
    assert _category(db, error) == expected
    db.expire(error)
    assert error.severity == ErrorSeverity.ERROR
    assert error.code == code
    assert error.message == message


def test_smb_phase_guard_uses_exact_endpoint_in_same_run(db):
    run = _run(db)
    error = _error(db, run)
    _endpoint(db, _run(db), error.endpoint_key)
    _endpoint(db, run, "192.0.2.1:2049")
    assert _category(db, error) == "connection_observation"
    _endpoint(db, run, error.endpoint_key)
    assert _category(db, error) == "issue"


@pytest.mark.parametrize("scope", [{"resource": "Finance"}, {"path": "/reports"}])
def test_resource_or_path_context_keeps_transport_failure_actionable(db, scope):
    assert _category(db, _error(db, _run(db), **scope)) == "issue"


@pytest.mark.parametrize("context", [
    {"auth_type": "kerberos"}, {"auth_context": {"auth_type": "kerberos"}},
])
def test_kerberos_excludes_ambiguous_login_but_exact_target_wrapper_remains_observation(db, context):
    run = _run(db, context=context)
    assert _category(db, _error(db, run)) == "issue"
    target = "SMB network failure: [Errno Connection error (192.0.2.1:445)] timed out"
    assert _category(db, _error(db, run, code="SMB_NETWORK_FAILED", message=target)) == "connection_observation"
    kdc = "SMB network failure: [Errno Connection error (192.0.2.1:88)] timed out"
    assert _category(db, _error(db, run, code="SMB_NETWORK_FAILED", message=kdc)) == "issue"


def test_grouped_counts_cover_only_selected_runs_without_rewriting_legacy_summary(db):
    original = {"errors": 2, "items": 4, "_inventory_aggregate": {"schema_version": 1}}
    run = _run(db, summary=original)
    empty_run = _run(db)
    outside = _run(db)
    _error(db, run)
    _error(db, run, code="SMB_AUTH_FAILED", message="Logon failed", severity=ErrorSeverity.WARN)
    _error(db, outside)
    statements = []

    class Recorder:
        def execute(self, statement):
            statements.append(statement)
            return db.execute(statement)

    assert load_run_diagnostic_counts(Recorder(), []) == {}
    assert statements == []
    counts = load_run_diagnostic_counts(Recorder(), [run.id, empty_run.id])
    assert counts == {
        run.id: {"actionable_issues": 1, "connection_observations": 1},
        empty_run.id: {"actionable_issues": 0, "connection_observations": 0},
    }
    assert len(statements) == 1
    compiled = statements[0].compile(dialect=postgresql.dialect())
    assert "GROUP BY ingest_errors.run_id" in str(compiled)
    assert "WHERE ingest_errors.run_id IN" in str(compiled)
    assert [run.id, empty_run.id] in compiled.params.values()
    db.expire(run)
    assert run.summary == original
    assert run.collection_context["partial"] is True
    assert run.collection_context["metadata"]["structural_complete"] is False


@pytest.fixture
def client(db, monkeypatch):
    from app.routers import runs

    monkeypatch.setattr(runs, "require_project_role", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runs, "write_audit_event", lambda *_args, **_kwargs: None)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=uuid.uuid4(), token_id=None, token_project_id=None, token_role=None, token_scopes=None,
    )
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_api_filters_before_pagination_and_preserves_all_diagnostics(db, client):
    run = _run(db, summary={"errors": 2002})
    db.execute(IngestError.__table__.insert(), [
        {
            "run_id": run.id, "severity": "error", "code": "SMB_TIMEOUT",
            "message": "SMB connection to 192.0.2.1:445 timed out.", "endpoint_key": "192.0.2.1:445",
            "fingerprint": uuid.uuid4().hex, "created_at": datetime.now(tz=UTC),
        }
        for _ in range(2000)
    ])
    first_issue = _error(db, run, code="SMB_AUTH_FAILED", message="Logon failed")
    second_issue = _error(db, run, code="LIST_TIMEOUT", message="Listing timed out", severity=ErrorSeverity.WARN)
    db.commit()
    url = f"/projects/{run.project_id}/runs/{run.id}/errors"
    response = client.get(url, params={"category": "issue", "limit": 1})
    assert response.status_code == 200
    first = response.json()
    assert [row["id"] for row in first["items"]] == [first_issue.id]
    assert first["items"][0]["category"] == "issue"
    assert first["next_cursor"]
    second = client.get(url, params={"category": "issue", "limit": 1, "cursor": first["next_cursor"]}).json()
    assert [row["id"] for row in second["items"]] == [second_issue.id]
    assert second["next_cursor"] is None
    observed = client.get(url, params={"category": "connection_observation", "limit": 1}).json()
    legacy = client.get(url, params={"limit": 1}).json()
    explicit_all = client.get(url, params={"category": "all", "limit": 1}).json()
    assert observed == legacy == explicit_all
    assert observed["items"][0]["severity"] == "error"
    assert observed["items"][0]["category"] == "connection_observation"
    assert observed["next_cursor"]
    filtered = client.get(url, params={"category": "issue", "severity": "warn", "search": "Listing"}).json()
    assert [row["id"] for row in filtered["items"]] == [second_issue.id]
    assert client.get(url, params={"category": "host_down"}).status_code == 422


def test_api_projects_legacy_counts_on_detail_and_run_page_without_mutation(db, client, monkeypatch):
    from app.routers import runs

    run = _run(db, summary={"errors": 2, "items": 7})
    _error(db, run)
    _error(db, run, code="SMB_AUTH_FAILED", message="Denied")
    other = _run(db, project_id=run.project_id)
    _error(db, _run(db))
    db.commit()
    batches = []
    original = runs.load_run_diagnostic_counts

    def record_counts(session, ids):
        batches.append(ids)
        return original(session, ids)

    monkeypatch.setattr(runs, "load_run_diagnostic_counts", record_counts)
    detail = client.get(f"/projects/{run.project_id}/runs/{run.id}")
    assert detail.status_code == 200
    assert detail.json()["summary"] == {
        "errors": 2, "items": 7, "actionable_issues": 1, "connection_observations": 1,
    }
    assert detail.json()["collection_context"]["partial"] is True
    assert detail.json()["status"] == "COMPLETE"
    assert batches == [[run.id]]
    batches.clear()
    page = client.get(f"/projects/{run.project_id}/runs", params={"limit": 1})
    assert page.status_code == 200
    assert [item["id"] for item in page.json()["items"]] == [str(other.id)]
    assert batches == [[other.id]]  # Excludes both another project and the extra pagination sentinel.
    db.expire(run)
    assert run.summary == {"errors": 2, "items": 7}
