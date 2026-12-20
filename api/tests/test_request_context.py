import pytest
from app.error_handlers import register_error_handlers
from app.main import app
from app.middleware import RequestContextMiddleware, _normalize_request_id
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient


def test_normalize_request_id_generates_value_when_missing() -> None:
    request_id = _normalize_request_id(None)
    assert request_id
    assert len(request_id) <= 128


def test_normalize_request_id_sanitizes_input() -> None:
    request_id = _normalize_request_id("abc123-._$%^")
    assert request_id == "abc123-._"


def test_normalize_request_id_truncates_long_values() -> None:
    request_id = _normalize_request_id("a" * 500)
    assert len(request_id) == 128


def test_api_responses_include_security_headers() -> None:
    response = TestClient(app).get("/healthz")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert response.headers["permissions-policy"] == "camera=(), geolocation=(), microphone=()"
    assert response.headers["x-request-id"]


def test_oidc_callback_never_forwards_query_values_as_a_referrer() -> None:
    response = TestClient(app).get("/auth/oidc/callback?code=secret-code&state=secret-state")

    assert response.status_code == 404
    assert response.headers["referrer-policy"] == "no-referrer"


def test_untrusted_host_is_rejected() -> None:
    response = TestClient(app).get("/healthz", headers={"host": "attacker.example"})

    assert response.status_code == 400


@pytest.mark.parametrize("authenticated,status,media_type,previous,expected", [
    (True, 200, "application/json", None, "private, no-store"),
    (True, 200, "application/problem+json", None, "private, no-store"),
    (True, 200, "application/json", "public, max-age=600", "private, no-store"),
    (True, 200, "application/json", "no-store", "no-store"),
    (False, 401, "application/json", None, "private, no-store"),
    (False, 403, "application/json", None, "private, no-store"),
    (False, 200, "application/json", None, None),
    (True, 200, "text/csv", "no-store", "no-store"),
])
def test_authenticated_json_and_denials_cannot_be_http_cached(authenticated, status, media_type, previous, expected):
    application = FastAPI()
    application.add_middleware(RequestContextMiddleware)

    @application.get("/project-evidence")
    def evidence(request: Request):
        request.state.authenticated = authenticated
        return Response(content='{"safe":true}', status_code=status, media_type=media_type,
                        headers={"Cache-Control": previous} if previous is not None else {})

    response = TestClient(application).get("/project-evidence")
    assert response.headers.get("cache-control") == expected
    if expected is not None and media_type.endswith("json"):
        assert response.headers["pragma"] == "no-cache"
    assert response.headers["x-request-id"]


def test_authenticated_unhandled_error_is_noncacheable_without_exception_details():
    application = FastAPI()
    application.add_middleware(RequestContextMiddleware)
    register_error_handlers(application)

    @application.get("/project-evidence")
    def evidence(request: Request):
        request.state.authenticated = True
        raise RuntimeError("Synthetic private database value")

    response = TestClient(application, raise_server_exceptions=False).get("/project-evidence")
    assert response.status_code == 500
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["pragma"] == "no-cache"
    assert "Synthetic private database value" not in response.text
