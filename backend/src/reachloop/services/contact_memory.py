"""Reading and writing a contact's memory: the timeline, the assistant's notes, what is on record.

Every channel writes to the same timeline, inside the transaction of the work it records:

- the inbox, for each message a person sends (services/inbound.py);
- the rule-based conversation and the assistant, for each reply they queue (services/conversations.py,
  services/assistant.py);
- the journey worker, for each template it sends and each call it analyses (services/journeys.py).

The WhatsApp assistant reads it all back for every turn; the voice agent's call context ends with
call_memory_text(). Text is encrypted with the workspace's key, so a database reader sees no messages.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.whatsapp import (
    ButtonsReply,
    DocumentReply,
    FlowReply,
    LinkReply,
    ListReply,
    PlaceReply,
    SessionContent,
    TextReply,
)
from reachloop.db.models import (
    CampaignContact,
    ContactMemory,
    ConversationTurn,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.memory import (
    Channel,
    Memory,
    OnRecord,
    SentDocument,
    Speaker,
    TimelineEntry,
    call_memory,
)
from reachloop.security.crypto import FieldCipher

logger = logging.getLogger("reachloop.memory")

SERVICE_WINDOW = timedelta(hours=24)
TIMELINE_LIMIT = 40  # entries read back for one turn; older ones live on in the notes
CALL_TIMELINE_CHARS = 2500  # what a call's context gets of the timeline
DOCUMENTS_ON_RECORD = 10  # the most recent documents sent, named on record
_DOCUMENT_LINE = re.compile(r"^\[document: (?P<name>[^\]]{1,240})\]", re.MULTILINE)


def _turn_context(source_ref: str) -> str:
    return f"turn:{source_ref}"


def _memory_context(contact_id: uuid.UUID) -> str:
    return f"memory:{contact_id}"


async def record_turn(
    session: AsyncSession,
    cipher: FieldCipher,
    *,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    campaign_id: uuid.UUID | None,
    channel: Channel,
    speaker: Speaker,
    kind: str,
    text: str,
    at: datetime,
    source_ref: str,
) -> None:
    """Add one entry to the timeline. A second entry with the same source_ref changes nothing."""
    text = text.strip()
    if not text:
        return
    ref = source_ref[:200]
    await session.execute(
        insert(ConversationTurn)
        .values(
            workspace_id=workspace_id,
            contact_id=contact_id,
            campaign_id=campaign_id,
            channel=channel,
            speaker=speaker,
            kind=kind[:20],
            content_ciphertext=cipher.encrypt_text(text[:4000], _turn_context(ref)),
            at=at,
            source_ref=ref,
        )
        .on_conflict_do_nothing(index_elements=["workspace_id", "source_ref"])
    )


async def timeline(
    session: AsyncSession, cipher: FieldCipher, contact_id: uuid.UUID, *, limit: int = TIMELINE_LIMIT
) -> list[TimelineEntry]:
    """The contact's most recent entries, oldest first."""
    rows = (
        await session.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.contact_id == contact_id)
            .order_by(ConversationTurn.at.desc(), ConversationTurn.created_at.desc())
            .limit(limit)
        )
    ).all()
    entries = []
    for row in reversed(rows):
        try:
            text = cipher.decrypt_text(row.content_ciphertext, _turn_context(row.source_ref))
        except Exception:  # noqa: BLE001  one unreadable entry must not hide the rest
            logger.warning("timeline entry %s could not be decrypted; skipped", row.id)
            continue
        entries.append(
            TimelineEntry(
                at=row.at,
                channel=row.channel,  # type: ignore[arg-type]
                speaker=row.speaker,  # type: ignore[arg-type]
                kind=row.kind,
                text=text,
                ref=row.source_ref,
            )
        )
    return entries


# --- The notes and the conversation's state --------------------------------------------------


async def memory_row(
    session: AsyncSession, contact_id: uuid.UUID, *, lock: bool = False
) -> ContactMemory | None:
    query = select(ContactMemory).where(ContactMemory.contact_id == contact_id)
    return await session.scalar(query.with_for_update() if lock else query)


def read_memory(row: ContactMemory | None, cipher: FieldCipher) -> Memory:
    if row is None or row.memory_ciphertext is None:
        return Memory()
    try:
        data = json.loads(cipher.decrypt_text(row.memory_ciphertext, _memory_context(row.contact_id)))
        return Memory.model_validate(data)
    except ValueError, ValidationError:
        logger.warning("memory of contact %s does not validate; starting from empty notes", row.contact_id)
        return Memory()


async def note_inbound(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    at: datetime,
    own_number: str | None,
) -> ContactMemory:
    """A message from the person: their service window opens, from the number they wrote to."""
    await session.execute(
        insert(ContactMemory)
        .values(workspace_id=workspace_id, contact_id=contact_id)
        .on_conflict_do_nothing(index_elements=["workspace_id", "contact_id"])
    )
    row = await memory_row(session, contact_id, lock=True)
    assert row is not None
    if row.last_inbound_at is None or at >= row.last_inbound_at:
        row.last_inbound_at = at
        row.last_inbound_number = own_number
    return row


class MemoryConflict(Exception):
    """Another turn saved the notes first; run again with the newer notes."""


