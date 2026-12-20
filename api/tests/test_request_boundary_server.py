"""Exercise the complete diagnostic boundary, including real Uvicorn logs."""

import asyncio
import http.client
import logging
import socket
import threading
import time

import pytest
import uvicorn
from app.error_handlers import register_error_handlers
from app.middleware import RequestContextMiddleware
from fastapi import FastAPI
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.exc import IntegrityError
from starlette.background import BackgroundTask

CANARY = "SYNTHETIC_UNHANDLED_PASSWORD_CANARY"


@pytest.mark.parametrize("phase", ["runtime", "sql", "stream", "background", "cancelled"])
def test_real_uvicorn_never_formats_original_exception_arguments_and_closes_failed_streams(caplog, monkeypatch, phase):
    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    cleanup = threading.Event()

    def failed_background():
        cleanup.set()
        raise RuntimeError(CANARY)

    @app.get("/synthetic-failure")
    async def failure():
        if phase == "stream":
            async def stream():
                try:
                    yield b"admitted-prefix"
                    raise RuntimeError(CANARY)
                finally:
                    cleanup.set()
            return StreamingResponse(stream(), headers={"Cache-Control": "no-store"})
        if phase == "background":
            return Response(b"completed", background=BackgroundTask(failed_background))
        try:
            if phase == "sql":
                raise IntegrityError("SELECT confidential_value WHERE password=:password", {"password": CANARY}, RuntimeError(CANARY))
            if phase == "cancelled":
                raise asyncio.CancelledError(CANARY)
            raise RuntimeError(CANARY)
        finally:
            cleanup.set()

    # Include every server logger, especially uvicorn.error. Access logging is
    # disabled exactly as in the API image; suppressing it alone was not enough.
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "propagate", True)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None, lifespan="off", log_level="warning",
        timeout_keep_alive=0, limit_max_requests=4))
    worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    worker.start()
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        client.request("GET", "/synthetic-failure", headers={"X-Request-ID": "safe-real-server-request"})
        response = client.getresponse()
        assert response.getheader("X-Request-ID") == "safe-real-server-request"
        if phase == "stream":
            assert response.status == 200
            with pytest.raises(http.client.IncompleteRead) as incomplete:
                response.read()
            assert incomplete.value.partial == b"admitted-prefix"
        else:
            body = response.read()
            assert response.status == (200 if phase == "background" else 500)
            assert CANARY.encode() not in body
            if phase != "background":
                assert response.getheader("Cache-Control") == "private, no-store"
                assert response.getheader("X-Content-Type-Options") == "nosniff"
        assert cleanup.wait(timeout=2)
    finally:
        client.close()
        server.should_exit = True
        worker.join(timeout=3)
        listener.close()
        assert not worker.is_alive()
    assert CANARY not in caplog.text and "SELECT confidential_value" not in caplog.text
    safe_records = [record for record in caplog.records if record.name == "share_sentinel.api"]
    assert safe_records
    diagnostics = "\n".join(record.getMessage() for record in safe_records)
    assert "safe-real-server-request" in diagnostics and "failure" in diagnostics
    assert {"sql": "IntegrityError", "cancelled": "CancelledError"}.get(phase, "RuntimeError") in diagnostics
    if phase == "stream":
        assert "response_stream_failed" in diagnostics
    if phase == "background":
        assert "response_background_failed" in diagnostics


@pytest.mark.parametrize("after_headers", [False, True])
def test_cancellation_keeps_cleanup_control_flow_and_never_completes_partial_response(caplog, after_headers):
    sent, cleaned = [], []

    async def app(_scope, _receive, send):
        try:
            if after_headers:
                await send({"type": "http.response.start", "status": 200, "headers": []})
                await send({"type": "http.response.body", "body": b"prefix", "more_body": True})
            raise asyncio.CancelledError(CANARY)
        finally:
            cleaned.append(True)

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    caplog.set_level(logging.WARNING)
    scope = {"type": "http", "method": "GET", "path": "/cancelled", "headers": [], "query_string": b""}
    with pytest.raises(asyncio.CancelledError) as error:
        asyncio.run(RequestContextMiddleware(app)(scope, receive, send))
    assert cleaned == [True] and str(error.value) == "" and error.value.__suppress_context__
    assert CANARY not in caplog.text and "CancelledError" in caplog.text
    if after_headers:
        assert sent[-1]["more_body"] is True
    else:
        assert sent[0]["status"] == 500
        assert (b"cache-control", b"private, no-store") in sent[0]["headers"]
