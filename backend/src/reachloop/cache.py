"""A shared cache for answers that are the same for everyone: Redis in deployment, nothing without it.

What may be cached: results derived only from an institution's approved, unchangeable material,
such as knowledge-search passages for an approved knowledge set. What may not: anything about a
person (their messages, memory, contact details), and anything from a draft that can still change.
Keys are hashed, so a person's question never appears in Redis.

The cache fails open. Every read and write is bounded by a short timeout (100 ms by default) and never
raises. After five failures in a row a circuit breaker skips Redis for 30 seconds, then lets one
request try again: an outage costs a few requests one timeout each, and the rest nothing, while
answers come from PostgreSQL as before.

Hits and misses are counted per day in Redis (`reachloop cache stats`), which is how to tell
whether a cache earns its place.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from reachloop.llm.gateway import CircuitBreaker

logger = logging.getLogger("reachloop.cache")

PREFIX = "rl:v1"  # raise the version when a cached value's format changes: old keys then age out
MAX_VALUE_BYTES = 256 * 1024
STATS_DAYS_KEPT = 40
_BREAKER_KEY = "redis"


def stats_key(day: date) -> str:
    return f"{PREFIX}:stats:{day.isoformat()}"


def workspace_pattern(workspace_id: uuid.UUID) -> str:
    """Every key holding a workspace's material, for `reachloop cache purge`."""
    return f"{PREFIX}:*:{workspace_id}:*"


def normalise_query(text: str) -> str:
    """Spelling-level variants of one question share a key; different questions never do.

    Only case, Unicode form, spacing and the punctuation around the question are ignored:
    "What are the B.Com fees?" and "what are the b.com fees" match, "B.Com fees" and "BBA fees"
    do not. Anything looser belongs in a semantic cache, with its own evaluation.
    """
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(text.split()).strip(" ?!.,;:'\"")


def digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


class Cache(Protocol):
    """get, put and record never raise: a cache problem must never fail a call or a message."""

    kind: str

    async def get(self, key: str) -> bytes | None: ...

    async def put(self, key: str, value: bytes, ttl_seconds: int) -> None: ...

    def record(self, counter: str) -> None:
        """Count one event (for example "search:call:hit") for today, without waiting."""
        ...

    async def ping(self) -> bool: ...

    async def stats(self, days: int) -> dict[str, dict[str, int]]:
        """Counters per day, newest first. Raises if the cache cannot be read."""
        ...

    async def purge(self, pattern: str) -> int:
        """Delete the keys matching a glob pattern; returns how many. Raises on failure."""
        ...

    async def aclose(self) -> None: ...


class NullCache:
    """No cache configured: every read misses and nothing is kept."""

    kind = "off"

    async def get(self, key: str) -> bytes | None:
        return None

    async def put(self, key: str, value: bytes, ttl_seconds: int) -> None:
        return None

    def record(self, counter: str) -> None:
        return None

    async def ping(self) -> bool:
        return True

    async def stats(self, days: int) -> dict[str, dict[str, int]]:
        return {}

    async def purge(self, pattern: str) -> int:
        return 0

    async def aclose(self) -> None:
        return None


