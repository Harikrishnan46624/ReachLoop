"""Has a person engaged with us since a moment? Used to skip a nudge or a call they no longer need."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import CallAttempt, ConversationTurn, VisitBooking


async def engaged_since(session: AsyncSession, contact_id: uuid.UUID, since: datetime) -> bool:
    """True when, after `since`, the person wrote or tapped on WhatsApp (a "call me" tap included),
    booked a visit, called us, or answered one of our calls."""
    wrote = exists().where(
        ConversationTurn.contact_id == contact_id,
        ConversationTurn.channel == "whatsapp",
        ConversationTurn.speaker == "person",
        ConversationTurn.at > since,
    )
    booked = exists().where(VisitBooking.contact_id == contact_id, VisitBooking.created_at > since)
    called_us = exists().where(
        CallAttempt.contact_id == contact_id,
        CallAttempt.direction == "inbound",
        CallAttempt.started_at > since,
    )
    answered = exists().where(
        CallAttempt.contact_id == contact_id,
        CallAttempt.answered_at > since,
        CallAttempt.system_outcome.not_in(("voicemail", "no_answer", "busy")),
    )
    return bool(await session.scalar(select(or_(wrote, booked, called_us, answered))))


async def replied_since(session: AsyncSession, contact_id: uuid.UUID, since: datetime) -> bool:
    """True when the person wrote or tapped anything on WhatsApp after `since`."""
    return bool(
        await session.scalar(
            select(
                exists().where(
                    ConversationTurn.contact_id == contact_id,
                    ConversationTurn.channel == "whatsapp",
                    ConversationTurn.speaker == "person",
                    ConversationTurn.at > since,
                )
            )
        )
    )
