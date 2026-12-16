"""One log line per API request, and the request id that ties what a client saw to the logs.

Every response carries an `X-Request-ID` header. A caller may send its own (8 to 64 letters,
digits and . _ : -), so a request can be followed from a client's logs into ours; otherwise one is
made. Every line logged while the request runs carries `request_id`, and the workspace, key and
path ids once they are known, so one id from a client's error report finds the whole request.

The request line leaves out the query string and the client's address: both can hold personal
data (a search for a name, a phone number) that the logs must not keep.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any

from fastapi import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from reachloop.observability.logs import bind, log_context

logger = logging.getLogger("reachloop.api.requests")

REQUEST_ID_HEADER = "x-request-id"
_VALID_ID = re.compile(r"[A-Za-z0-9._:\-]{8,64}")
# Probes call these every few seconds; only a failure of one is worth a line.
QUIET_PATHS = frozenset({"/healthz", "/readyz"})


def _incoming_id(scope: Scope) -> str | None:
    for name, value in scope.get("headers", ()):
        if name == REQUEST_ID_HEADER.encode():
            candidate = value.decode("latin-1").strip()
            return candidate if _VALID_ID.fullmatch(candidate) else None
    return None


def _user_agent(scope: Scope) -> str | None:
    for name, value in scope.get("headers", ()):
        if name == b"user-agent":
            return value.decode("latin-1")[:200]
    return None


def path_ids(path_params: dict[str, Any]) -> dict[str, str]:
    """The ids named in a route's path (campaign_id, contact_id, attempt_id, ...)."""
    return {k: str(v) for k, v in path_params.items() if k.endswith("_id")}


async def bind_path_ids(request: Request) -> None:
    """App-wide dependency: lines logged inside a route carry the ids in its path."""
    bind(**path_ids(request.path_params))


class RequestLog:
    """Plain ASGI middleware, outermost, so refused requests (429, 413) are logged as well."""

    def __init__(self, app: ASGIApp, *, slow_ms: int) -> None:
        self.app = app
        self.slow_ms = slow_ms

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = _incoming_id(scope) or uuid.uuid4().hex
        status = 500  # stays so when the app raises before it answers
        started = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [*message.get("headers", ()), (REQUEST_ID_HEADER.encode(), request_id.encode())]
                message = {**message, "headers": headers}
            await send(message)

        with log_context(request_id=request_id):
            error: BaseException | None = None
            try:
                await self.app(scope, receive, send_with_id)
            except BaseException as exc:
                error = exc
                raise
            finally:
                self._log(scope, status, (time.perf_counter() - started) * 1000, error)

    def _log(self, scope: Scope, status: int, duration_ms: float, error: BaseException | None) -> None:
        path = scope.get("path", "")
        slow = duration_ms >= self.slow_ms
        if path in QUIET_PATHS and status < 400 and not slow:
            return
        route = getattr(scope.get("route"), "path", None)
        if error is not None or status >= 500:
            level = logging.ERROR
        elif status >= 400 or slow:
            level = logging.WARNING
        else:
            level = logging.INFO
        method = scope.get("method", "")
        logger.log(
            level,
            "%s %s -> %d in %d ms%s",
            method,
            route or path,
            status,
            duration_ms,
            " (slow)" if slow else "",
            exc_info=(type(error), error, error.__traceback__) if isinstance(error, Exception) else None,
            extra={
                "event": "http.request",
                "method": method,
                "route": route,
                "path": path,
                "status": status,
                "duration_ms": round(duration_ms, 1),
                "slow": slow,
                "user_agent": _user_agent(scope),
                **path_ids(scope.get("path_params") or {}),
            },
        )
