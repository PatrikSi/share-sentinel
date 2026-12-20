import asyncio
import json
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.db import get_db
from app.deps import AuthContext, get_auth_context
from app.enums import ProjectRole
from app.models import Finding, FindingOccurrence
from app.routers import reports
from app.services import evidence_reports as service
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql


class Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalar_one(self):
        return self.value

    def one_or_none(self):
        return self.value

    def all(self):
        return self.value

    def scalars(self):
        return self


class Database:
    def __init__(self, *values):
        self.values = list(values)
        self.statements = []
        self.rollbacks = 0
        self.commits = 0

    def execute(self, statement):
        self.statements.append(statement)
        if not self.values:
            raise AssertionError("Unexpected database query")
        return Result(self.values.pop(0))

    def rollback(self):
        self.rollbacks += 1

    def commit(self):
        self.commits += 1


def actor(*, token=False, scopes=None):
    return AuthContext(user_id=uuid.uuid4(), token_id=uuid.uuid4() if token else None,
                       token_project_id=uuid.uuid4() if token else None,
                       token_role=ProjectRole.VIEWER if token else None, token_scopes=scopes,
                       session_version=None if token else 1)


def example_report(kind="finding"):
    primary = {"title": "An observed finding", "severity": "high", "status": "open", "evidence": {"state": "bounded"}}
    if kind == "comparison":
        primary = {"algorithm_version": "old", "algorithm_current": False,
                   "compatibility": {"structural_interpretable": True}, "summary": {"appeared": 1}}
    return service.finalize_report({
        "schema_version": 1, "report_id": str(uuid.uuid4()), "kind": kind, "subject_id": str(uuid.uuid4()),
        "generated_at": datetime.now(tz=UTC), "project": {"id": str(uuid.uuid4()), "name": "Example"},
        "sections": {kind: primary, "runs": []}, "section_manifest": {}, "limits": {"items": 1000},
        "limitations": ["Stored evidence only."], "review_path": "/projects/example/findings/example",
    })


def test_saved_html_escapes_all_untrusted_text_and_contains_no_active_content():
    report = example_report()
    untrusted = '<script>untrusted()</script><img src="https://invalid.example/image"><a href="javascript:untrusted()">link</a>'
    report["project"]["name"] = untrusted
    report["sections"]["finding"]["title"] = untrusted
    report["sections"]["finding"]["evidence"] = {"state": "bounded", "message": untrusted}
    output = service.render_html(report).decode()
    assert "<script>" not in output
    assert "<img " not in output
    assert "<a " not in output
    assert "&lt;script&gt;" in output
    assert 'http-equiv="Content-Security-Policy"' in output
    assert "script-src &#x27;none&#x27;" in output
    assert output.index("Assessment summary") < output.index("Included evidence")


def test_legacy_html_does_not_present_historical_flags_as_authoritative():
    output = service.render_html(example_report("comparison")).decode()
    assert "Historical flag only; not authoritative" in output
    assert "Yes, within recorded scope" not in output
    assert "Do not treat it as authoritative" in output


def test_redaction_retains_evidence_hashes_but_excludes_private_fields():
    report = example_report()
    report["sections"]["finding"]["evidence"] = {
        "permission_evidence_hash": "abc", "path": "/inventory/file.txt",
        "access_token": "SECRET", "collectorCommand": "SECRET", "artifact_key": "/storage/SECRET",
        "nested": {"clientSecret": "SECRET", "user_agent": "SECRET"},
    }
    cleaned = service.finalize_report(report)
    encoded = service.serialize_json(cleaned)
    assert b"SECRET" not in encoded
    assert cleaned["sections"]["finding"]["evidence"]["permission_evidence_hash"] == "abc"
    assert cleaned["sections"]["finding"]["evidence"]["path"] == "/inventory/file.txt"
    assert cleaned["transformations"]["redacted_fields"] == 5
    assert cleaned["report_completeness"] == "partial"


@pytest.mark.parametrize("manifest", [
    {"included": 0, "available": 1, "truncated": True},
    {"included": 1, "available": 1, "unavailable": 1},
    {"included": 1, "available": 1, "unavailable_provenance": 1},
])
def test_omissions_and_missing_provenance_cannot_publish_a_complete_report(manifest):
    report = example_report()
    report["section_manifest"] = {"evidence": manifest}
    assert service.finalize_report(report)["truncated"] is True


