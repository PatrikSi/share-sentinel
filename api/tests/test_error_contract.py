import pytest
from app.error_handlers import register_error_handlers
from app.main import app
from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError


def _ensure_error_contract_routes() -> None:
    known_paths = {getattr(route, "path", None) for route in app.router.routes}
    if "/_test/error-contract-validation" not in known_paths:

        @app.get("/_test/error-contract-validation", include_in_schema=False)
        def _validation_route(value: int = Query(ge=1)) -> dict:
            return {"value": value}

    if "/_test/error-contract-db-timeout" not in known_paths:

        @app.get("/_test/error-contract-db-timeout", include_in_schema=False)
        def _database_timeout_route() -> None:
            raise SQLAlchemyTimeoutError("pool is exhausted")

    if "/_test/error-contract-unhandled" not in known_paths:

        @app.get("/_test/error-contract-unhandled", include_in_schema=False)
        def _unhandled_route() -> None:
            raise RuntimeError("sensitive internal context")

    if "/_test/error-contract-storage" not in known_paths:

        @app.get("/_test/error-contract-storage", include_in_schema=False)
        def _storage_route(capacity: bool = False) -> None:
            raise HTTPException(
                status_code=507 if capacity else 503,
                detail="storage unavailable",
                headers={"Retry-After": "30" if capacity else "5"},
            )


def test_http_errors_keep_detail_and_add_traceable_error_contract() -> None:
    response = TestClient(app).get("/does-not-exist", headers={"x-request-id": "contract-test"})

    assert response.status_code == 404
    assert response.json() == {
        "detail": "Not Found",
        "error": {
            "code": "not_found",
            "message": "Not Found",
            "request_id": "contract-test",
        },
    }
    assert response.headers["x-request-id"] == "contract-test"


def test_validation_errors_are_structured_without_removing_fastapi_detail() -> None:
    _ensure_error_contract_routes()

    response = TestClient(app).get("/_test/error-contract-validation?value=0")

    assert response.status_code == 422
    payload = response.json()
    assert isinstance(payload["detail"], list)
    assert payload["error"]["code"] == "validation_error"
    assert payload["error"]["message"] == "Request validation failed"
    assert payload["error"]["request_id"] == response.headers["x-request-id"]


@pytest.mark.parametrize(
    "body, content_type",
    [
        (b'{"email":"user@example.com","password":Infinity}', "application/json"),
        (b'{"email":"user@example.com","password":NaN}', "application/json"),
        (b'{"email":"user@example.com","password":1e9999}', "application/json"),
        (b"\xff", "application/octet-stream"),
    ],
)
def test_invalid_body_values_cannot_break_validation_error_serialization(body, content_type) -> None:
    response = TestClient(app, raise_server_exceptions=False).post(
        "/auth/login", content=body, headers={"Content-Type": content_type},
    )
    assert response.status_code == 422
    payload = response.json()
    assert payload["error"]["code"] == "validation_error"
    assert payload["error"]["message"] == "Request validation failed"
    assert isinstance(payload["detail"], list)
    assert all("input" not in error and "ctx" not in error for error in payload["detail"])


def test_login_validation_does_not_echo_submitted_password_values() -> None:
    response = TestClient(app).post("/auth/login", json={
        "email": "invalid-email", "password": ["SyntheticPasswordMustNotBeEchoed"],
    })
    assert response.status_code == 422
    assert "SyntheticPasswordMustNotBeEchoed" not in response.text
    assert any(error["loc"] == ["body", "password"] for error in response.json()["detail"])


@pytest.mark.parametrize("location", [("body", "webhook_secret"), ("body",), ("query", "target")])
def test_validation_diagnostics_omit_nested_input_and_exception_context(location) -> None:
    application = FastAPI()
    register_error_handlers(application)

    @application.post("/validation")
    def validation():
        raise RequestValidationError([{
            "loc": location, "msg": "Value error, invalid configuration", "type": "value_error",
            "input": {"nested": {"secret": "SyntheticInputMustNotBeEchoed"}},
            "ctx": {"error": ValueError("SyntheticContextMustNotBeEchoed")},
        }])

    response = TestClient(application).post("/validation")
    assert response.status_code == 422
    assert response.json()["detail"] == [{
        "loc": list(location), "msg": "Value error, invalid configuration", "type": "value_error",
    }]
    assert "SyntheticInputMustNotBeEchoed" not in response.text
    assert "SyntheticContextMustNotBeEchoed" not in response.text
    assert response.headers["cache-control"] == "private, no-store"


def test_database_pool_saturation_is_retriable_and_does_not_leak_exception_text() -> None:
    _ensure_error_contract_routes()

    response = TestClient(app, raise_server_exceptions=False).get("/_test/error-contract-db-timeout")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    payload = response.json()
    assert payload["error"]["code"] == "database_capacity_exceeded"
    assert payload["error"]["request_id"] == response.headers["x-request-id"]
    assert "pool is exhausted" not in response.text


def test_unhandled_errors_are_traceable_without_leaking_internal_context() -> None:
    _ensure_error_contract_routes()

    response = TestClient(app, raise_server_exceptions=False).get(
        "/_test/error-contract-unhandled",
        headers={"x-request-id": "internal-error-test"},
    )

    assert response.status_code == 500
    assert response.json() == {
        "detail": "An unexpected server error occurred",
        "error": {
            "code": "internal_error",
            "message": "An unexpected server error occurred",
            "request_id": "internal-error-test",
        },
    }
    assert response.headers["x-request-id"] == "internal-error-test"
    assert "sensitive internal context" not in response.text


def test_storage_http_errors_use_stable_retryable_codes() -> None:
    _ensure_error_contract_routes()
    client = TestClient(app)

    unavailable = client.get("/_test/error-contract-storage")
    exhausted = client.get("/_test/error-contract-storage?capacity=true")

    assert unavailable.status_code == 503
    assert unavailable.headers["retry-after"] == "5"
    assert unavailable.json()["error"]["code"] == "service_unavailable"
    assert exhausted.status_code == 507
    assert exhausted.headers["retry-after"] == "30"
    assert exhausted.json()["error"]["code"] == "insufficient_storage"
