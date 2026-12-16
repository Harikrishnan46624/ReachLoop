"""Knowledge sets: upload documents, extract and edit the fact sheet, approve it, search it.

Parsing, embedding and fact-sheet extraction take seconds, so they run outside database
transactions: prepare_document and extract_fact_sheet do the slow part, and the store_* methods
write the result in a short transaction. Approving a set is a human approval step and is
audited; an approved set never changes, and revising it makes a new draft version.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.cache import PREFIX, Cache, NullCache, digest, normalise_query
from reachloop.costs.rates import rate_card
from reachloop.db.models import KnowledgeChunk, KnowledgeDocument, KnowledgeSet
from reachloop.domain.text import strip_nul
from reachloop.knowledge.chunking import Chunk, chunk_sections
from reachloop.knowledge.embeddings import Embedder, EmbeddingError
from reachloop.knowledge.fact_sheet import (
    Extraction,
    FactSheet,
    FactSheetExtractor,
    SourcePassage,
    render_pack,
)
from reachloop.knowledge.parsing import DocumentError, parse_document
from reachloop.knowledge.search import Passage, Reranker, hybrid_search, hybrid_search_run
from reachloop.llm.gateway import estimate_tokens
from reachloop.llm.registry import model_registry
from reachloop.llm.types import Attribution, BudgetExceeded, ModelCall, ModelError
from reachloop.observability import tracing
from reachloop.services.common import (
    Actor,
    KeyRing,
    ServiceError,
    audit,
    conflict,
    invalid,
    not_found,
    object_context,
)
from reachloop.services.usage import CostOwner, embedding_line, model_call_lines
from reachloop.storage.objects import ObjectStore

logger = logging.getLogger(__name__)

MAX_CHUNKS_PER_DOCUMENT = 2_000
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class PreparedDocument:
    filename: str
    content_type: str | None
    data: bytes
    sha256: str
    chunks: list[Chunk]
    vectors: list[list[float]]
    embedding_model: str
    embedding_tokens: int  # estimated, as the embedding API's usage is not read


@dataclass(frozen=True)
class SearchResult:
    passages: list[Passage]
    # Served from the cache: no query was embedded, so no embedding cost is recorded.
    cached: bool


def _encode(passages: Sequence[Passage]) -> bytes:
    return json.dumps(
        [
            {"c": str(p.chunk_id), "d": p.document, "s": p.section, "t": p.content, "r": p.score}
            for p in passages
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _decode(raw: bytes) -> list[Passage] | None:
    try:
        return [
            Passage(uuid.UUID(item["c"]), item["d"], item["s"], item["t"], float(item["r"]))
            for item in json.loads(raw)
        ]
    except (ValueError, KeyError, TypeError):
        return None  # written by another version, or damaged: search again


@dataclass
class FactSheetFailed(ServiceError):
    """Generation failed; `calls` are the model calls already made, so their cost is still recorded."""

    calls: tuple[ModelCall, ...] = field(default=())


class KnowledgeService:
    def __init__(
        self,
        keyring: KeyRing,
        store: ObjectStore,
        embedder: Embedder,
        extractor: FactSheetExtractor | None,
        *,
        reranker: Reranker | None = None,
        max_upload_bytes: int = 20 * 1024 * 1024,
        cache: Cache | None = None,
        cache_ttl_seconds: int = 86_400,
    ) -> None:
        self._keyring = keyring
        self._store = store
        self.embedder = embedder
        self._extractor = extractor
        self._reranker = reranker
        self._max_upload_bytes = max_upload_bytes
        self._cache: Cache = cache or NullCache()
        self._cache_ttl = cache_ttl_seconds

    # --- Sets --------------------------------------------------------------------------------

    async def create_set(
        self, session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, *, name: str
    ) -> KnowledgeSet:
        knowledge = KnowledgeSet(workspace_id=workspace_id, name=name.strip()[:200] or "Knowledge")
        session.add(knowledge)
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_set.created",
            target_type="knowledge_set",
            target_id=knowledge.id,
        )
        return knowledge

    async def get_set(
        self, session: AsyncSession, set_id: uuid.UUID, *, for_update: bool = False
    ) -> KnowledgeSet:
        query = select(KnowledgeSet).where(KnowledgeSet.id == set_id)
        found = await session.scalar(query.with_for_update() if for_update else query)
        if found is None:
            raise not_found("Knowledge set")
        return found

    async def list_sets(self, session: AsyncSession) -> list[KnowledgeSet]:
        return list(await session.scalars(select(KnowledgeSet).order_by(KnowledgeSet.created_at.desc())))

    async def documents(self, session: AsyncSession, set_id: uuid.UUID) -> list[KnowledgeDocument]:
        return list(
            await session.scalars(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.knowledge_set_id == set_id)
                .order_by(KnowledgeDocument.created_at)
            )
        )

    @staticmethod
    def _require_draft(knowledge: KnowledgeSet) -> None:
        if knowledge.status != "draft":
            raise conflict(
                "knowledge_set_not_draft",
                "This knowledge set is approved or retired and cannot change; revise it to make a new draft.",
            )

    # --- Documents ---------------------------------------------------------------------------

    async def prepare_document(
        self, filename: str, content_type: str | None, data: bytes
    ) -> PreparedDocument:
        """Parse, chunk and embed. No database work; call before opening a transaction."""
        if not data:
            raise invalid("empty_file", "The file is empty.")
        if len(data) > self._max_upload_bytes:
            raise invalid(
                "file_too_large", f"Files may be at most {self._max_upload_bytes // (1024 * 1024)} MB."
            )
        try:
            sections = await asyncio.to_thread(parse_document, filename, data)
        except DocumentError as exc:
            raise invalid("document_unreadable", str(exc)) from exc
        chunks = chunk_sections(sections)
        if len(chunks) > MAX_CHUNKS_PER_DOCUMENT:
            raise invalid(
                "document_too_long", f"A document may give at most {MAX_CHUNKS_PER_DOCUMENT} passages."
            )
        texts = [c.embedding_text() for c in chunks]
        try:
            vectors = await self.embedder.embed(texts)
        except EmbeddingError as exc:
            raise ServiceError(
                "embedding_unavailable", "The embedding service failed; try again.", status=503
            ) from exc
        return PreparedDocument(
            filename=strip_nul(filename)[:255],
            content_type=content_type,
            data=data,
            sha256=hashlib.sha256(data).hexdigest(),
            chunks=chunks,
            vectors=vectors,
            embedding_model=self.embedder.model,
            embedding_tokens=sum(estimate_tokens(t) for t in texts),
        )

    async def store_document(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        set_id: uuid.UUID,
        prepared: PreparedDocument,
    ) -> KnowledgeDocument:
        knowledge = await self.get_set(session, set_id, for_update=True)
        self._require_draft(knowledge)
        if knowledge.embedding_model not in (None, prepared.embedding_model):
            raise conflict(
                "embedding_model_changed",
                f"This set was embedded with {knowledge.embedding_model}; make a new set for the new model.",
            )
        duplicate = await session.scalar(
            select(KnowledgeDocument.id).where(
                KnowledgeDocument.knowledge_set_id == set_id, KnowledgeDocument.sha256 == prepared.sha256
            )
        )
        if duplicate is not None:
            raise conflict("document_exists", "This file is already in the knowledge set.")

        document_id = uuid.uuid4()
        safe = _SAFE_NAME.sub("_", prepared.filename)[-100:] or "document"
        key = f"{workspace_id}/knowledge/{set_id}/{document_id}/{safe}"
        cipher = await self._keyring.cipher(session, workspace_id)
        await self._store.put(key, cipher.encrypt(prepared.data, object_context(key)))

        offset = await session.scalar(
            select(func.coalesce(func.max(KnowledgeChunk.ordinal) + 1, 0)).where(
                KnowledgeChunk.knowledge_set_id == set_id
            )
        )
        document = KnowledgeDocument(
            id=document_id,
            workspace_id=workspace_id,
            knowledge_set_id=set_id,
            filename=prepared.filename,
            object_key=key,
            sha256=prepared.sha256,
            content_type=prepared.content_type,
            size_bytes=len(prepared.data),
            chunk_count=len(prepared.chunks),
        )
        session.add(document)
        await session.flush()
        session.add_all(
            KnowledgeChunk(
                workspace_id=workspace_id,
                knowledge_set_id=set_id,
                document_id=document_id,
                ordinal=(offset or 0) + chunk.ordinal,
                section=chunk.section,
                content=chunk.content,
                token_count=chunk.token_count,
                embedding=vector,
            )
            for chunk, vector in zip(prepared.chunks, prepared.vectors, strict=True)
        )
        knowledge.embedding_model = prepared.embedding_model
        session.add(
            embedding_line(
                CostOwner.knowledge_set(workspace_id, set_id),
                "embedding:knowledge_ingest",
                model=prepared.embedding_model,
                tokens=prepared.embedding_tokens,
                card=rate_card(),
            )
        )
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_document.added",
            target_type="knowledge_set",
            target_id=set_id,
            data={"document_id": str(document_id), "chunks": len(prepared.chunks), "sha256": prepared.sha256},
        )
        return document

    async def remove_document(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        set_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> None:
        knowledge = await self.get_set(session, set_id, for_update=True)
        self._require_draft(knowledge)
        removed = await session.execute(
            delete(KnowledgeDocument).where(
                KnowledgeDocument.id == document_id, KnowledgeDocument.knowledge_set_id == set_id
            )
        )
        if removed.rowcount == 0:
            raise not_found("Knowledge document")
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_document.removed",
            target_type="knowledge_set",
            target_id=set_id,
            data={"document_id": str(document_id)},
        )

    # --- Fact sheet --------------------------------------------------------------------------

    async def source_passages(self, session: AsyncSession, set_id: uuid.UUID) -> list[SourcePassage]:
        rows = (
            await session.execute(
                select(KnowledgeChunk, KnowledgeDocument.filename)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
                .where(KnowledgeChunk.knowledge_set_id == set_id)
                .order_by(KnowledgeChunk.ordinal)
            )
        ).all()
        return [SourcePassage(chunk.id, filename, chunk.section, chunk.content) for chunk, filename in rows]

    async def extract_fact_sheet(
        self, workspace_id: uuid.UUID, set_id: uuid.UUID, institution_name: str, passages: list[SourcePassage]
    ) -> Extraction:
        """The model call. No database work; run between two short transactions."""
        if not passages:
            raise invalid("no_documents", "Upload at least one document before generating the fact sheet.")
        if self._extractor is None:
            raise ServiceError(
                "fact_sheet_unavailable", "Fact sheet generation is not configured.", status=503
            )
        try:
            with tracing.trace_attributes(
                tags=["fact-sheet"],
                metadata={"workspace_id": workspace_id, "knowledge_set_id": set_id},
            ):
                return await self._extractor.extract(
                    institution_name, passages, Attribution(workspace_id, "knowledge_set", set_id)
                )
        except BudgetExceeded as exc:
            raise FactSheetFailed(
                "documents_too_long",
                "A document section is too long to draft facts from. Split the document and upload it again.",
                status=422,
                calls=exc.calls,
            ) from exc
        except ModelError as exc:
            logger.warning("fact sheet generation failed for knowledge set %s: %s", set_id, exc)
            raise FactSheetFailed(
                "model_unavailable",
                "The language model could not draft the fact sheet. Try again in a few minutes.",
                status=503,
                calls=exc.calls,
            ) from exc

    def record_model_calls(
        self, session: AsyncSession, workspace_id: uuid.UUID, set_id: uuid.UUID, calls: Sequence[ModelCall]
    ) -> None:
        """Usage and cost of the fact-sheet model calls, including those of a failed generation."""
        owner = CostOwner.knowledge_set(workspace_id, set_id)
        session.add_all(model_call_lines(owner, "llm:fact_sheet", calls, model_registry()))

    async def store_extraction(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        set_id: uuid.UUID,
        extraction: Extraction,
    ) -> KnowledgeSet:
        knowledge = await self.get_set(session, set_id, for_update=True)
        self._require_draft(knowledge)
        knowledge.fact_sheet = {
            **extraction.sheet.model_dump(mode="json"),
            "generated": extraction.record(),
        }
        self.record_model_calls(session, workspace_id, set_id, extraction.calls)
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_set.fact_sheet_generated",
            target_type="knowledge_set",
            target_id=set_id,
            data={"facts": len(extraction.sheet.facts), "dropped": len(extraction.dropped)},
        )
        return knowledge

    async def update_fact_sheet(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        set_id: uuid.UUID,
        sheet: FactSheet,
    ) -> KnowledgeSet:
        knowledge = await self.get_set(session, set_id, for_update=True)
        self._require_draft(knowledge)
        generated = (knowledge.fact_sheet or {}).get("generated")
        knowledge.fact_sheet = {
            **sheet.model_dump(mode="json"),
            "generated": generated,
            "edited_by": actor.ref,
        }
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_set.fact_sheet_edited",
            target_type="knowledge_set",
            target_id=set_id,
            data={"facts": len(sheet.facts)},
        )
        return knowledge

    async def approve(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        set_id: uuid.UUID,
        *,
        now: datetime,
    ) -> KnowledgeSet:
        knowledge = await self.get_set(session, set_id, for_update=True)
        self._require_draft(knowledge)
        sheet = fact_sheet_of(knowledge)
        if not sheet.facts:
            raise invalid("fact_sheet_empty", "Generate or write the fact sheet before approving the set.")
        knowledge.status = "approved"
        knowledge.approved_by = actor.ref
        knowledge.approved_at = now
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_set.approved",
            target_type="knowledge_set",
            target_id=set_id,
            data={"facts": len(sheet.facts), "version": knowledge.version},
        )
        return knowledge

    async def revise(
        self, session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, set_id: uuid.UUID
    ) -> KnowledgeSet:
        """A new draft version with the same documents, passages and fact sheet."""
        old = await self.get_set(session, set_id)
        if old.status == "draft":
            raise conflict("knowledge_set_is_draft", "This set is still a draft; edit it directly.")
        new = KnowledgeSet(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            name=old.name,
            version=old.version + 1,
            fact_sheet=old.fact_sheet,
            embedding_model=old.embedding_model,
        )
        session.add(new)
        await session.flush()
        for document in await self.documents(session, set_id):
            copy_id = uuid.uuid4()
            session.add(
                KnowledgeDocument(
                    id=copy_id,
                    workspace_id=workspace_id,
                    knowledge_set_id=new.id,
                    filename=document.filename,
                    object_key=document.object_key,
                    sha256=document.sha256,
                    content_type=document.content_type,
                    size_bytes=document.size_bytes,
                    chunk_count=document.chunk_count,
                )
            )
            await session.flush()
            chunks = await session.scalars(
                select(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id)
            )
            session.add_all(
                KnowledgeChunk(
                    workspace_id=workspace_id,
                    knowledge_set_id=new.id,
                    document_id=copy_id,
                    ordinal=c.ordinal,
                    section=c.section,
                    content=c.content,
                    token_count=c.token_count,
                    embedding=c.embedding,
                )
                for c in chunks
            )
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "knowledge_set.revised",
            target_type="knowledge_set",
            target_id=new.id,
            data={"from": str(set_id), "version": new.version},
        )
        return new

    # --- Retrieval ---------------------------------------------------------------------------

    async def search(
        self,
        session: AsyncSession,
        set_id: uuid.UUID,
        query: str,
        *,
        limit: int = 3,
        embed_timeout: float | None = None,
    ) -> list[Passage]:
        return await hybrid_search(
            session,
            self.embedder,
            set_id,
            query,
            limit=limit,
            reranker=self._reranker,
            embed_timeout=embed_timeout,
        )

    def _search_key(self, workspace_id: uuid.UUID, set_id: uuid.UUID, query: str, limit: int) -> str:
        """Scoped to the workspace and the set; the question is hashed, never stored. The embedding
        model and reranker are part of the key, so changing either starts afresh."""
        reranker = "-"
        if self._reranker is not None:
            reranker = str(getattr(self._reranker, "cache_id", type(self._reranker).__name__))
        fingerprint = digest(self.embedder.model, reranker, str(limit), normalise_query(query))
        return f"{PREFIX}:search:{workspace_id}:{set_id}:{fingerprint}"

    async def search_cached(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        set_id: uuid.UUID,
        query: str,
        *,
        purpose: str,
        limit: int = 3,
        embed_timeout: float | None = None,
    ) -> SearchResult:
        """search(), through the shared cache, for the answers given on calls and on WhatsApp.

        Only an approved (or retired) set is cached: such a set never changes, so a cached result
        never goes stale and needs no invalidation. Draft sets, and searches that fell back because
        a stage failed, are searched every time. `workspace_id` must be the caller's own workspace
        (the call's or the job's), never a value from a request: it scopes the key.
        """
        key = self._search_key(workspace_id, set_id, query, limit)
        raw = await self._cache.get(key)
        if raw is not None:
            passages = _decode(raw)
            if passages is not None:
                self._cache.record(f"search:{purpose}:hit")
                return SearchResult(passages, cached=True)
        run = await hybrid_search_run(
            session,
            self.embedder,
            set_id,
            query,
            limit=limit,
            reranker=self._reranker,
            embed_timeout=embed_timeout,
        )
        knowledge = await session.get(KnowledgeSet, set_id)  # already loaded by the search
        if run.complete and knowledge is not None and knowledge.status != "draft":
            await self._cache.put(key, _encode(run.passages), self._cache_ttl)
            self._cache.record(f"search:{purpose}:miss")
        else:
            self._cache.record(f"search:{purpose}:skip")
        return SearchResult(run.passages, cached=False)

    async def record_query_embedding(
        self, session: AsyncSession, owner: CostOwner, set_id: uuid.UUID, query: str, *, kind: str
    ) -> None:
        """The cost of embedding a search query. Search embeds the query only when the set was
        embedded with the same model; a timed-out request is counted, as the provider may bill it."""
        knowledge = await session.get(KnowledgeSet, set_id)
        if knowledge is None or knowledge.embedding_model != self.embedder.model:
            return
        session.add(
            embedding_line(
                owner, kind, model=self.embedder.model, tokens=estimate_tokens(query), card=rate_card()
            )
        )


def fact_sheet_of(knowledge: KnowledgeSet) -> FactSheet:
    data = knowledge.fact_sheet or {}
    return FactSheet.model_validate({"facts": data.get("facts", [])})


def knowledge_pack(knowledge: KnowledgeSet, *, max_tokens: int) -> str:
    return render_pack(fact_sheet_of(knowledge), max_tokens=max_tokens)
