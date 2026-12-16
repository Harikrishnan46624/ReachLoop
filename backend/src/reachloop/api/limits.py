"""Request limits applied before any route runs: body size and a per-client rate.

Both are plain ASGI middleware, so a refused request costs no body read, no database session
and no authentication lookup.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Not limited by rate: liveness probes, and webhooks, which are signed, size-capped per route and
# arrive in bursts from the vendors' shared addresses (Meta and Sarvam retry on any refusal).
UNLIMITED_PREFIXES = ("/healthz", "/readyz", "/v1/webhooks/")
# Buckets kept at most; the longest idle go first, so made-up keys cannot grow memory.
MAX_BUCKETS = 20_000

TOO_LARGE = "The request is too large."


async def _json(
    send: Send, status: int, body: dict[str, Any], headers: list[tuple[bytes, bytes]] = ()
) -> None:
    payload = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
                *headers,
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class BodySizeLimit:
    """Refuse a body over `max_bytes`: at once when Content-Length says so, else as it is read."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        for name, value in scope.get("headers", ()):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    await _json(send, 400, {"detail": "Content-Length is not a number."})
                    return
                if declared > self.max_bytes:
                    await _json(send, 413, {"detail": TOO_LARGE})
                    return
                break

        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_bytes:
                    # FastAPI passes an HTTPException from reading the body through unchanged.
                    raise HTTPException(413, TOO_LARGE)
            return message

        await self.app(scope, counted, send)


class RateLimit:
    """A token bucket per client: `per_minute` a minute on average, at most `burst` at once.

    The client is the credential the request carries (hashed, never stored as sent), else its
    address. Limits are per process, so they bound abuse of one instance, not of the service.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        per_minute: int,
        burst: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.rate = per_minute / 60.0
        self.burst = float(burst)
        self.clock = clock
        self.buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.rate <= 0 or scope["path"].startswith(UNLIMITED_PREFIXES):
            await self.app(scope, receive, send)
            return
        wait = self._take(_client_key(scope))
        if wait > 0:
            await _json(
                send,
                429,
                {
                    "error": {
                        "code": "rate_limited",
                        "message": "Too many requests. Try again shortly.",
                        "details": [],
                    }
                },
                [(b"retry-after", str(max(1, math.ceil(wait))).encode())],
            )
            return
        await self.app(scope, receive, send)

    def _take(self, key: str) -> float:
        """Spend one token; return 0, or the seconds until one is available."""
        now = self.clock()
        tokens, last = self.buckets.pop(key, (self.burst, now))
        tokens = min(self.burst, tokens + (now - last) * self.rate)
        if tokens >= 1:
            tokens -= 1
            wait = 0.0
        else:
            wait = (1 - tokens) / self.rate
        self.buckets[key] = (tokens, now)  # most recently used last
        while len(self.buckets) > MAX_BUCKETS:
            self.buckets.popitem(last=False)
        return wait


def _client_key(scope: Scope) -> str:
    for name, value in scope.get("headers", ()):
        if name in (b"authorization", b"x-api-key") and value:
            return "cred:" + hashlib.sha256(value).hexdigest()[:32]
    client = scope.get("client")
    return f"addr:{client[0] if client else 'unknown'}"


class NoStore:
    """API answers hold workspace data: no shared cache or browser may keep them, and no browser
    may guess their type. Health checks are left alone."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {name.lower() for name, _ in headers}
                if b"cache-control" not in names:
                    headers.append((b"cache-control", b"no-store"))
                if b"x-content-type-options" not in names:
                    headers.append((b"x-content-type-options", b"nosniff"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, with_headers)
