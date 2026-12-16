"""A counsellor's own WhatsApp message to a person, sent from the console.

When the assistant cannot answer (it hands off, falls back to a task, or a counsellor paused it), a
counsellor answers from the person's journey: typed text, a document from the workspace's library
(the brochure or one of its other documents), or both. It goes out like every reply: as free session
messages inside the 24-hour service window the person's last message opened, from the number they
wrote to, each at most once (a whatsapp_reply job, services/journeys.py). Outside that window
WhatsApp allows only approved templates, so the message is refused with the reason.

The message is written to the contact's timeline as the counsellor's, so the assistant's next turn
and the voice agent's next call read it. A document sent stays on record (contact_memory.
documents_sent) after the timeline has moved on, so neither sends it again unasked. Messages the
person sent before it count as answered: the assistant answers only what comes after the newest
reply from either of them (services/assistant.py).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.whatsapp import DocumentReply, SessionContent, TextReply, clip, fit
from reachloop.db.models import Contact, ConversationTurn, OptOut, Task
from reachloop.security.crypto import FieldCipher
from reachloop.services.common import Actor, audit, conflict, invalid, not_found
from reachloop.services.contact_memory import memory_row, window_open
from reachloop.services.conversations import Answer, Conversation, Talk, WhatsAppProfile

LABEL = "counsellor"
BROCHURE_KEY = "brochure"
DOCUMENT_PREFIX = "doc:"
CAPTION_MAX = 1024  # a document's caption; longer text goes as its own message first


@dataclass(frozen=True)
class CounsellorMessage:
    text: str | None
    document: str | None  # "brochure", or "doc:<name>" from the workspace's library
    client_ref: uuid.UUID  # one per message written, so a second click sends nothing more
    done_tasks: bool = False  # mark the person's open reply tasks done


def library(profile: WhatsAppProfile, institution: str) -> dict[str, tuple[str, str]]:
    """What a counsellor may send: key -> (filename, url)."""
    found: dict[str, tuple[str, str]] = {}
    if profile.brochure_url:
        found[BROCHURE_KEY] = (fit(f"{institution} brochure.pdf", 240), profile.brochure_url)
    for document in profile.documents:
        found[f"{DOCUMENT_PREFIX}{document.name}"] = (document.filename, document.url)
    return found


def message_contents(text: str | None, document: tuple[str, str] | None) -> list[SessionContent]:
    """The session messages for typed text and a document: a short text rides as the caption."""
    body = (text or "").strip()
    if document is None:
        return [TextReply(body=clip(body, 4096))] if body else []
    filename, url = document
    if body and len(body) <= CAPTION_MAX:
        return [DocumentReply(url=url, filename=filename, caption=body)]
    contents: list[SessionContent] = [TextReply(body=clip(body, 4096))] if body else []
    return [*contents, DocumentReply(url=url, filename=filename)]


async def send_counsellor_message(
    session: AsyncSession,
    *,
    cipher: FieldCipher,
    conversation: Conversation,
    actor: Actor,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    message: CounsellorMessage,
    now: datetime,
) -> dict[str, Any]:
    """Queue the message and write it to the timeline. Returns what was done, for the response."""
    contact = await session.get(Contact, contact_id, with_for_update=True)
    if contact is None:
        raise not_found("Contact")
    key = f"wa-human:{message.client_ref}"
    if await session.scalar(select(exists().where(ConversationTurn.source_ref == key))):
        return {"sent": False, "duplicate": True, "tasks_done": 0}
    if contact.invalid_reason is not None:
        raise conflict("contact_unavailable", "This number cannot receive WhatsApp messages.")
    if contact.opted_out_at is not None or await session.scalar(
        select(exists().where(OptOut.phone_hash == contact.phone_hash, OptOut.reversed_at.is_(None)))
    ):
        raise conflict("opted_out", "They asked us to stop messaging them, so nothing can be sent.")
    row = await memory_row(session, contact_id)
    if row is None or row.last_inbound_at is None or not window_open(row, now):
        raise conflict(
            "window_closed",
            "They have not written on WhatsApp in the last 24 hours. Until they write again, WhatsApp "
            "allows only approved templates: call them instead.",
        )
    talk: Talk | None = await conversation.talk_for(
        session,
        workspace_id,
        contact,
        ref=key,
        received_at=row.last_inbound_at,
        own_number=row.last_inbound_number,
        campaign_id=None,
        now=now,
        cipher=cipher,
    )
    if talk is None:
        raise conflict(
            "no_campaign", "This person is not in a campaign, so there is no number to reply from."
        )

    document = None
    if message.document is not None:
        document = library(talk.profile, talk.institution).get(message.document)
        if document is None:
            raise invalid(
                "unknown_document",
                "That document is not in your WhatsApp details. An admin can add it in Settings.",
            )
    contents = message_contents(message.text, document)
    if not contents:
        raise invalid("empty_message", "Write a message or pick a document to send.")

    await conversation.queue(session, talk, Answer(LABEL, contents, {}), key=key, speaker="counsellor")

    tasks_done = 0
    if message.done_tasks:
        done = await session.execute(
            update(Task)
            .where(
                Task.contact_id == contact_id,
                Task.kind == "reply",
                Task.status.in_(("open", "acknowledged")),
            )
            .values(status="done", completed_at=now, completed_by=actor.ref[:100])
        )
        tasks_done = done.rowcount or 0
    audit(
        session,
        workspace_id,
        actor,
        "whatsapp.counsellor_sent",
        target_type="contact",
        target_id=contact_id,
        data={
            "messages": len(contents),
            "text": bool((message.text or "").strip()),
            "document": document[0] if document else None,
            "tasks_done": tasks_done,
            "own_number": talk.own_number is not None,
        },
    )
    return {"sent": True, "duplicate": False, "messages": len(contents), "tasks_done": tasks_done}
