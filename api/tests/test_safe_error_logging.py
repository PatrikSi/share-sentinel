"""Synthetic canaries must not escape through diagnostic exception logging."""

import asyncio
import logging
from types import SimpleNamespace

import pytest
import redis
from app.error_handlers import (
    database_operational_error_handler,
    database_pool_timeout_handler,
    register_error_handlers,
)
from app.middleware import RequestContextMiddleware
from app.routers import runs as runs_router
from app.routers import settings as settings_router
from app.services import admission, oidc
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

CANARY = "SYNTHETIC_PROVIDER_PASSWORD_CANARY"


def _request():
    request = Request({"type": "http", "method": "GET", "path": "/database", "headers": []})
    request.state.request_id = "safe-request-1"
    return request


def _raise_database_error():
    class ProviderFailure(RuntimeError):
        sqlstate = "08006"
    raise OperationalError("SELECT private_value FROM credentials WHERE password=:password",
        {"password": CANARY}, ProviderFailure(CANARY))


def test_database_exception_logs_preserve_safe_diagnostics_without_sql_or_bind_values(caplog):
    caplog.set_level(logging.ERROR)
    try:
        _raise_database_error()
    except OperationalError as error:
        response = asyncio.run(database_operational_error_handler(_request(), error))
    assert response.status_code == 503
    assert CANARY not in caplog.text
    assert "SELECT private_value" not in caplog.text
    assert "OperationalError" in caplog.text and "safe-request-1" in caplog.text
    assert "_raise_database_error" in caplog.text
    assert "08006" in caplog.text


def test_pool_timeout_logs_do_not_include_exception_messages(caplog):
    caplog.set_level(logging.ERROR)
    try:
        raise SQLAlchemyTimeoutError(CANARY)
    except SQLAlchemyTimeoutError as error:
        response = asyncio.run(database_pool_timeout_handler(_request(), error))
    assert response.status_code == 503
    assert CANARY not in caplog.text
    assert "TimeoutError" in caplog.text and "safe-request-1" in caplog.text


@pytest.mark.parametrize("kind", ["failure", "success", "unmatched"])
def test_request_logs_use_route_templates_and_never_exception_arguments_or_raw_urls(caplog, kind):
    caplog.set_level(logging.INFO)
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)

    @app.get("/failure/{secret}")
    def failure(secret: str):
        raise RuntimeError("provider credential=" + secret)

    @app.get("/success/{secret}")
    def success(secret: str):
        return {"ok": True}

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(f"/{kind}/{CANARY}?code={CANARY}", headers={"X-Request-ID": "safe-request-1"})
    # httpx's client log is deliberately not the server's logging policy.
    messages = "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("share_sentinel"))
    server_errors = "\n".join(record.exc_text or "" for record in caplog.records if record.name.startswith("share_sentinel"))
    assert response.status_code == {"failure": 500, "success": 200, "unmatched": 404}[kind]
    assert CANARY not in messages + server_errors
    assert "safe-request-1" in messages
    assert ("/{secret}" if kind != "unmatched" else "__unmatched__") in messages
    if kind == "failure":
        assert "RuntimeError" in messages and "failure" in messages


def test_unexpected_jwks_refresh_failure_never_logs_provider_arguments(monkeypatch, caplog):
    settings = SimpleNamespace(oidc_jwks_uri="http://127.0.0.1:1/not-contacted-safe-log-test", oidc_http_timeout_seconds=1)

    def failed_request(*_args, **_kwargs):
        raise RuntimeError(CANARY)

    monkeypatch.setattr(oidc, "_request_json", failed_request)
    caplog.set_level(logging.ERROR)
    with pytest.raises(oidc.OIDCError) as error:
        oidc._load_jwks(settings, force_refresh=True)
    assert error.value.code == "provider_unavailable"
    assert CANARY not in caplog.text
    assert "oidc_jwks_refresh_failed" in caplog.text and "failed_request" in caplog.text


@pytest.mark.parametrize("boundary", ["close", "terminal", "batch", "lease-renew", "lease-release"])
def test_audit_and_admission_cleanup_logs_never_include_driver_arguments(monkeypatch, caplog, boundary):
    def failed(*_args, **_kwargs):
        raise redis.ConnectionError(CANARY)

    caplog.set_level(logging.ERROR)
    if boundary.startswith("lease-"):
        backend = SimpleNamespace(eval=failed, zrem=failed)
        guard = admission.LeaseAdmission(1, redis_client=backend)
        if boundary == "lease-renew":
            assert guard._renew("synthetic-lease") is False
        else:
            assert guard.try_acquire()
            guard._release("synthetic-lease")
            assert guard.active == 0
    elif boundary == "close":
        asyncio.run(settings_router._close_audit_export_stream(SimpleNamespace(close=failed)))
    else:
        db = SimpleNamespace(rollback=failed, close=failed, get=lambda *_args: None)
        monkeypatch.setattr(settings_router, "SessionLocal", lambda: db)
        if boundary == "terminal":
            monkeypatch.setattr(settings_router, "write_audit_event", failed)
            settings_router._record_audit_export_terminal(action="AUDIT_EXPORTED", auth=SimpleNamespace(user_id=None,
                token_id=None), actor_email_snapshot=None, project_id=None, request_metadata={}, metadata={})
        else:
            monkeypatch.setattr(settings_router, "revalidate_auth_context", failed)
            with pytest.raises(redis.ConnectionError):
                settings_router._load_audit_export_batch(q=None, project_id=None, snapshot_id=1,
                    before_ts=None, before_id=None, limit=1, auth=None)
    assert caplog.records
    assert CANARY not in caplog.text
    assert "ConnectionError" in caplog.text and "failed" in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.parametrize("kind", ["run", "project"])
def test_artifact_cleanup_warnings_and_partial_failure_body_do_not_echo_driver_values(monkeypatch, caplog, kind):
    def failed(_key):
        raise OSError(CANARY)

    key = "projects/synthetic/runs/synthetic/artifact.ndjson"
    caplog.set_level(logging.WARNING)
    if kind == "run":
        monkeypatch.setattr(runs_router, "delete_object", failed)
        runs_router._delete_artifact_quietly(key)
        body = ""
    else:
        monkeypatch.setattr(settings_router, "delete_object", failed)
        failures = settings_router._delete_artifacts_best_effort([key])
        assert len(failures) == 1 and failures[0].artifact_key == key
        body = failures[0].model_dump_json()
    assert CANARY not in body
    assert CANARY not in caplog.text and key not in caplog.text
    assert "OSError" in caplog.text and "failed" in caplog.text
    assert all(record.levelno == logging.WARNING and record.exc_info is None for record in caplog.records)