async def save_memory(
    session: AsyncSession,
    cipher: FieldCipher,
    *,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    memory: Memory,
    read_version: int,
    model: str | None,
    prompt_ref: str,
) -> int:
    """Store the notes if nobody changed them since `read_version`; return the new version."""
    blob = cipher.encrypt_text(
        json.dumps(memory.scrubbed().model_dump(mode="json"), ensure_ascii=False), _memory_context(contact_id)
    )
    await session.execute(
        insert(ContactMemory)
        .values(workspace_id=workspace_id, contact_id=contact_id)
        .on_conflict_do_nothing(index_elements=["workspace_id", "contact_id"])
    )
    saved = await session.execute(
        update(ContactMemory)
        .where(ContactMemory.contact_id == contact_id, ContactMemory.version == read_version)
        .values(
            memory_ciphertext=blob,
            version=read_version + 1,
            model=(model or "")[:100] or None,
            prompt_version=prompt_ref[:40],
        )
    )
    if saved.rowcount != 1:
        raise MemoryConflict(str(contact_id))
    return read_version + 1


async def documents_sent(
    session: AsyncSession, cipher: FieldCipher, contact_id: uuid.UUID, *, limit: int = DOCUMENTS_ON_RECORD
) -> tuple[SentDocument, ...]:
    """The documents most recently sent to the person on WhatsApp, oldest first: brochures the
    assistant sent and anything a counsellor sent from the console."""
    rows = (
        await session.scalars(
            select(ConversationTurn)
            .where(
                ConversationTurn.contact_id == contact_id,
                ConversationTurn.channel == "whatsapp",
                ConversationTurn.speaker.in_(("assistant", "counsellor")),
                ConversationTurn.kind == "document",
            )
            .order_by(ConversationTurn.at.desc())
            .limit(limit)
        )
    ).all()
    found: list[SentDocument] = []
    for row in reversed(rows):
        try:
            text = cipher.decrypt_text(row.content_ciphertext, _turn_context(row.source_ref))
        except Exception:  # noqa: BLE001  one unreadable entry must not hide the rest
            logger.warning("timeline entry %s could not be decrypted; skipped", row.id)
            continue
        by = "counsellor" if row.speaker == "counsellor" else "assistant"
        found += [
            SentDocument(at=row.at, name=m["name"].strip(), by=by) for m in _DOCUMENT_LINE.finditer(text)
        ]
    return tuple(found[-limit:])


async def on_record(
    session: AsyncSession,
    contact_id: uuid.UUID,
    campaign_id: uuid.UUID | None,
    row: ContactMemory | None,
    now: datetime,
    cipher: FieldCipher | None = None,
) -> OnRecord:
    """What the database says about the person. With `cipher`, also the documents they were sent."""
    visit = (
        await session.execute(
            select(VisitBooking.visitors, VisitSlot.starts_at)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(
                VisitBooking.contact_id == contact_id,
                VisitBooking.status == "booked",
                VisitSlot.starts_at > now,
            )
            .order_by(VisitSlot.starts_at)
            .limit(1)
        )
    ).first()
    link = None
    if campaign_id is not None:
        link = await session.scalar(
            select(CampaignContact).where(
                CampaignContact.contact_id == contact_id, CampaignContact.campaign_id == campaign_id
            )
        )
    call_at = None
    if (
        link is not None
        and link.status == "pending"
        and link.callback_at is not None
        and link.callback_at > now
    ):
        call_at = link.callback_at
    return OnRecord(
        visit_at=visit[1] if visit else None,
        visitors=visit[0] if visit else None,
        call_at=call_at,
        calls_stopped=link is not None and link.status in ("stopped",),
        whatsapp_window_open=window_open(row, now),
        documents_sent=await documents_sent(session, cipher, contact_id) if cipher is not None else (),
    )


def window_open(row: ContactMemory | None, now: datetime) -> bool:
    return row is not None and row.last_inbound_at is not None and now < row.last_inbound_at + SERVICE_WINDOW


async def call_memory_text(
    session: AsyncSession,
    cipher: FieldCipher,
    contact_id: uuid.UUID,
    campaign_id: uuid.UUID | None,
    *,
    now: datetime,
) -> str:
    """What a call's context ends with: the notes, the facts on record and the recent timeline.
    Empty for a person we have never talked to."""
    row = await memory_row(session, contact_id)
    entries = await timeline(session, cipher, contact_id, limit=20)
    record = await on_record(session, contact_id, campaign_id, row, now, cipher)
    return call_memory(read_memory(row, cipher), entries, record, max_chars=CALL_TIMELINE_CHARS)


# --- Messages as timeline text ---------------------------------------------------------------


def content_text(content: SessionContent) -> str:
    """A session reply as one line of the timeline: what the person saw."""
    match content:
        case TextReply():
            return content.body
        case ButtonsReply():
            return f"{content.body} [buttons: {', '.join(b.title for b in content.buttons)}]"
        case ListReply():
            return f"{content.body} [list: {', '.join(r.title for r in content.rows)}]"
        case LinkReply():
            return f"{content.body} [link: {content.url}]"
        case PlaceReply():
            return f"[map pin: {content.name or ''} {content.address or ''}]".replace("  ", " ")
        case DocumentReply():
            return f"[document: {content.filename}] {content.caption or ''}".strip()
        case FlowReply():
            return f"{content.body} [form: {content.button}]"
    return f"[{content.type}]"


def contents_text(contents: list[SessionContent]) -> str:
    return "\n".join(content_text(c) for c in contents)


def contents_kind(contents: list[SessionContent]) -> str:
    """The timeline kind of a reply: "document" when it carries one, so it stays on record."""
    return "document" if any(isinstance(c, DocumentReply) for c in contents) else "reply"
