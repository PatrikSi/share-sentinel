"""Useful exception diagnostics without arguments, SQL, locals or source lines."""

import logging
from collections import deque

_TAG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._<>:")


def _tag(value: str, limit: int = 128) -> str:
    return "".join(char for char in value if char in _TAG_CHARS)[:limit] or "unknown"


def log_safe_exception(logger: logging.Logger, event: str, exc: BaseException, *, request_id: str = "unknown",
                       method: str | None = None, route: str | None = None, latency_ms: int | None = None,
                       code: str | None = None, level: int = logging.ERROR) -> None:
    frames: deque[str] = deque(maxlen=24)
    trace = exc.__traceback__
    for _ in range(128):
        if trace is None:
            break
        frame_code = trace.tb_frame.f_code
        filename = frame_code.co_filename.replace("\\", "/").rsplit("/", 1)[-1]
        frames.append(f"{_tag(filename)}:{_tag(frame_code.co_name)}:{trace.tb_lineno}")
        trace = trace.tb_next
    # Driver SQLSTATEs are fixed protocol codes. Never stringify the original
    # driver exception: SQLAlchemy embeds statements and bound values in it.
    try:
        sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    except Exception:  # noqa: BLE001
        sqlstate = None
    if not isinstance(sqlstate, str) or len(sqlstate) != 5 or any(char not in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" for char in sqlstate):
        sqlstate = "-"
    context = ""
    if method is not None:
        context += f" method={_tag(method, 16)}"
    if route is not None:
        # Only pass a source-defined route template, never request.url/path.
        context += f" path={route}"
    if latency_ms is not None:
        context += f" latency_ms={max(0, int(latency_ms))}"
    if code is not None:
        context += f" code={_tag(code, 80)}"
    logger.log(level, "%s request_id=%s exception_type=%s sqlstate=%s stack=%s%s", _tag(event),
        _tag(request_id if isinstance(request_id, str) else "unknown"),
        _tag(type(exc).__module__ + "." + type(exc).__name__), sqlstate,
        "->".join(frames) or "unavailable", context)
