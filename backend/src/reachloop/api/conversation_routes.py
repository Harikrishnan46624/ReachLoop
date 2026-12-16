"""v1 routes for a contact's conversation: the timeline across WhatsApp and calls, the assistant's
notes, pausing the assistant so a counsellor can take over, and a counsellor's own WhatsApp message."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.api.deps import READ_TRANSCRIPTS, WORK_TASKS, RequestContext, require
from reachloop.db.models import Contact, ContactMemory, Message
from reachloop.domain.memory import Memory, TimelineEntry
from reachloop.services.common import audit, not_found
from reachloop.services.contact_memory import (
    documents_sent,
    memory_row,
    read_memory,
    timeline,
    window_open,
)
from reachloop.services.contact_views import message_statuses, parse_uuid
from reachloop.services.conversations import Conversation
from reachloop.services.counsellor_messages import CounsellorMessage, send_counsellor_message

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
    # What the entry records: the call it summarises, or the outbound message and its delivery.
    call_attempt_id: UUID | None = None
    message_id: UUID | None = None
    message_status: str | None = None


def _turn_out(entry: TimelineEntry, statuses: dict[UUID, str], sent_by_hand: dict[str, UUID]) -> TurnOut:
    prefix, _, rest = entry.ref.partition(":")
    ref = parse_uuid(rest)
    call_id = ref if prefix == "call" else None
    message_id = ref if prefix == "wa-out" else sent_by_hand.get(entry.ref)
    return TurnOut(
        at=entry.at,
        channel=entry.channel,
        speaker=entry.speaker,
        kind=entry.kind,
        text=entry.text,
        call_attempt_id=call_id,
        message_id=message_id,
        message_status=statuses.get(message_id) if message_id else None,
    )


class SentDocumentOut(BaseModel):
    at: datetime
    name: str
    by: Literal["assistant", "counsellor"]


class ConversationOut(BaseModel):
    contact_id: UUID
    assistant_paused: bool
    assistant_paused_at: datetime | None
    assistant_paused_by: str | None
    whatsapp_window_open: bool
    last_inbound_at: datetime | None
    memory: Memory
    memory_version: int
    # Documents sent on WhatsApp, oldest first: on record for the assistant and the voice agent.
    documents_sent: list[SentDocumentOut]
    turns: list[TurnOut]


class AssistantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool


class CounsellorMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = Field(None, max_length=4096)
    # "brochure", or "doc:<name>" for a document in the workspace's WhatsApp details.
    document: str | None = Field(None, min_length=1, max_length=70)
    # A new id for each message written: sending the same one twice sends it once.
    client_ref: UUID
    # Mark the person's open reply tasks done, since this answers them.
    done_tasks: bool = False

    @model_validator(mode="after")
    def _something(self) -> CounsellorMessageIn:
        if not (self.text or "").strip() and self.document is None:
            raise ValueError("write a message or pick a document")
        return self


async def _sent_by_hand(session: AsyncSession, entries: list[TimelineEntry]) -> dict[str, UUID]:
    """A counsellor's message, by its timeline ref: the last message it went out as, for its ticks."""
    refs = [e.ref for e in entries if e.ref.startswith("wa-human:")]
    if not refs:
        return {}
    keys = [f"{ref}:{i}" for ref in refs for i in range(2)]  # text, then a document
    rows = await session.execute(
        select(Message.idempotency_key, Message.id).where(Message.idempotency_key.in_(keys))
    )
    found: dict[str, UUID] = {}
    for key, message_id in sorted(rows.all()):
        found[key.rpartition(":")[0]] = message_id
    return found


async def _conversation(ctx: RequestContext, contact_id: UUID, limit: int) -> ConversationOut:
    async with ctx.session() as session:
        if await session.get(Contact, contact_id) is None:
            raise not_found("Contact")
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        row = await memory_row(session, contact_id)
        entries = await timeline(session, cipher, contact_id, limit=limit)
        by_hand = await _sent_by_hand(session, entries)
        sent = [parse_uuid(e.ref.partition(":")[2]) for e in entries if e.ref.startswith("wa-out:")]
        statuses = await message_statuses(
            session, [m for m in sent if m is not None] + list(by_hand.values())
        )
        documents = await documents_sent(session, cipher, contact_id)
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
        documents_sent=[SentDocumentOut(at=d.at, name=d.name, by=d.by) for d in documents],
        turns=[_turn_out(e, statuses, by_hand) for e in entries],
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


@router.post(
    "/contacts/{contact_id}/whatsapp",
    response_model=ConversationOut,
    tags=["conversations"],
    summary="Send the person a WhatsApp message as a counsellor: text, a document, or both",
    description=(
        "Only inside the 24-hour window their last message opened (409 window_closed otherwise), from "
        "the number they wrote to. The message joins their timeline as the counsellor's, so the "
        "assistant and the voice agent know about it; a document sent stays on record. Sending the "
        "same client_ref again sends nothing more."
    ),
)
async def send_whatsapp(contact_id: UUID, body: CounsellorMessageIn, ctx: Worker) -> ConversationOut:
    async with ctx.session() as session:
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        await send_counsellor_message(
            session,
            cipher=cipher,
            conversation=Conversation(flows=ctx.container.settings.whatsapp_flows),
            actor=ctx.actor,
            workspace_id=ctx.workspace_id,
            contact_id=contact_id,
            message=CounsellorMessage(
                text=body.text,
                document=body.document,
                client_ref=body.client_ref,
                done_tasks=body.done_tasks,
            ),
            now=ctx.now(),
        )
    return await _conversation(ctx, contact_id, 100)
