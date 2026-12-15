"""Body size and rate limits, in front of a stand-in app."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request

from reachloop.api.limits import MAX_BUCKETS, BodySizeLimit, RateLimit


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def echo_app() -> FastAPI:
    app = FastAPI()

    @app.post("/v1/echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    @app.post("/v1/webhooks/meta")
    async def webhook() -> dict[str, str]:
        return {"ok": "yes"}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


def client_for(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def test_a_body_over_the_limit_is_refused_before_it_is_read():
    app = echo_app()
    app.add_middleware(BodySizeLimit, max_bytes=100)
    async with client_for(app) as client:
        assert (await client.post("/v1/echo", content=b"x" * 100)).json() == {"bytes": 100}
        refused = await client.post("/v1/echo", content=b"x" * 101)
        assert refused.status_code == 413
        bad = await client.post("/v1/echo", content=b"x", headers={"content-length": "lots"})
        assert bad.status_code == 400


async def test_a_streamed_body_is_counted_as_it_arrives():
    app = echo_app()
    app.add_middleware(BodySizeLimit, max_bytes=100)

    async def chunks():
        for _ in range(5):
            yield b"x" * 40

    async with client_for(app) as client:
        refused = await client.post("/v1/echo", content=chunks())  # no Content-Length
        assert refused.status_code == 413


async def test_each_client_gets_its_own_bucket_which_refills():
    clock = Clock()
    app = echo_app()
    app.add_middleware(RateLimit, per_minute=60, burst=3, clock=clock)
    alice = {"Authorization": "Bearer key-alice"}
    bob = {"Authorization": "Bearer key-bob"}
    async with client_for(app) as client:
        for _ in range(3):
            assert (await client.post("/v1/echo", headers=alice)).status_code == 200
        limited = await client.post("/v1/echo", headers=alice)
        assert limited.status_code == 429
        assert limited.headers["retry-after"] == "1"
        assert limited.json()["error"]["code"] == "rate_limited"
        assert (await client.post("/v1/echo", headers=bob)).status_code == 200  # someone else

        clock.now += 1.0  # one request a second refills one token
        assert (await client.post("/v1/echo", headers=alice)).status_code == 200
        assert (await client.post("/v1/echo", headers=alice)).status_code == 429


async def test_webhooks_and_health_checks_are_not_limited_and_zero_turns_it_off():
    clock = Clock()
    app = echo_app()
    app.add_middleware(RateLimit, per_minute=60, burst=1, clock=clock)
    async with client_for(app) as client:
        for _ in range(5):
            assert (await client.post("/v1/webhooks/meta")).status_code == 200
            assert (await client.get("/healthz")).status_code == 200
        assert (await client.post("/v1/echo")).status_code == 200
        assert (await client.post("/v1/echo")).status_code == 429  # by address, unauthenticated

    off = echo_app()
    off.add_middleware(RateLimit, per_minute=0, burst=1, clock=clock)
    async with client_for(off) as client:
        for _ in range(5):
            assert (await client.post("/v1/echo")).status_code == 200


@pytest.mark.parametrize("extra", [5])
def test_made_up_keys_cannot_grow_the_bucket_table(extra):
    limiter = RateLimit(echo_app(), per_minute=60, burst=1, clock=Clock())
    for n in range(MAX_BUCKETS + extra):
        limiter._take(f"cred:{n}")
    assert len(limiter.buckets) == MAX_BUCKETS
    assert "cred:0" not in limiter.buckets and f"cred:{MAX_BUCKETS + extra - 1}" in limiter.buckets
