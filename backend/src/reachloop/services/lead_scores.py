"""Keep each contact's lead score current, and give new hot leads to a counsellor.

rescore() reads what the family has done (domain/leads.py turns it into a score) and is called
wherever that changes: after a call is analysed or reviewed, when a visit is booked or marked, when
they write on WhatsApp and when an admission stage is recorded. It never fails the caller's work: a
scoring fault is logged and the old score stays.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import CallAttempt, Contact, ConversationTurn, Outcome, VisitBooking, VisitSlot
from reachloop.domain.leads import LeadSignals, score_lead
from reachloop.services import counsellors, growth_settings
from reachloop.services.common import SYSTEM

logger = logging.getLogger("reachloop.lead_scores")


async def signals_for(session: AsyncSession, contact: Contact, now: datetime) -> LeadSignals:
    outcome = (
        await session.execute(
            select(
                func.coalesce(Outcome.review_label, Outcome.label),
                Outcome.sub_label,
                Outcome.fields,
                Outcome.review,
            )
            .join(CallAttempt, CallAttempt.id == Outcome.call_attempt_id)
            .where(CallAttempt.contact_id == contact.id)
            .order_by(Outcome.created_at.desc())
            .limit(1)
        )
    ).first()
    label = sub_label = None
    fields: dict = {}
    if outcome is not None:
        label, sub_label, fields, review = outcome
        if review:
            sub_label = review.get("sub_label", sub_label)
            fields = review.get("fields") or fields
    visit = (
        await session.execute(
            select(VisitBooking, VisitSlot.starts_at)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(VisitBooking.contact_id == contact.id, VisitBooking.status != "cancelled")
            .order_by(VisitSlot.starts_at.desc())
            .limit(1)
        )
    ).first()
    replies = await session.scalar(
        select(func.count())
        .select_from(ConversationTurn)
        .where(
            ConversationTurn.contact_id == contact.id,
            ConversationTurn.channel == "whatsapp",
            ConversationTurn.speaker == "person",
            ConversationTurn.at > now - timedelta(days=14),
        )
    )
    booking, starts_at = visit if visit is not None else (None, None)
    return LeadSignals(
        label=label,
        sub_label=sub_label,
        fields=fields or {},
        visit_status=booking.status if booking else None,
        visit_upcoming=bool(starts_at and starts_at > now),
        visit_confirmed=bool(booking and booking.confirmed_at),
        visit_feedback=booking.feedback if booking else None,
        whatsapp_replies_14d=int(replies or 0),
        admission_stage=contact.admission_stage,
        opted_out=contact.opted_out_at is not None,
        enquiry_at=contact.enquiry_at,
    )


async def rescore(
    session: AsyncSession, workspace_id: uuid.UUID, contact_id: uuid.UUID, now: datetime
) -> None:
    try:
        async with session.begin_nested():
            contact = await session.get(Contact, contact_id, with_for_update=True)
            if contact is None:
                return
            result = score_lead(await signals_for(session, contact, now), now)
            was_hot = contact.lead_tier == "hot"
            contact.lead_score, contact.lead_tier = result.score, result.tier
            contact.lead_score_reasons, contact.lead_scored_at = result.reasons[:10], now
            if (
                result.tier == "hot"
                and not was_hot
                and contact.counsellor_id is None
                and contact.admission_stage not in ("joined", "lost")
                and (await growth_settings.load(session, workspace_id)).auto_assign_hot_leads
            ):
                chosen = await counsellors.least_busy(session)
                if chosen is not None:
                    await counsellors.assign(session, SYSTEM, workspace_id, contact, chosen)
    except Exception:  # noqa: BLE001  scoring must never undo the change that asked for it
        logger.exception("lead scoring failed for contact %s", contact_id)
