"""The shared knowledge-search cache, against the test database (and Redis, when it is running).

Only approved sets are cached; a hit skips the embedding and the search; a search that fell back
is not kept; a question asked on one call is answered from the cache on the next.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Sequence

import pytest
from sqlalchemy import update

from reachloop.cache import MemoryCache, RedisCache, workspace_pattern
from reachloop.db.models import JourneyJob
from reachloop.knowledge.embeddings import EmbeddingError, HashingEmbedder
from reachloop.services.knowledge import KnowledgeService
from tests.factories import NOW
from tests.integration.conftest import _reachable, auth
from tests.integration.test_mvp_loop import FEES, credit, ours
from tests.integration.test_post_call_loop import Clock, ready_campaign

pytestmark = pytest.mark.integration

REDIS_URL = os.environ.get("REACHLOOP_TEST_REDIS_URL", "redis://:reachloop-dev@127.0.0.1:6380/15")


class CountingEmbedder:
    def __init__(self, *, fail: bool = False) -> None:
        self._inner = HashingEmbedder()
        self.model = self._inner.model
        self.calls = 0
        self._fail = fail

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        if self._fail:
            raise EmbeddingError("embedding service down")
        return await self._inner.embed(texts)


async def _knowledge_set(client, new_workspace) -> tuple[uuid.UUID, str, uuid.UUID, dict[str, str]]:
    workspace_id, key = await new_workspace(name="Cache School")
    h = auth(key)
    created = (await client.post("/v1/knowledge-sets", json={"name": "Admissions"}, headers=h)).json()
    base = f"/v1/knowledge-sets/{created['id']}"
    upload = await client.post(
        f"{base}/documents", files={"file": ("fees.md", FEES, "text/markdown")}, headers=h
    )
    assert upload.status_code == 201, upload.text
    facts = [{"category": "fees", "topic": "Grade 6 tuition", "statement": "Rs 85,000 per year"}]
    assert (await client.put(f"{base}/fact-sheet", json={"facts": facts}, headers=h)).status_code == 200
    return workspace_id, base, uuid.UUID(created["id"]), h


def _service(app_container, embedder, cache) -> KnowledgeService:
    return KnowledgeService(
        app_container.keyring, app_container.knowledge._store, embedder, None, cache=cache
    )


async def test_approved_sets_are_cached_and_a_hit_skips_the_search(client, app_container, new_workspace):
    workspace_id, base, set_id, h = await _knowledge_set(client, new_workspace)
    embedder, cache = CountingEmbedder(), MemoryCache()
    service = _service(app_container, embedder, cache)

    async def ask(query: str):
        async with app_container.db.tenant(workspace_id) as session:
            return await service.search_cached(session, workspace_id, set_id, query, purpose="call")

    draft = await ask("grade 6 tuition fee")
    assert draft.passages and not draft.cached
    assert not (await ask("grade 6 tuition fee")).cached  # a draft can still change: never kept

    approved = await client.post(f"{base}/approve", headers=h)
    assert approved.status_code == 200, approved.text

    embedder.calls = 0
    first = await ask("Grade 6 tuition fee?")
    second = await ask("  grade 6   TUITION fee ")
    assert not first.cached and second.cached
    assert embedder.calls == 1  # the hit embedded nothing
    assert [p.chunk_id for p in second.passages] == [p.chunk_id for p in first.passages]
    assert "85,000" in second.passages[0].content
    assert not (await ask("school bus routes")).cached  # another question is its own entry

    counters = next(iter((await cache.stats(1)).values()))
    assert counters == {"search:call:skip": 2, "search:call:miss": 2, "search:call:hit": 1}


async def test_a_search_that_fell_back_is_not_kept(client, app_container, new_workspace):
    workspace_id, base, set_id, h = await _knowledge_set(client, new_workspace)
    assert (await client.post(f"{base}/approve", headers=h)).status_code == 200
    cache = MemoryCache()
    down = _service(app_container, CountingEmbedder(fail=True), cache)
    async with app_container.db.tenant(workspace_id) as session:
        degraded = await down.search_cached(
            session, workspace_id, set_id, "grade 6 tuition", purpose="whatsapp"
        )
    assert degraded.passages and not degraded.cached  # full-text search still answered

    healthy = _service(app_container, CountingEmbedder(), cache)
    async with app_container.db.tenant(workspace_id) as session:
        fresh = await healthy.search_cached(
            session, workspace_id, set_id, "grade 6 tuition", purpose="whatsapp"
        )
    assert not fresh.cached  # the fallback result was not cached, so the full search ran


async def test_a_question_asked_on_one_call_is_answered_from_the_cache_on_the_next(
    client, admin_db, new_workspace, settings, app_container, monkeypatch
):
    from reachloop.services.dialler import Dialler, RecordingDispatcher

    workspace_id, key, campaign_id, _ = await ready_campaign(client, admin_db, new_workspace)
    cache = MemoryCache()
    monkeypatch.setattr(app_container.knowledge, "_cache", cache)
    await credit(admin_db, workspace_id, "1000", "invoice-cache")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=auth(key))).status_code == 201
    dispatcher = RecordingDispatcher()
    dialler = Dialler(
        settings.model_copy(update={"dial_starts_per_tick": 50}),
        app_container.db,
        app_container.calls,
        app_container.agent_calls,
        dispatcher,
        Clock(NOW),
    )
    try:
        await dialler.tick()
        first, second = ours(dispatcher, workspace_id)[:2]
        for job, query in ((first, "Hostel fees for grade 6?"), (second, "hostel fees for grade 6")):
            response = await client.post(
                f"/v1/agent/attempts/{job.attempt_id}/tools/lookup_knowledge",
                json={"arguments": {"query": query}},
                headers={"Authorization": f"Bearer {job.token}"},
            )
            assert response.status_code == 200 and response.json()["ok"], response.text
        counters = next(iter((await cache.stats(1)).values()))
        assert counters == {"search:call:miss": 1, "search:call:hit": 1}
    finally:
        async with admin_db.tenant(workspace_id) as session:
            await session.execute(
                update(JourneyJob)
                .where(
                    JourneyJob.workspace_id == workspace_id, JourneyJob.status.in_(("scheduled", "running"))
                )
                .values(status="skipped")
            )


async def test_redis_round_trip_counters_and_purge():
    if not _reachable(REDIS_URL):
        pytest.skip("Redis is not reachable; run `docker compose up -d redis`")
    cache = RedisCache.from_url(
        REDIS_URL, timeout_seconds=0.5, max_connections=4, client_name="reachloop-test"
    )
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    counter = f"search:test-{mine.hex[:8]}:hit"
    try:
        assert await cache.ping()
        await cache.put(f"rl:v1:search:{mine}:set:q", b"passages", 60)
        await cache.put(f"rl:v1:search:{theirs}:set:q", b"other", 60)
        assert await cache.get(f"rl:v1:search:{mine}:set:q") == b"passages"

        cache.record(counter)
        cache.record(counter)
        await cache.aclose()  # waits for the counters to be written
        cache = RedisCache.from_url(
            REDIS_URL, timeout_seconds=0.5, max_connections=4, client_name="reachloop-test"
        )
        assert sum(day.get(counter, 0) for day in (await cache.stats(2)).values()) == 2

        assert await cache.purge(workspace_pattern(mine)) == 1
        assert await cache.get(f"rl:v1:search:{mine}:set:q") is None
        assert await cache.get(f"rl:v1:search:{theirs}:set:q") == b"other"
    finally:
        await cache.purge(workspace_pattern(mine))
        await cache.purge(workspace_pattern(theirs))
        await cache.aclose()
