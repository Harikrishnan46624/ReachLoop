"""Hybrid retrieval: Postgres full-text search and vector search, fused, then reranked.

Both searches run inside the caller's workspace transaction, so row-level security confines
them to the workspace, and both filter on the knowledge set. Reciprocal-rank fusion merges the
two lists; an optional cross-encoder reranker (any service with a /rerank endpoint in the Text
Embeddings Inference format) orders the fused candidates. Without one the fused order stands.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import KnowledgeChunk, KnowledgeDocument, KnowledgeSet
from reachloop.knowledge.embeddings import Embedder, EmbeddingError

logger = logging.getLogger("reachloop.knowledge")

RRF_K = 60
CANDIDATES = 10

# English function words: the agent writes queries in English, and requiring these in a
# full-text match would only cost recall.
_STOPWORD_TEXT = (
    "a an and are as at be by can do does for from has have how i if in is it its me my of on or our "
    "please tell that the their there this to us was we what when where which who why will with you "
    "your about any much many there's what's"
)
STOPWORDS = frozenset(_STOPWORD_TEXT.split(" "))
_TERM = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class SearchRun:
    """A search's passages, and whether every stage ran. A run that fell back (the query could not be
    embedded in time, the reranker failed) is fine to answer from but not to keep in a cache."""

    passages: list[Passage]
    complete: bool


@dataclass(frozen=True)
class Passage:
    chunk_id: uuid.UUID
    document: str
    section: str | None
    content: str
    score: float


def tsquery_terms(query: str, *, limit: int = 12) -> str | None:
    """An OR query of the meaningful words. Terms are \\w+ only, so nothing can break the syntax."""
    terms: list[str] = []
    for word in _TERM.findall(query.lower()):
        if word not in STOPWORDS and word not in terms and (len(word) > 1 or word.isdigit()):
            terms.append(word)
    return " | ".join(terms[:limit]) or None


class Reranker(Protocol):
    async def scores(self, query: str, texts: Sequence[str]) -> list[float]: ...


class HttpReranker:
    def __init__(self, url: str, *, timeout: float = 0.2, client: httpx.AsyncClient | None = None) -> None:
        self._url = url.rstrip("/") + "/rerank"
        self._timeout = timeout
        self.cache_id = self._url  # cached results name the reranker that ordered them
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        async with asyncio.timeout(self._timeout):
            response = await self._client.post(self._url, json={"query": query, "texts": list(texts)})
        response.raise_for_status()
        result = [0.0] * len(texts)
        for item in response.json():
            result[int(item["index"])] = float(item["score"])
        return result


async def hybrid_search(
    session: AsyncSession,
    embedder: Embedder,
    knowledge_set_id: uuid.UUID,
    query: str,
    *,
    limit: int = 3,
    reranker: Reranker | None = None,
    embed_timeout: float | None = None,
) -> list[Passage]:
    """The best passages for a query. If the query cannot be embedded in time, full-text search alone."""
    run = await hybrid_search_run(
        session,
        embedder,
        knowledge_set_id,
        query,
        limit=limit,
        reranker=reranker,
        embed_timeout=embed_timeout,
    )
    return run.passages


async def hybrid_search_run(
    session: AsyncSession,
    embedder: Embedder,
    knowledge_set_id: uuid.UUID,
    query: str,
    *,
    limit: int = 3,
    reranker: Reranker | None = None,
    embed_timeout: float | None = None,
) -> SearchRun:
    """hybrid_search, also saying whether any stage fell back."""
    started = time.perf_counter()
    knowledge = await session.get(KnowledgeSet, knowledge_set_id)
    if knowledge is None:
        return SearchRun([], complete=False)
    ranks: dict[uuid.UUID, float] = {}
    complete = True

    vector: list[float] | None = None
    if knowledge.embedding_model == embedder.model:
        try:
            async with asyncio.timeout(embed_timeout):
                [vector] = await embedder.embed([query])
        except (TimeoutError, EmbeddingError, httpx.HTTPError) as exc:
            logger.warning(
                "query embedding failed, using full-text search only: %s",
                type(exc).__name__,
                extra={"event": "knowledge.embedding_failed", "reason": type(exc).__name__},
            )
            complete = False
    elif knowledge.embedding_model is not None:
        logger.warning(
            "knowledge set %s was embedded with %s, not %s; using full-text search only",
            knowledge_set_id,
            knowledge.embedding_model,
            embedder.model,
        )
    if vector is not None:
        distance = KnowledgeChunk.embedding.cosine_distance(vector)
        rows = await session.scalars(
            select(KnowledgeChunk.id)
            .where(KnowledgeChunk.knowledge_set_id == knowledge_set_id, KnowledgeChunk.embedding.is_not(None))
            .order_by(distance)
            .limit(CANDIDATES)
        )
        for rank, chunk_id in enumerate(rows, 1):
            ranks[chunk_id] = ranks.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)

    terms = tsquery_terms(query)
    if terms:
        tsquery = func.to_tsquery("simple", terms)
        rows = await session.scalars(
            select(KnowledgeChunk.id)
            .where(KnowledgeChunk.knowledge_set_id == knowledge_set_id, KnowledgeChunk.tsv.op("@@")(tsquery))
            .order_by(func.ts_rank_cd(KnowledgeChunk.tsv, tsquery).desc(), KnowledgeChunk.ordinal)
            .limit(CANDIDATES)
        )
        for rank, chunk_id in enumerate(rows, 1):
            ranks[chunk_id] = ranks.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank)

    if not ranks:
        return SearchRun([], complete)
    found = (
        await session.execute(
            select(KnowledgeChunk, KnowledgeDocument.filename)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.id.in_(ranks))
        )
    ).all()
    passages = [
        Passage(chunk.id, filename, chunk.section, chunk.content, ranks[chunk.id])
        for chunk, filename in found
    ]
    passages.sort(key=lambda p: (-p.score, str(p.chunk_id)))

    if reranker is not None and len(passages) > 1:
        try:
            scores = await reranker.scores(query, [p.content for p in passages])
            passages = [
                Passage(p.chunk_id, p.document, p.section, p.content, s)
                for s, p in sorted(zip(scores, passages, strict=True), key=lambda pair: -pair[0])
            ]
        except (TimeoutError, httpx.HTTPError, KeyError, ValueError) as exc:
            logger.warning(
                "reranker failed, keeping fused order: %s",
                exc,
                extra={"event": "knowledge.rerank_failed", "reason": type(exc).__name__},
            )
            complete = False

    logger.info(
        "knowledge search returned %d of %d candidates in %d ms",
        min(limit, len(passages)),
        len(passages),
        (time.perf_counter() - started) * 1000,
        extra={
            "event": "knowledge.search",
            "knowledge_set_id": knowledge_set_id,
            "returned": min(limit, len(passages)),
            "candidates": len(passages),
            "complete": complete,
            "latency_ms": round((time.perf_counter() - started) * 1000),
        },
    )
    return SearchRun(passages[:limit], complete)
