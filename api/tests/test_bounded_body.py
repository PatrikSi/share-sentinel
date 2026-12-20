import asyncio
import json

import pytest
from app.bounded_body import BoundedJSONRoute
from app.error_handlers import register_error_handlers
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient


def _app(route_class=BoundedJSONRoute):
    app = FastAPI()
    register_error_handlers(app)
    router = APIRouter(route_class=route_class)

    @router.post("/management")
    def management(payload: dict):
        return {"accepted": payload.get("message")}

    app.include_router(router)
    return app


@pytest.mark.parametrize("content_type", ["application/json", "application/problem+json; charset=UTF-8"])
def test_bounded_route_preserves_supported_json_decoding(content_type):
    headers = {"Content-Type": content_type} if content_type else {}
    with TestClient(_app()) as client:
        response = client.post("/management", headers=headers, content='{"message":"retained"}')
    assert response.status_code == 200 and response.json() == {"accepted": "retained"}


def test_missing_content_type_keeps_the_frameworks_strict_json_contract():
    with TestClient(_app()) as client:
        response = client.post("/management", content='{"message":"retained"}')
    assert response.status_code == 422


def test_malformed_json_preserves_fastapi_structured_validation_error():
    with TestClient(_app()) as client:
        response = client.post("/management", headers={"Content-Type": "application/json"}, content='{"message":')
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert "input" not in response.text


def test_chunked_body_budget_does_not_depend_on_content_length():
    with TestClient(_app()) as client:
        response = client.post("/management", headers={"Content-Type": "application/json", "Content-Length": "1"},
            content=iter([b" " * 20000, b" " * 20000]))
    assert response.status_code == 413
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("declared", ["-1", "not-an-integer"])
def test_invalid_declared_length_is_a_static_client_error(declared):
    with TestClient(_app()) as client:
        response = client.post("/management", headers={"Content-Length": declared}, content=b"{}")
    assert response.status_code == 400
    assert "not-an-integer" not in response.text


def test_body_read_deadline_is_enforced_at_the_asgi_receive_boundary():
    class ShortDeadline(BoundedJSONRoute):
        body_timeout_seconds = 0.01

    app = _app(ShortDeadline)
    sent = []

    async def receive():
        await asyncio.sleep(0.1)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": "/management", "query_string": b"", "headers": [],
        "client": ("127.0.0.1", 1234), "server": ("testserver", 80)}, receive, send))
    assert sent[0]["status"] == 408
    assert json.loads(sent[1]["body"])["detail"] == "JSON request body timed out"