def test_response_byte_caps_count_utf8_bytes(monkeypatch):
    monkeypatch.setattr(service, "REPORT_JSON_MAX_BYTES", 24)
    with pytest.raises(HTTPException) as error:
        service.serialize_json({"text": "é" * 10})
    assert error.value.status_code == 413
    monkeypatch.setattr(service, "REPORT_JSON_MAX_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(service, "REPORT_HTML_MAX_BYTES", 100)
    with pytest.raises(HTTPException) as error:
        service.render_html({**example_report(), "sections": {"finding": {}}})
    assert error.value.status_code == 413


def test_primary_size_rejection_happens_before_loading_json():
    db = Database(service.REPORT_PRIMARY_MAX_BYTES + 1)
    project_id, finding_id = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(HTTPException) as error:
        service._load_primary(db, Finding, project_id, finding_id, service.FINDING_FIELDS)
    assert error.value.status_code == 413
    assert len(db.statements) == 1
    query = str(db.statements[0].compile(dialect=postgresql.dialect()))
    assert "octet_length(CAST(findings.evidence AS VARCHAR))" in query
    assert "findings.project_id" in query
    assert "token_hash" not in query


def test_supporting_rows_are_admitted_before_decode_with_truthful_omissions():
    kept = SimpleNamespace(id=1)
    db = Database(4, [(1, 20), (2, service.REPORT_ROW_MAX_BYTES + 1), (3, 50)], [kept])
    rows, manifest = service._bounded_rows(
        db, FindingOccurrence, (FindingOccurrence.finding_id == uuid.uuid4(),),
        (FindingOccurrence.id.desc(),), service.OCCURRENCE_FIELDS, 3, service.ReportBudget(30),
    )
    assert rows == [kept]
    assert manifest["available"] == 4 and manifest["included"] == 1 and manifest["omitted"] == 3
    assert manifest["unavailable"] == 1
    assert set(manifest["reasons"]) == {"row_limit", "row_byte_limit", "report_byte_budget"}
    params = db.statements[-1].compile(dialect=postgresql.dialect()).params
    assert [1] in params.values()


def test_snapshot_isolation_precedes_reads_and_failure_rolls_back(monkeypatch):
    class SnapshotDb(Database):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    db = SnapshotDb(None, None)
    monkeypatch.setattr(service, "SessionLocal", lambda: db)
    with pytest.raises(RuntimeError):
        with service.report_snapshot() as snapshot:
            assert snapshot is db
            assert str(db.statements[0]) == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            raise RuntimeError("synthetic snapshot failure")
    assert db.rollbacks == 1
    assert db.commits == 0


def test_provenance_batches_and_byte_budget_do_not_misrepresent_fallback_scope(monkeypatch):
    run_id = uuid.uuid4()
    monkeypatch.setattr(service, "load_run_coverage_snapshots", lambda *_args: {run_id: {"id": str(run_id), "name": "Retained", "limitations": []}})
    artifact = SimpleNamespace(id=run_id, collected_scope=None, declared_scope={"hosts": ["declared.example"]},
                               artifact_sha256="a" * 64, artifact_size=12, artifact_content_type="application/json")
    rows, manifest = service._run_provenance(Database([artifact]), uuid.uuid4(), [run_id], service.ReportBudget(10000))
    assert rows[0]["target_scope_origin"] == "run_declaration"
    assert "not proof of assessed coverage" in rows[0]["limitations"][0]
    assert manifest["included"] == 1
    rows, manifest = service._run_provenance(Database([artifact]), uuid.uuid4(), [run_id], service.ReportBudget(1))
    assert rows == [] and manifest["omitted"] == 1
    assert manifest["reasons"] == ["report_byte_budget"]


@pytest.mark.parametrize("membership", [None, SimpleNamespace(role=ProjectRole.VIEWER, is_active=False, is_approved=True),
                                        SimpleNamespace(role=ProjectRole.VIEWER, is_active=True, is_approved=False)])
def test_snapshot_denies_removed_or_inactive_members(membership):
    with pytest.raises(HTTPException) as error:
        service._reauthorize_report_actor(Database(membership), uuid.uuid4(), actor(), "finding")
    assert error.value.status_code == 403


@pytest.mark.parametrize("change", [
    {"revoked_at": datetime.now(tz=UTC)}, {"expires_at": datetime.now(tz=UTC) - timedelta(seconds=1)},
    {"scopes": ["read:findings", "read:runs"]}, {"role": ProjectRole.ADMIN},
    {"user_id": uuid.uuid4()}, {"project_id": uuid.uuid4()}, {"scopes": None},
])
def test_snapshot_rechecks_current_token_authorization(change):
    auth = actor(token=True)
    project_id = auth.token_project_id
    membership = SimpleNamespace(role=ProjectRole.VIEWER, is_active=True, is_approved=True)
    values = dict(user_id=auth.user_id, project_id=project_id, role=ProjectRole.VIEWER, revoked_at=None,
                  expires_at=None, scopes=["read:findings", "read:runs", "read:inventory"])
    values.update(change)
    db = Database(membership, SimpleNamespace(**values))
    with pytest.raises(HTTPException) as error:
        service._reauthorize_report_actor(db, project_id, auth, "finding")
    assert error.value.status_code == 403
    assert "token_hash" not in str(db.statements[-1])


def test_snapshot_accepts_current_scoped_token():
    auth = actor(token=True)
    membership = SimpleNamespace(role=ProjectRole.VIEWER, is_active=True, is_approved=True)
    token = SimpleNamespace(user_id=auth.user_id, project_id=auth.token_project_id, role=ProjectRole.VIEWER,
                            revoked_at=None, expires_at=None, scopes=["read:*"])
    service._reauthorize_report_actor(Database(membership, token), auth.token_project_id, auth, "finding")


@pytest.mark.parametrize("change", ["version", "revoked", "missing", "expired", "wrong_owner"])
def test_snapshot_rejects_stale_session_before_any_evidence_read(change):
    auth = actor()
    auth.session_id = uuid.uuid4()
    membership = SimpleNamespace(role=ProjectRole.VIEWER, is_active=True, is_approved=True,
                                 session_version=2 if change == "version" else 1)
    session = SimpleNamespace(
        user_id=uuid.uuid4() if change == "wrong_owner" else auth.user_id,
        revoked_at=datetime.now(tz=UTC) if change == "revoked" else None,
        expires_at=datetime.now(tz=UTC) + timedelta(seconds=-1 if change == "expired" else 60),
    )
    db = Database(membership, None if change == "missing" else session)
    with pytest.raises(HTTPException) as error:
        service._reauthorize_report_actor(db, uuid.uuid4(), auth, "finding")
    assert error.value.status_code == 401
    assert len(db.statements) == 2
    assert all("token_hash" not in str(statement) for statement in db.statements)
    assert "refresh_tokens.expires_at" in str(db.statements[1])


@pytest.mark.parametrize("with_session_id", [False, True])
def test_snapshot_accepts_current_session_with_bounded_scalar_reads(with_session_id):
    auth = actor()
    membership = SimpleNamespace(role=ProjectRole.VIEWER, is_active=True, is_approved=True, session_version=1)
    values = [membership]
    if with_session_id:
        auth.session_id = uuid.uuid4()
        values.append(SimpleNamespace(user_id=auth.user_id, revoked_at=None,
                                      expires_at=datetime.now(tz=UTC) + timedelta(minutes=1)))
    db = Database(*values)
    service._reauthorize_report_actor(db, uuid.uuid4(), auth, "finding")
    assert len(db.statements) == (2 if with_session_id else 1)
    assert "users.session_version" in str(db.statements[0])
    assert all("password_hash" not in str(statement) and "token_hash" not in str(statement)
               for statement in db.statements)


def _route_client(monkeypatch, *, auth=None, fail_render=False, fail_snapshot=False):
    app = FastAPI()
    app.include_router(reports.router)
    db = Database()
    lease = SimpleNamespace(released=0)
    lease.release = lambda: setattr(lease, "released", lease.released + 1)
    lease.renew = lambda: True
    monkeypatch.setattr(reports, "require_project_role", lambda *_args: None)
    monkeypatch.setattr(reports.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(reports, "report_admission", SimpleNamespace(acquire=lambda: lease))
    events = []
    monkeypatch.setattr(reports, "write_audit_event", lambda *_args, **kwargs: events.append(kwargs))

    @contextmanager
    def snapshot():
        assert db.rollbacks == 1  # release request connection before opening a new one
        if fail_snapshot:
            raise RuntimeError("snapshot unavailable")
        yield object()

    monkeypatch.setattr(reports, "report_snapshot", snapshot)
    monkeypatch.setattr(reports, "build_report", lambda *_args: example_report())
    if fail_render:
        monkeypatch.setattr(reports, "render_html", lambda *_args: (_ for _ in ()).throw(RuntimeError("render failed")))
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_auth_context] = lambda: auth or actor()
    return TestClient(app, raise_server_exceptions=False), db, lease, events


def test_report_route_sends_protected_attachment_and_audits_generation(monkeypatch):
    client, db, lease, events = _route_client(monkeypatch)
    response = client.get(f"/projects/{uuid.uuid4()}/findings/{uuid.uuid4()}/report?format=json")
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith('attachment; filename="share-sentinel-finding-')
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-share-sentinel-report-schema-version"] == "1"
    assert response.json()["report_id"] == response.headers["x-share-sentinel-report-id"]
    assert events[0]["action"] == "EVIDENCE_REPORT_GENERATED"
    assert db.commits == 1 and lease.released == 1


@pytest.mark.parametrize("failure", ["render", "snapshot"])
def test_pre_response_failure_releases_capacity_without_success_audit(monkeypatch, failure):
    client, db, lease, events = _route_client(monkeypatch, fail_render=failure == "render", fail_snapshot=failure == "snapshot")
    response = client.get(f"/projects/{uuid.uuid4()}/findings/{uuid.uuid4()}/report?format=html")
    assert response.status_code == 500
    assert not events and db.commits == 0 and lease.released == 1


def test_finding_report_requires_all_underlying_token_scopes(monkeypatch):
    auth = actor(token=True, scopes=["read:findings", "read:runs"])
    client, db, lease, events = _route_client(monkeypatch, auth=auth)
    response = client.get(f"/projects/{auth.token_project_id}/findings/{uuid.uuid4()}/report")
    assert response.status_code == 403
    assert db.rollbacks == 0 and not events and lease.released == 0


def test_download_disconnect_also_releases_memory_slot():
    released = []
    response = reports.ReportResponse(content=b"report", release_slot=lambda: released.append(True))

    async def send(_message):
        raise OSError("synthetic disconnected client")

    async def receive():
        return {"type": "http.disconnect"}

    with pytest.raises(OSError):
        asyncio.run(response({"type": "http", "asgi": {"version": "3.0"}}, receive, send))
    assert released == [True]


def test_public_lifecycle_export_excludes_private_audit_metadata():
    row = SimpleNamespace(id=1, ts=datetime.now(tz=UTC), action="FINDING_UPDATED", actor_token_ref=uuid.uuid4(),
                          actor_token_id=None, actor_user_ref=uuid.uuid4(), actor_user_id=None,
                          metadata_json={"note": "Reviewed", "new_status": "acknowledged", "ip": "private", "user_agent": "private"})
    public = service._public_activity(row)
    assert public["actor_kind"] == "api_token" and public["actor_user_id"] is None
    assert public["metadata"] == {"note": "Reviewed", "new_status": "acknowledged"}
    assert "private" not in json.dumps(public, default=str)


@pytest.mark.parametrize("mode", ["unavailable", "exhausted", "lease_lost"])
def test_admission_failures_return_retryable_error_without_generation_audit(monkeypatch, mode):
    client, db, lease, events = _route_client(monkeypatch)

    def acquire():
        if mode == "unavailable":
            raise reports.AdmissionBackendUnavailable("synthetic")
        return None

    if mode == "lease_lost":
        lease.renew = lambda: False
    else:
        monkeypatch.setattr(reports, "report_admission", SimpleNamespace(acquire=acquire))
    response = client.get(f"/projects/{uuid.uuid4()}/findings/{uuid.uuid4()}/report?format=json")
    assert response.status_code == 503 and response.headers["retry-after"] == "30"
    assert db.commits == 0 and events == []
    assert lease.released == (1 if mode == "lease_lost" else 0)


def test_audit_commit_failure_prevents_download_and_releases_capacity(monkeypatch):
    client, db, lease, _events = _route_client(monkeypatch)
    db.commit = lambda: (_ for _ in ()).throw(RuntimeError("synthetic audit commit failure"))
    response = client.get(f"/projects/{uuid.uuid4()}/findings/{uuid.uuid4()}/report?format=json")
    assert response.status_code == 500
    assert "content-disposition" not in response.headers
    assert lease.released == 1


def test_expired_report_budget_stops_before_more_database_work():
    db = Database()
    with pytest.raises(HTTPException) as error:
        service._bounded_rows(db, FindingOccurrence, (), (), service.OCCURRENCE_FIELDS, 1,
                              service.ReportBudget(100, deadline=0))
    assert error.value.status_code == 503
    assert error.value.detail["code"] == "REPORT_TIME_BUDGET"
    assert db.statements == []
