"""Bounded hostile text travels through real ASGI/SQL and download renderers."""

import base64
import csv
import io
import json
import uuid

import pytest
from app.config import get_settings
from app.enums import AccessLevel, ResourceType
from app.models import Finding, Project, Resource, ScanRun
from app.routers import runs
from app.services import storage
from sqlalchemy import select

pytest_plugins = ["security_contract_support"]
CANARY = "ONLY_SYNTHETIC_UNTRUSTED_PASSWORD_VALUE"


@pytest.mark.parametrize(("params", "expected"), [
    ({"query_dsl": 'search contains "unterminated'}, 400),
    ({"query_dsl": "search~value OR"}, 400),
    ({"query_dsl": " OR ".join(["search~value"] * 40)}, 400),
    ({"query_dsl": "x" * 5000}, 422),
    ({"cursor": "!not-base64"}, 400),
    ({"cursor": base64.urlsafe_b64encode(b'{"id":1e9999}').decode()}, 400),
    ({"cursor": base64.urlsafe_b64encode(b"[" * 200 + b"0" + b"]" * 200).decode()}, 400),
    ({"cursor": "x" * 2050}, 400),
    ({"run_ids": "not-a-uuid"}, 400),
])
def test_query_cursor_corpus_has_controlled_errors_without_state_changes(security_data, params, expected):
    data = security_data
    headers = data.credential("viewer")
    before = data.domain_state()
    with data.client() as api:
        response = api.get(f"/projects/{data.a.project}/inventory/resources", headers=headers, params=params)
    assert response.status_code == expected
    assert response.headers["cache-control"] == "private, no-store"
    assert "FOREIGN_PRIVATE" not in response.text and "Traceback" not in response.text
    assert data.domain_state() == before


def test_sql_looking_query_is_a_literal_and_does_not_change_the_database(security_data):
    data = security_data
    headers = data.credential("viewer")
    before = data.domain_state()
    with data.client() as api:
        response = api.get(f"/projects/{data.a.project}/inventory/resources", headers=headers,
            params={"query_dsl": 'search contains "\'; DROP TABLE users; --"'})
    assert response.status_code == 200 and response.json()["items"] == []
    assert data.domain_state() == before


def test_html_json_and_csv_preserve_untrusted_text_without_active_output(security_data, security_redis):
    data = security_data
    headers = data.credential("viewer")
    markup = '<script>synthetic()</script><img src="https://synthetic.invalid/never-fetched"><a href="javascript:synthetic()">text</a>'
    formulas = ["=1+1", "+1+1", "-1+1", "@SUM(1)", "  =1", "\ttext", "\r=1", "\n=1"]
    with data.factory.begin() as db:
        db.get(Project, data.a.project).name = markup
        db.get(Finding, data.a.finding).title = markup
        first = db.get(Resource, data.a.resource)
        first.name = formulas[0]
        for value in formulas[1:]:
            db.add(Resource(run_id=data.a.run, endpoint_id=first.endpoint_id, resource_type=ResourceType.SMB_SHARE,
                provider="smb", name=value, identity_key=uuid.uuid4().hex * 2, access_level=AccessLevel.READABLE))
    with data.client() as api:
        html = api.get(f"/projects/{data.a.project}/findings/{data.a.finding}/report", headers=headers, params={"format": "html"})
        assert html.status_code == 200 and html.headers["cache-control"] == "no-store"
        assert all(tag not in html.text for tag in ("<script", "<img ", "<a "))
        assert "&lt;script&gt;" in html.text and "script-src 'none'" in html.headers["content-security-policy"]
        report = api.get(f"/projects/{data.a.project}/findings/{data.a.finding}/report", headers=headers, params={"format": "json"})
        assert report.status_code == 200 and report.headers["content-type"] == "application/json"
        assert report.json()["sections"]["finding"]["title"] == markup
        exported = api.get(f"/projects/{data.a.project}/inventory/export.csv", headers=headers,
            params={"tab": "resources", "run_ids": str(data.a.run)})
        assert exported.status_code == 200 and exported.headers["cache-control"] == "no-store"
        assert exported.headers["x-content-type-options"] == "nosniff"
        rows = list(csv.DictReader(io.StringIO(exported.text, newline="")))
        assert {row["name"] for row in rows} == {"'" + value for value in formulas}
    assert "FOREIGN_PRIVATE" not in html.text + report.text + exported.text


