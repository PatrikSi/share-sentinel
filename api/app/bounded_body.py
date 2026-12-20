"""Bound small management requests before JSON decoding and model validation."""

import asyncio
import json

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute


class BoundedJSONRoute(APIRoute):
    body_budget_bytes = 32768
    body_timeout_seconds = 10
    json_depth_limit = 64

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            if request.method in {"PUT", "POST", "PATCH", "DELETE"}:
                declared = request.headers.get("content-length")
                if declared is not None:
                    try:
                        length = int(declared)
                    except ValueError:
                        raise HTTPException(400, "invalid Content-Length header") from None
                    if length < 0:
                        raise HTTPException(400, "invalid Content-Length header")
                    if length > self.body_budget_bytes:
                        raise HTTPException(413, "JSON request exceeds the byte limit")
                chunks, size = [], 0
                try:
                    async with asyncio.timeout(self.body_timeout_seconds):
                        async for chunk in request.stream():
                            size += len(chunk)
                            if size > self.body_budget_bytes:
                                raise HTTPException(413, "JSON request exceeds the byte limit")
                            chunks.append(chunk)
                except TimeoutError:
                    raise HTTPException(408, "JSON request body timed out") from None
                body = request._body = b"".join(chunks)
                media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if body and (media_type == "application/json" or
                             (media_type.startswith("application/") and media_type.endswith("+json"))):
                    try:
                        # Cache the decoded value as Starlette does. Malformed
                        # JSON stays with FastAPI's normal validation contract;
                        # excessive nesting has a static, non-echoing error.
                        value = json.loads(body)
                    except RecursionError:
                        raise HTTPException(400, "JSON request nesting is too deep") from None
                    except (ValueError, UnicodeDecodeError):
                        pass
                    else:
                        stack = [(value, 0)]
                        while stack:
                            node, depth = stack.pop()
                            if depth > self.json_depth_limit:
                                raise HTTPException(400, "JSON request nesting is too deep")
                            if isinstance(node, dict):
                                stack.extend((child, depth + 1) for child in node.values())
                            elif isinstance(node, list):
                                stack.extend((child, depth + 1) for child in node)
                        request._json = value
            return await handler(request)

        return bounded
