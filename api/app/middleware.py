import asyncio
import logging
import time
import uuid

from fastapi import Request
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

from app import metrics
from app.error_handlers import unhandled_exception_handler
from app.safe_logging import log_safe_exception

logger = logging.getLogger("share_sentinel.api")
_REQUEST_ID_ALLOWED_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._")


class RequestContextMiddleware:
    """Keep the complete HTTP lifecycle inside the safe diagnostic boundary.

    A BaseHTTPMiddleware dispatch only owns response construction. Streaming
    and background exceptions can escape afterward and Uvicorn logs their raw
    arguments. This ASGI boundary owns those phases too, without completing a
    failed stream or interfering with the application's cleanup finally blocks.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        request_id = _normalize_request_id(request.headers.get("x-request-id"))
        request.state.request_id = request_id
        started = time.perf_counter()
        response_started = False
        response_completed = False
        failure_type: str | None = None

        async def send_with_context(message):
            nonlocal response_started, response_completed
            if message["type"] == "http.response.start":
                if response_started:
                    raise RuntimeError("HTTP response was started twice")
                headers = MutableHeaders(scope=message)
                _apply_security_headers(request, headers, request_id, message["status"])
                response_started = True
                status_code = message["status"]
                # Keep the existing first-header timing/status contract. A
                # later stream failure gets its own safe error diagnostic.
                elapsed_seconds = max(0.0, time.perf_counter() - started)
                path_label = _normalize_metric_path(request)
                metrics.record_http_request(request.method, path_label, status_code, elapsed_seconds)
                if failure_type is not None:
                    metrics.record_http_error(request.method, path_label, failure_type)
                elif status_code >= 500:
                    metrics.record_http_error(request.method, path_label, "http_5xx")
                elif status_code >= 400:
                    metrics.record_http_error(request.method, path_label, "http_4xx")
                logger.info("request method=%s path=%s status=%s latency_ms=%s request_id=%s", request.method,
                    path_label, status_code, int(elapsed_seconds * 1000), request_id)
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                response_completed = True

        def record_failure(exc: BaseException, *, cancelled: bool = False) -> None:
            nonlocal failure_type
            failure_type = type(exc).__name__
            elapsed_seconds = max(0.0, time.perf_counter() - started)
            path_label = _normalize_metric_path(request)
            if response_started:
                metrics.record_http_error(request.method, path_label, failure_type)
            event = ("request_cancelled" if cancelled else "response_background_failed" if response_completed
                else "response_stream_failed" if response_started else "request_failed")
            log_safe_exception(logger, event, exc, request_id=request_id, method=request.method,
                route=path_label, latency_ms=int(elapsed_seconds * 1000), level=logging.WARNING if cancelled else logging.ERROR)

        async def send_error_response(exc: BaseException) -> None:
            if response_started:
                return
            try:
                response = await unhandled_exception_handler(request, exc)
                await response(scope, receive, send_with_context)
            except asyncio.CancelledError as cancelled:
                record_failure(cancelled, cancelled=True)
                raise asyncio.CancelledError() from None
            except Exception as send_error:
                # A disconnected transport can fail while sending the generic
                # error too. Never pass its arguments back to server logging.
                log_safe_exception(logger, "request_error_response_failed", send_error, request_id=request_id,
                    method=request.method, route=_normalize_metric_path(request))

        try:
            await self.app(scope, receive, send_with_context)
        except asyncio.CancelledError as exc:
            record_failure(exc, cancelled=True)
            await send_error_response(exc)
            # Preserve cancellation control flow without exposing its original
            # arguments/context in an outer ASGI server's exception formatter.
            raise asyncio.CancelledError() from None
        except Exception as exc:
            record_failure(exc)
            await send_error_response(exc)
            # After headers, returning without a final body lets Uvicorn close
            # an incomplete stream with a static protocol error. Sending an
            # empty final chunk would misrepresent truncated evidence as done.


def _apply_security_headers(request: Request, headers: MutableHeaders, request_id: str, status_code: int) -> None:
    headers["X-Request-ID"] = request_id
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    # OIDC authorization codes and state arrive in the callback query.
    # Prevent the redirect/navigation chain from forwarding that URL in a
    # same-origin Referer header even though application logs are path-only.
    headers["Referrer-Policy"] = (
        "no-referrer"
        if request.url.path.endswith("/auth/oidc/callback")
        else "strict-origin-when-cross-origin"
    )
    headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=()"
    if request.url.path.startswith("/auth/") or "set-cookie" in headers:
        if "no-store" not in {
            value.strip().lower() for value in headers.get("cache-control", "").split(",")
        }:
            headers["Cache-Control"] = "no-store"
        headers["Pragma"] = "no-cache"
    else:
        content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        is_json = content_type == "application/json" or content_type.endswith("+json")
        if is_json and (getattr(request.state, "authenticated", False) or status_code in {401, 403}):
            # Ordinary project JSON must not outlive its authorization in a
            # browser/shared HTTP cache. Keep stronger download policies.
            directives = {
                value.strip().lower()
                for value in headers.get("cache-control", "").split(",")
            }
            if "no-store" not in directives:
                headers["Cache-Control"] = "private, no-store"
            headers.setdefault("Pragma", "no-cache")


def _normalize_request_id(raw_request_id: str | None) -> str:
    generated = str(uuid.uuid4())
    if not raw_request_id:
        return generated

    candidate = raw_request_id.strip()
    if not candidate:
        return generated

    sanitized = "".join(char for char in candidate if char in _REQUEST_ID_ALLOWED_CHARS)
    if not sanitized:
        return generated

    return sanitized[:128]


def _normalize_metric_path(request: Request) -> str:
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path.strip():
        return route_path
    return "__unmatched__"
