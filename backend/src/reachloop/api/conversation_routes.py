"""v1 routes for a contact's conversation: the timeline across WhatsApp and calls, the assistant's
notes, and pausing the assistant so a counsellor can take over."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.dialects.postgresql import insert

from reachloop.api.deps import READ_TRANSCRIPTS, WORK_TASKS, RequestContext, require
from reachloop.db.models import Contact, ContactMemory
from reachloop.domain.memory import Memory
from reachloop.services.common import audit, not_found
from reachloop.services.contact_memory import memory_row, read_memory, timeline, window_open

router = APIRouter(prefix="/v1")

# The timeline holds what people wrote and said, so it is read like a transcript, and audited.
Reader = Annotated[RequestContext, Depends(require(*READ_TRANSCRIPTS))]
Worker = Annotated[RequestContext, Depends(require(*WORK_TASKS))]


class TurnOut(BaseModel):
    at: datetime
    channel: Literal["whatsapp", "call"]
    speaker: Literal["person", "assistant", "agent", "counsellor", "system"]
    kind: str
    text: str


class ConversationOut(BaseModel):
    contact_id: UUID
    assistant_paused: bool
    assistant_paused_at: datetime | None
    assistant_paused_by: str | None
    whatsapp_window_open: bool
    last_inbound_at: datetime | None
    memory: Memory
    memory_version: int
    turns: list[TurnOut]


class AssistantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool


async def _conversation(ctx: RequestContext, contact_id: UUID, limit: int) -> ConversationOut:
    async with ctx.session() as session:
        if await session.get(Contact, contact_id) is None:
            raise not_found("Contact")
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        row = await memory_row(session, contact_id)
        entries = await timeline(session, cipher, contact_id, limit=limit)
        audit(
            session,
            ctx.workspace_id,
            ctx.actor,
            "conversation.read",
            target_type="contact",
            target_id=contact_id,
            data={"turns": len(entries)},
        )
    return ConversationOut(
        contact_id=contact_id,
        assistant_paused=row is not None and row.assistant_paused_at is not None,
        assistant_paused_at=row.assistant_paused_at if row else None,
        assistant_paused_by=row.assistant_paused_by if row else None,
        whatsapp_window_open=window_open(row, ctx.now()),
        last_inbound_at=row.last_inbound_at if row else None,
        memory=read_memory(row, cipher),
        memory_version=row.version if row else 0,
        turns=[
            TurnOut(at=e.at, channel=e.channel, speaker=e.speaker, kind=e.kind, text=e.text) for e in entries
        ],
    )


@router.get(
    "/contacts/{contact_id}/conversation",
    response_model=ConversationOut,
    tags=["conversations"],
    summary="The contact's WhatsApp messages and calls, oldest first, with the assistant's notes; audited",
)
async def get_conversation(
    contact_id: UUID, ctx: Reader, limit: Annotated[int, Query(ge=1, le=200)] = 100
) -> ConversationOut:
    return await _conversation(ctx, contact_id, limit)


@router.put(
    "/contacts/{contact_id}/assistant",
    response_model=ConversationOut,
    tags=["conversations"],
    summary="Pause the WhatsApp assistant for this contact (a counsellor takes over), or resume it",
)
async def set_assistant(contact_id: UUID, body: AssistantIn, ctx: Worker) -> ConversationOut:
    now = ctx.now()
    async with ctx.session() as session:
        if await session.get(Contact, contact_id) is None:
            raise not_found("Contact")
        await session.execute(
            insert(ContactMemory)
            .values(workspace_id=ctx.workspace_id, contact_id=contact_id)
            .on_conflict_do_nothing(index_elements=["workspace_id", "contact_id"])
        )
        row = await memory_row(session, contact_id, lock=True)
        assert row is not None
        was_paused = row.assistant_paused_at is not None
        if body.paused and not was_paused:
            row.assistant_paused_at, row.assistant_paused_by = now, ctx.actor.ref[:100]
        elif not body.paused and was_paused:
            row.assistant_paused_at, row.assistant_paused_by = None, None
        if body.paused != was_paused:
            audit(
                session,
                ctx.workspace_id,
                ctx.actor,
                "assistant.paused" if body.paused else "assistant.resumed",
                target_type="contact",
                target_id=contact_id,
            )
    return await _conversation(ctx, contact_id, 100)