class MemoryCache:
    """One process's cache, bounded and with expiry. For tests and single-process tools."""

    kind = "memory"

    def __init__(
        self,
        *,
        max_entries: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        self._entries: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        self._max_entries = max_entries
        self._clock = clock
        self._today = today
        self._counters: dict[str, dict[str, int]] = {}

    async def get(self, key: str) -> bytes | None:
        found = self._entries.get(key)
        if found is None:
            return None
        expires, value = found
        if self._clock() >= expires:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    async def put(self, key: str, value: bytes, ttl_seconds: int) -> None:
        if len(value) > MAX_VALUE_BYTES:
            return
        self._entries[key] = (self._clock() + ttl_seconds, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def record(self, counter: str) -> None:
        day = self._counters.setdefault(self._today().isoformat(), {})
        day[counter] = day.get(counter, 0) + 1

    async def ping(self) -> bool:
        return True

    async def stats(self, days: int) -> dict[str, dict[str, int]]:
        today = self._today()
        wanted = [(today - timedelta(days=n)).isoformat() for n in range(days)]
        return {d: dict(self._counters[d]) for d in wanted if d in self._counters}

    async def purge(self, pattern: str) -> int:
        from fnmatch import fnmatchcase

        doomed = [k for k in self._entries if fnmatchcase(k, pattern)]
        for key in doomed:
            del self._entries[key]
        return len(doomed)

    async def aclose(self) -> None:
        self._entries.clear()


class RedisCache:
    """Redis (or Valkey) through one connection pool per process.

    No client-side retries: on the call path a retry costs more than the miss it would save.
    """

    kind = "redis"

    def __init__(
        self,
        client: object,
        *,
        timeout_seconds: float,
        breaker: CircuitBreaker | None = None,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        from redis.exceptions import RedisError

        self._client = client  # redis.asyncio.Redis; typed loosely so tests can pass a fake
        self._timeout = timeout_seconds
        self._breaker = breaker or CircuitBreaker(threshold=5, cooldown=30.0)
        self._today = today
        self._errors: tuple[type[BaseException], ...] = (RedisError, OSError, TimeoutError)
        self._pending: set[asyncio.Task[None]] = set()
        self._failing = False  # logs once when Redis starts failing, and once when it recovers

    @classmethod
    def from_url(
        cls, url: str, *, timeout_seconds: float, max_connections: int, client_name: str
    ) -> RedisCache:
        from redis.asyncio import Redis
        from redis.asyncio.retry import Retry
        from redis.backoff import NoBackoff

        client = Redis.from_url(
            url,
            socket_timeout=timeout_seconds,
            socket_connect_timeout=max(timeout_seconds, 0.5),
            health_check_interval=30,
            max_connections=max_connections,
            retry=Retry(NoBackoff(), 0),
            retry_on_timeout=False,
            client_name=client_name,
        )
        return cls(client, timeout_seconds=timeout_seconds)

    def _failed(self, operation: str, exc: BaseException) -> None:
        self._breaker.failure(_BREAKER_KEY)
        if not self._failing:
            self._failing = True
            logger.warning("cache %s failed (%s); answering without the cache", operation, type(exc).__name__)

    def _succeeded(self) -> None:
        self._breaker.success(_BREAKER_KEY)
        if self._failing:
            self._failing = False
            logger.info("cache answers again")

    async def get(self, key: str) -> bytes | None:
        if not self._breaker.allows(_BREAKER_KEY):
            return None
        try:
            async with asyncio.timeout(self._timeout):
                value = await self._client.get(key)  # type: ignore[attr-defined]
        except self._errors as exc:
            self._failed("read", exc)
            return None
        self._succeeded()
        return value if isinstance(value, bytes) else None

    async def put(self, key: str, value: bytes, ttl_seconds: int) -> None:
        if len(value) > MAX_VALUE_BYTES or not self._breaker.allows(_BREAKER_KEY):
            return
        try:
            async with asyncio.timeout(self._timeout):
                await self._client.set(key, value, ex=ttl_seconds)  # type: ignore[attr-defined]
        except self._errors as exc:
            self._failed("write", exc)
            return
        self._succeeded()

    def record(self, counter: str) -> None:
        if not self._breaker.allows(_BREAKER_KEY):
            return
        task = asyncio.get_running_loop().create_task(self._increment(counter))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _increment(self, counter: str) -> None:
        key = stats_key(self._today())
        try:
            async with asyncio.timeout(self._timeout * 2):
                pipe = self._client.pipeline(transaction=False)  # type: ignore[attr-defined]
                pipe.hincrby(key, counter, 1)
                pipe.expire(key, STATS_DAYS_KEPT * 86_400)
                await pipe.execute()
        except self._errors as exc:
            self._failed("count", exc)

    async def ping(self) -> bool:
        try:
            async with asyncio.timeout(max(self._timeout, 0.5)):
                return bool(await self._client.ping())  # type: ignore[attr-defined]
        except self._errors:
            return False

    async def stats(self, days: int) -> dict[str, dict[str, int]]:
        today = self._today()
        result: dict[str, dict[str, int]] = {}
        for n in range(days):
            day = today - timedelta(days=n)
            raw = await self._client.hgetall(stats_key(day))  # type: ignore[attr-defined]
            if raw:
                result[day.isoformat()] = {
                    (k.decode() if isinstance(k, bytes) else str(k)): int(v) for k, v in raw.items()
                }
        return result

    async def purge(self, pattern: str) -> int:
        removed = 0
        batch: list[bytes] = []
        async for key in self._client.scan_iter(match=pattern, count=500):  # type: ignore[attr-defined]
            batch.append(key)
            if len(batch) >= 500:
                removed += await self._client.unlink(*batch)  # type: ignore[attr-defined]
                batch = []
        if batch:
            removed += await self._client.unlink(*batch)  # type: ignore[attr-defined]
        return removed

    async def aclose(self) -> None:
        if self._pending:
            await asyncio.wait(self._pending, timeout=1.0)
        await self._client.aclose()  # type: ignore[attr-defined]