@pytest.mark.parametrize(("body", "expected"), [
    (b'{"policies":' + b"[" * 100 + b"0" + b"]" * 100 + b"}", 400),
    (json.dumps({"note": CANARY * 1500}).encode(), 413),
])
def test_management_raw_body_limits_leave_no_state_and_static_errors(security_data, body, expected):
    data = security_data
    headers = data.credential("admin")
    before = data.domain_state()
    with data.client() as api:
        response = api.put(f"/projects/{data.a.project}/policy-configuration", headers={**headers, "Content-Type": "application/json"}, content=body)
    assert response.status_code == expected
    assert CANARY not in response.text and "input" not in response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert data.domain_state() == before


def test_password_validation_never_echoes_submitted_values(security_data):
    data = security_data
    with data.client() as api:
        response = api.post("/auth/login", json={"email": f"{data.prefix}-actor@example.com", "password": {"nested": CANARY}})
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
    assert CANARY not in response.text and '"input"' not in response.text and '"ctx"' not in response.text


@pytest.mark.parametrize(("filename", "expected"), [("../escape.ndjson", 400), ("..\\escape.ndjson", 400),
    (" artifact.ndjson", 400), ("artifact.ndjson ", 400), ("artifact.exe", 415)])
def test_raw_upload_filename_corpus_cannot_select_storage_paths(security_data, monkeypatch, tmp_path, filename, expected):
    data = security_data
    headers = data.credential("operator")
    settings = get_settings().model_copy(update={"artifact_storage_path": str(tmp_path),
        "artifact_storage_min_free_bytes": 0, "artifact_storage_min_free_percent": 0})
    monkeypatch.setattr(runs, "get_settings", lambda: settings)
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    with data.factory.begin() as db:
        run = ScanRun(project_id=data.a.project, name="Synthetic rejected filename")
        db.add(run)
        db.flush()
        run_id = run.id
    with data.client() as api:
        response = api.post(f"/projects/{data.a.project}/runs/{run_id}/artifact", headers={**headers,
            "Content-Type": "application/octet-stream", "X-Artifact-Filename": filename}, content=b"synthetic not stored")
    assert response.status_code == expected
    assert not list(tmp_path.iterdir())
    with data.factory() as db:
        assert db.scalar(select(ScanRun.artifact_key).where(ScanRun.id == run_id)) is None


def test_actual_application_cors_preflight_allows_only_configured_origins():
    from app.main import app, origins
    from fastapi.testclient import TestClient

    assert origins
    with TestClient(app) as api:
        allowed = api.options("/auth/me", headers={"Origin": origins[0], "Access-Control-Request-Method": "PATCH",
            "Access-Control-Request-Headers": "x-csrf-token,content-type"})
        denied = api.options("/auth/me", headers={"Origin": "http://untrusted-cors.invalid",
            "Access-Control-Request-Method": "PATCH", "Access-Control-Request-Headers": "x-csrf-token"})
    assert allowed.status_code == 200 and allowed.headers["access-control-allow-origin"] == origins[0]
    assert denied.status_code == 400 and "access-control-allow-origin" not in denied.headers


def test_native_project_delete_partial_cleanup_error_is_static_and_noncacheable(security_data, monkeypatch, caplog):
    import logging

    from app.routers import settings

    data = security_data
    headers = data.credential("sysadmin")
    key = f"projects/{data.a.project}/runs/{data.a.run}/synthetic-retained.ndjson"
    with data.factory.begin() as db:
        db.get(ScanRun, data.a.run).artifact_key = key

    def failed(_key):
        raise OSError(CANARY)

    monkeypatch.setattr(settings, "delete_object", failed)
    caplog.set_level(logging.WARNING)
    with data.client() as api:
        response = api.request("DELETE", f"/settings/projects/{data.a.project}", headers=headers,
            json={"confirm_name": data.prefix + "-A"})
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    failures = response.json()["artifact_delete_failures"]
    assert len(failures) == 1 and failures[0]["artifact_key"] == key
    assert failures[0]["error"] == "Artifact cleanup failed; ask an operator to reconcile retained artifacts."
    assert CANARY not in response.text + caplog.text
    assert "project_artifact_delete_failed" in caplog.text and "OSError" in caplog.text
