"""The shared cache: keys, expiry, counters, and failing open when Redis is down or slow."""

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import date

import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from reachloop.cache import (
    MAX_VALUE_BYTES,
    MemoryCache,
    NullCache,
    RedisCache,
    normalise_query,
    workspace_pattern,
)
from reachloop.config import Settings
from reachloop.llm.gateway import CircuitBreaker


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("What are the B.Com fees?", "what are the b.com fees"),
        ("  hostel   fees\tfor grade 6 ", "Hostel fees for grade 6?"),
        ("ＢＣＯＭ fees", "bcom fees"),  # full-width letters, as some phone keyboards type them
    ],
)
def test_spelling_variants_of_one_question_share_a_key(a, b):
    assert normalise_query(a) == normalise_query(b)


@pytest.mark.parametrize(("a", "b"), [("B.Com fees", "BBA fees"), ("hostel fees", "hostel fees for girls")])
def test_different_questions_never_share_a_key(a, b):
    assert normalise_query(a) != normalise_query(b)


async def test_memory_cache_expires_entries_and_keeps_the_newest():
    now = [0.0]
    cache = MemoryCache(max_entries=2, clock=lambda: now[0])
    await cache.put("a", b"1", 10)
    await cache.put("b", b"2", 10)
    assert await cache.get("a") == b"1"  # a is now the most recent
    await cache.put("c", b"3", 10)  # b goes first
    assert await cache.get("b") is None and await cache.get("a") == b"1"
    now[0] = 11
    assert await cache.get("a") is None
    await cache.put("big", b"x" * (MAX_VALUE_BYTES + 1), 10)
    assert await cache.get("big") is None


async def test_counters_are_kept_per_day_and_a_workspace_can_be_purged():
    day = [date(2026, 12, 15)]
    cache = MemoryCache(today=lambda: day[0])
    cache.record("search:call:hit")
    cache.record("search:call:hit")
    day[0] = date(2026, 12, 16)
    cache.record("search:call:miss")
    assert await cache.stats(2) == {
        "2026-12-16": {"search:call:miss": 1},
        "2026-12-15": {"search:call:hit": 2},
    }

    mine, theirs = uuid.uuid4(), uuid.uuid4()
    await cache.put(f"rl:v1:search:{mine}:set:q1", b"1", 60)
    await cache.put(f"rl:v1:search:{mine}:set:q2", b"1", 60)
    await cache.put(f"rl:v1:search:{theirs}:set:q1", b"1", 60)
    assert await cache.purge(workspace_pattern(mine)) == 2
    assert await cache.get(f"rl:v1:search:{theirs}:set:q1") == b"1"


async def test_no_cache_misses_and_keeps_nothing():
    cache = NullCache()
    await cache.put("a", b"1", 10)
    assert await cache.get("a") is None and await cache.ping()


class _DownClient:
    def __init__(self) -> None:
        self.calls = 0

    async def get(self, key):
        self.calls += 1
        raise RedisConnectionError("connection refused")

    async def set(self, key, value, ex):
        self.calls += 1
        raise RedisConnectionError("connection refused")

    async def ping(self):
        raise RedisConnectionError("connection refused")

    async def aclose(self):
        return None


class _SlowClient(_DownClient):
    async def get(self, key):
        self.calls += 1
        await asyncio.sleep(5)


async def test_a_redis_outage_never_raises_and_the_breaker_stops_asking():
    client = _DownClient()
    cache = RedisCache(client, timeout_seconds=0.05, breaker=CircuitBreaker(threshold=3, cooldown=60))
    for _ in range(5):
        assert await cache.get("k") is None
        await cache.put("k", b"v", 10)
    assert client.calls == 3  # the breaker opened after three failures; the rest never reached Redis
    assert not await cache.ping()
    cache.record("search:call:hit")  # skipped while the breaker is open, and never raises


async def test_a_slow_redis_costs_one_short_timeout():
    cache = RedisCache(_SlowClient(), timeout_seconds=0.05)
    started = time.perf_counter()
    assert await cache.get("k") is None
    assert time.perf_counter() - started < 1


def _settings(monkeypatch, **env: str) -> Settings:
    for name, value in env.items():
        monkeypatch.setenv(f"REACHLOOP_{name}", value)
    return Settings(_env_file=None)


def test_redis_is_optional_and_its_url_is_checked(monkeypatch):
    assert _settings(monkeypatch).redis_url is None
    settings = _settings(monkeypatch, REDIS_URL="redis://:s3cret-pass@localhost:6380/0")
    assert "s3cret-pass" not in repr(settings)
    with pytest.raises(ValidationError, match="REACHLOOP_REDIS_URL must look like") as error:
        _settings(monkeypatch, REDIS_URL="http://:s3cret-pass@localhost:6380")
    assert "s3cret-pass" not in str(error.value)


@pytest.mark.parametrize(
    "url",
    ["redis://:s3cret-pass@cache.internal:6379/0", "rediss://cache.internal:6380/0"],
)
def test_production_redis_needs_tls_and_a_password(monkeypatch, url):
    with pytest.raises(ValidationError, match="TLS") as error:
        _settings(monkeypatch, ENV="prod", REDIS_URL=url)
    assert "s3cret-pass" not in str(error.value)
    assert _settings(
        monkeypatch, ENV="prod", REDIS_URL="rediss://:s3cret-pass@cache.internal:6380/0"
    ).redis_url
