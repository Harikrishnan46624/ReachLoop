"""Campaign results: the funnel from contacts to booked visits, its cost, and the CSV export.

The figures are counted from the operational tables at request time. Phase 2 campaigns hold a
few thousand contacts, so this stays well inside a request's time budget.
"""

from __future__ import annotations

import csv
import io
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    CallAttempt,
    Campaign,
    CampaignContact,
    Contact,
    Message,
    Outcome,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.compliance.rules import IST
from reachloop.services.billing import PAISA
from reachloop.services.calls import masked_from_last4
from reachloop.services.common import not_found


async def _counts(session: AsyncSession, column: Any, *where: Any) -> dict[str, int]:
    rows = await session.execute(select(column, func.count()).where(*where).group_by(column))
    return {str(key): int(count) for key, count in rows.all() if key is not None}


async def campaign_funnel(session: AsyncSession, campaign_id: uuid.UUID) -> dict[str, Any]:
    if await session.get(Campaign, campaign_id) is None:
        raise not_found("Campaign")
    contacts = await _counts(session, CampaignContact.status, CampaignContact.campaign_id == campaign_id)
    outcomes = await _counts(session, CallAttempt.system_outcome, CallAttempt.campaign_id == campaign_id)
    attempts = sum(outcomes.values())
    reached = await session.scalar(
        select(func.count(func.distinct(CallAttempt.contact_id))).where(
            CallAttempt.campaign_id == campaign_id, CallAttempt.answered_at.is_not(None)
        )
    )
    labels = await _counts(
        session,
        func.coalesce(Outcome.review_label, Outcome.label),
        CallAttempt.campaign_id == campaign_id,
        Outcome.call_attempt_id == CallAttempt.id,
    )
    visits = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(VisitBooking.visitors), 0)).where(
                VisitBooking.campaign_id == campaign_id, VisitBooking.status == "booked"
            )
        )
    ).one()
    messages = await _counts(session, Message.status, Message.campaign_id == campaign_id)
    call_spend = await session.scalar(
        select(func.coalesce(func.sum(CallAttempt.cost_inr), 0)).where(CallAttempt.campaign_id == campaign_id)
    )
    message_spend = await session.scalar(
        select(func.coalesce(func.sum(Message.cost_inr), 0)).where(Message.campaign_id == campaign_id)
    )
    connected_seconds = await session.scalar(
        select(func.coalesce(func.sum(CallAttempt.duration_seconds), 0)).where(
            CallAttempt.campaign_id == campaign_id
        )
    )
    calls_inr = Decimal(call_spend or 0).quantize(PAISA)
    whatsapp_inr = Decimal(message_spend or 0).quantize(PAISA)
    spend = calls_inr + whatsapp_inr
    booked = int(visits[0])
    total_contacts = sum(contacts.values())
    return {
        "campaign_id": str(campaign_id),
        "contacts": {"total": total_contacts, **contacts},
        "calls": {
            "attempts": attempts,
            "contacts_reached": int(reached or 0),
            "reach_rate": round(int(reached or 0) / total_contacts, 3) if total_contacts else None,
            "connected_minutes": round(int(connected_seconds or 0) / 60, 1),
            "system_outcomes": outcomes,
        },
        "outcomes": labels,
        "visits": {"booked": booked, "visitors": int(visits[1])},
        "whatsapp": {"messages": sum(messages.values()), "by_status": messages},
        "spend_inr": {
            "calls": str(calls_inr),
            "whatsapp": str(whatsapp_inr),
            "total": str(spend),
            "per_visit_booked": str((spend / booked).quantize(PAISA)) if booked else None,
        },
    }


EXPORT_COLUMNS = (
    "contact_name",
    "phone",
    "status",
    "attempts",
    "last_attempt_at",
    "final_outcome",
    "latest_outcome",
    "latest_summary",
    "visit_at",
)


async def export_csv(session: AsyncSession, campaign_id: uuid.UUID) -> tuple[str, int]:
    """One row per contact in the campaign. Numbers are masked; the summary is the analyser's."""
    if await session.get(Campaign, campaign_id) is None:
        raise not_found("Campaign")
    latest = (
        select(
            CallAttempt.contact_id,
            func.coalesce(Outcome.review_label, Outcome.label).label("label"),
            Outcome.summary,
            func.row_number()
            .over(partition_by=CallAttempt.contact_id, order_by=Outcome.created_at.desc())
            .label("n"),
        )
        .join(Outcome, Outcome.call_attempt_id == CallAttempt.id)
        .where(CallAttempt.campaign_id == campaign_id)
        .subquery()
    )
    visit = (
        select(VisitBooking.contact_id, func.min(VisitSlot.starts_at).label("starts_at"))
        .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
        .where(VisitBooking.campaign_id == campaign_id, VisitBooking.status == "booked")
        .group_by(VisitBooking.contact_id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(CampaignContact, Contact, latest.c.label, latest.c.summary, visit.c.starts_at)
            .join(Contact, Contact.id == CampaignContact.contact_id)
            .outerjoin(latest, (latest.c.contact_id == Contact.id) & (latest.c.n == 1))
            .outerjoin(visit, visit.c.contact_id == Contact.id)
            .where(CampaignContact.campaign_id == campaign_id)
            .order_by(Contact.name.nulls_last())
        )
    ).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(EXPORT_COLUMNS)
    for link, contact, label, summary, visit_at in rows:
        writer.writerow(
            [
                _cell(contact.name or ""),
                masked_from_last4(contact.phone_last4),
                link.status,
                link.attempts,
                link.last_attempt_at.astimezone(IST).isoformat() if link.last_attempt_at else "",
                link.final_outcome or "",
                label or "",
                _cell(summary or ""),
                visit_at.astimezone(IST).isoformat() if visit_at else "",
            ]
        )
    return out.getvalue(), len(rows)


def _cell(value: str) -> str:
    """Neutralise text a spreadsheet would run as a formula."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value
