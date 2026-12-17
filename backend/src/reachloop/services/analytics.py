"""Campaign results: the funnel from contacts to enrolments, its cost, and the CSV export.

`stages` is the family funnel the Results tab leads with: each family counted once at its furthest
step (domain/funnel.py). The other blocks count events (calls, outcomes, bookings) for the
operational view and the data API, and stay as they were.

The figures are counted from the operational tables at request time. Phase 2 campaigns hold a
few thousand contacts, so this stays well inside a request's time budget.

After "visit booked" the funnel depends on what the institution records: attendance, and admission
stages (services/admissions.py). Each of those stages carries how complete its data is, so a cost
per enrolment built on a few marked visits is shown for what it is.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    AdmissionRecord,
    CallAttempt,
    Campaign,
    CampaignContact,
    CampaignVersion,
    Contact,
    Message,
    Outcome,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain import funnel
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.compliance.rules import IST
from reachloop.domain.experiments import MIN_REACHED, compare
from reachloop.services import growth_settings
from reachloop.services.admissions import HELD, MARK_WITHIN, STAGE_ORDER
from reachloop.services.billing import PAISA
from reachloop.services.calls import masked_from_last4
from reachloop.services.common import not_found

# Below this share of complete data, the console greys out a cost per stage.
COMPLETENESS_TRUSTED = 0.7


async def _counts(session: AsyncSession, column: Any, *where: Any) -> dict[str, int]:
    rows = await session.execute(select(column, func.count()).where(*where).group_by(column))
    return {str(key): int(count) for key, count in rows.all() if key is not None}


async def campaign_funnel(
    session: AsyncSession, campaign_id: uuid.UUID, now: datetime | None = None
) -> dict[str, Any]:
    campaign = await session.get(Campaign, campaign_id)
    if campaign is None:
        raise not_found("Campaign")
    now = now or datetime.now(UTC)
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
                VisitBooking.campaign_id == campaign_id, VisitBooking.status.in_(HELD)
            )
        )
    ).one()
    after_visit = await _after_visit(session, campaign_id, now)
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
    stages = after_visit["admissions"]
    settings = await growth_settings.load(session, campaign.workspace_id)

    def per(count: int) -> str | None:
        return str((spend / count).quantize(PAISA)) if count else None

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
        "visits": {"booked": booked, "visitors": int(visits[1]), **after_visit["visits"]},
        "admissions": stages,
        "completeness": after_visit["completeness"],
        "whatsapp": {"messages": sum(messages.values()), "by_status": messages},
        "spend_inr": {
            "calls": str(calls_inr),
            "whatsapp": str(whatsapp_inr),
            "total": str(spend),
            "per_visit_booked": per(booked),
            "per_visit_attended": per(after_visit["visits"]["attended"]),
            "per_application": per(stages["applied"]),
            "per_fee_paid": per(stages["fee_paid"]),
            "per_enrolment": per(stages["joined"]),
        },
        "stages": funnel.build(
            (await _families(session, campaign_id, now)).values(),
            spend=spend,
            attendance_trusted=_trusted(after_visit["completeness"]["attendance"]),
            admissions_trusted=_trusted(after_visit["completeness"]["admissions"]),
        ),
        "returns": {
            **funnel.returns(
                spend=spend,
                joined=stages["joined"],
                average_fee=settings.average_first_year_fee_inr,
                baseline_cost_per_admission=settings.baseline_cost_per_admission_inr,
            ),
            # Too few admission stages recorded: the families who joined are undercounted.
            "trusted": _trusted(after_visit["completeness"]["admissions"]),
        },
        "weekly": await _weekly(session, campaign_id, now),
        "savings": await _savings(session, campaign_id),
        "experiment": await _experiment(session, campaign, campaign_id),
    }


def _trusted(share: float | None) -> bool:
    """No data due yet is not a gap; a share below the line is."""
    return share is None or share >= COMPLETENESS_TRUSTED


async def _contact_ids(session: AsyncSession, query: Any) -> set[uuid.UUID]:
    return set(await session.scalars(query))


async def _families(
    session: AsyncSession, campaign_id: uuid.UUID, now: datetime
) -> dict[uuid.UUID, funnel.Family]:
    """What the campaign knows about each family on its list, by contact, for the family funnel."""
    members = (
        await session.execute(
            select(
                CampaignContact.contact_id,
                (CampaignContact.attempts > 0) | CampaignContact.first_touch_at.is_not(None),
                CampaignContact.final_outcome == "replied_on_whatsapp",
            ).where(CampaignContact.campaign_id == campaign_id)
        )
    ).all()
    in_campaign = CallAttempt.campaign_id == campaign_id
    called = await _contact_ids(session, select(CallAttempt.contact_id).where(in_campaign).distinct())
    spoke = await _contact_ids(
        session,
        select(CallAttempt.contact_id)
        .where(
            in_campaign,
            CallAttempt.answered_at.is_not(None),
            func.coalesce(CallAttempt.system_outcome, "") != "voicemail",
        )
        .distinct(),
    )
    messaged = await _contact_ids(
        session, select(Message.contact_id).where(Message.campaign_id == campaign_id).distinct()
    )
    replied = await _contact_ids(
        session,
        select(Message.contact_id)
        .where(Message.campaign_id == campaign_id, Message.status == "replied")
        .distinct(),
    )
    label = func.coalesce(Outcome.review_label, Outcome.label)
    leads = {
        contact_id: bool(hot)
        for contact_id, hot in (
            await session.execute(
                select(CallAttempt.contact_id, func.bool_or(Outcome.sub_label == "hot"))
                .join(Outcome, Outcome.call_attempt_id == CallAttempt.id)
                .where(in_campaign, label == "lead")
                .group_by(CallAttempt.contact_id)
            )
        ).all()
    }
    marking_due = now - MARK_WITHIN
    tomorrow = datetime.combine(now.astimezone(IST).date() + timedelta(days=1), time(0), IST)
    visits: dict[uuid.UUID, dict[str, bool]] = {}
    for contact_id, status, starts_at, ends_at, confirmed_at in (
        await session.execute(
            select(
                VisitBooking.contact_id,
                VisitBooking.status,
                VisitSlot.starts_at,
                VisitSlot.ends_at,
                VisitBooking.confirmed_at,
            )
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(VisitBooking.campaign_id == campaign_id, VisitBooking.status.in_(HELD))
        )
    ).all():
        v = visits.setdefault(
            contact_id, {"upcoming": False, "tomorrow": False, "no_show": False, "visited": False}
        )
        v["upcoming"] |= status == "booked" and ends_at > marking_due
        v["tomorrow"] |= (
            status == "booked"
            and confirmed_at is None
            and tomorrow <= starts_at < tomorrow + timedelta(days=1)
        )
        v["no_show"] |= status == "no_show"
        v["visited"] |= status == "attended"
    rank = case(STAGE_ORDER, value=AdmissionRecord.stage, else_=-1)
    ranks = {
        contact_id: int(r)
        for contact_id, r in (
            await session.execute(
                select(AdmissionRecord.contact_id, func.max(rank))
                .where(
                    AdmissionRecord.attributed_campaign_id == campaign_id,
                    AdmissionRecord.voided_at.is_(None),
                    AdmissionRecord.stage != "lost",
                )
                .group_by(AdmissionRecord.contact_id)
            )
        ).all()
    }
    families: dict[uuid.UUID, funnel.Family] = {}
    for contact_id, dialled_or_touched, replied_instead in members:
        visit = visits.get(contact_id)
        families[contact_id] = funnel.Family(
            worked=bool(dialled_or_touched) or contact_id in called or contact_id in messaged,
            talked=contact_id in spoke or contact_id in replied or bool(replied_instead),
            interested=contact_id in leads,
            hot=leads.get(contact_id, False),
            visit_booked=visit is not None,
            visit_upcoming=bool(visit and visit["upcoming"]),
            visit_tomorrow_unconfirmed=bool(visit and visit["tomorrow"]),
            no_show=bool(visit and visit["no_show"]),
            visited=bool(visit and visit["visited"]),
            admission_rank=ranks.get(contact_id, -1),
        )
    return families


async def funnel_group_contacts(
    session: AsyncSession, campaign_id: uuid.UUID, group: str, now: datetime
) -> set[uuid.UUID]:
    """The families in one funnel group of a campaign, for the People list."""
    if await session.get(Campaign, campaign_id) is None:
        raise not_found("Campaign")
    families = await _families(session, campaign_id, now)
    return {contact_id for contact_id, family in families.items() if funnel.in_group(family, group)}


TREND_WEEKS = 8


async def _weekly(
    session: AsyncSession, campaign_id: uuid.UUID, now: datetime, weeks: int = TREND_WEEKS
) -> list[dict[str, Any]]:
    """The campaign week by week (Monday to Sunday, IST), oldest first, ending with this week.

    Each week counts what happened in it: families talked to, visits booked, families who came,
    families who joined, and the spend.
    """
    this_week = funnel.week_start(now.astimezone(IST).date())
    first = this_week - timedelta(weeks=weeks - 1)
    since = datetime.combine(first, time(0), IST)

    def week(at: datetime) -> Any:
        return funnel.week_start(at.astimezone(IST).date())

    talked: dict[Any, set[uuid.UUID]] = {}
    for contact_id, at in (
        await session.execute(
            select(CallAttempt.contact_id, CallAttempt.answered_at).where(
                CallAttempt.campaign_id == campaign_id,
                CallAttempt.answered_at >= since,
                func.coalesce(CallAttempt.system_outcome, "") != "voicemail",
            )
        )
    ).all():
        talked.setdefault(week(at), set()).add(contact_id)
    for contact_id, at in (
        await session.execute(
            select(Message.contact_id, Message.replied_at).where(
                Message.campaign_id == campaign_id, Message.replied_at >= since
            )
        )
    ).all():
        talked.setdefault(week(at), set()).add(contact_id)

    booked: Counter[Any] = Counter(
        week(at)
        for at in await session.scalars(
            select(VisitBooking.created_at).where(
                VisitBooking.campaign_id == campaign_id,
                VisitBooking.status.in_(HELD),
                VisitBooking.created_at >= since,
            )
        )
    )
    came: dict[Any, set[uuid.UUID]] = {}
    for contact_id, at in (
        await session.execute(
            select(VisitBooking.contact_id, VisitSlot.starts_at)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(
                VisitBooking.campaign_id == campaign_id,
                VisitBooking.status == "attended",
                VisitSlot.starts_at >= since,
            )
        )
    ).all():
        came.setdefault(week(at), set()).add(contact_id)
    joined: dict[Any, set[uuid.UUID]] = {}
    for contact_id, day in (
        await session.execute(
            select(AdmissionRecord.contact_id, AdmissionRecord.occurred_on).where(
                AdmissionRecord.attributed_campaign_id == campaign_id,
                AdmissionRecord.voided_at.is_(None),
                AdmissionRecord.stage == "joined",
                AdmissionRecord.occurred_on >= first,
            )
        )
    ).all():
        joined.setdefault(funnel.week_start(day), set()).add(contact_id)

    spend: dict[Any, Decimal] = {}
    for model in (CallAttempt, Message):
        for at, cost in (
            await session.execute(
                select(model.created_at, model.cost_inr).where(
                    model.campaign_id == campaign_id, model.created_at >= since, model.cost_inr.is_not(None)
                )
            )
        ).all():
            spend[week(at)] = spend.get(week(at), Decimal(0)) + Decimal(cost)

    rows = []
    for i in range(weeks):
        start = first + timedelta(weeks=i)
        cost = spend.get(start, Decimal(0)).quantize(PAISA)
        n_booked = booked.get(start, 0)
        rows.append(
            {
                "week_start": start.isoformat(),
                "talked": len(talked.get(start, ())),
                "visits_booked": n_booked,
                "visited": len(came.get(start, ())),
                "joined": len(joined.get(start, ())),
                "spend_inr": str(cost),
                "per_visit_booked_inr": str((cost / n_booked).quantize(PAISA)) if n_booked else None,
            }
        )
    return rows


async def _after_visit(session: AsyncSession, campaign_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """Attendance and admission stages for a campaign, and how complete each is."""
    held = (
        await session.execute(
            select(
                func.count().filter(VisitBooking.status == "attended"),
                func.count().filter(VisitBooking.status == "no_show"),
                func.count().filter(VisitBooking.confirmed_at.is_not(None)),
                func.count().filter(VisitSlot.ends_at < now - MARK_WITHIN),
                func.count().filter(
                    VisitSlot.ends_at < now - MARK_WITHIN, VisitBooking.status.in_(("attended", "no_show"))
                ),
            )
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(VisitBooking.campaign_id == campaign_id, VisitBooking.status.in_(HELD))
        )
    ).one()
    attended, no_show, confirmed, due, marked = (int(v) for v in held)
    rank = case(STAGE_ORDER, value=AdmissionRecord.stage, else_=-1)
    reached = (
        select(AdmissionRecord.contact_id, func.max(rank).label("rank"))
        .where(
            AdmissionRecord.attributed_campaign_id == campaign_id,
            AdmissionRecord.voided_at.is_(None),
            AdmissionRecord.stage != "lost",
        )
        .group_by(AdmissionRecord.contact_id)
        .subquery()
    )
    ranks = list(await session.scalars(select(reached.c.rank)))
    lost = await _counts(
        session,
        AdmissionRecord.lost_reason,
        AdmissionRecord.attributed_campaign_id == campaign_id,
        AdmissionRecord.voided_at.is_(None),
        AdmissionRecord.stage == "lost",
    )
    attended_contacts = (
        select(VisitBooking.contact_id)
        .where(VisitBooking.campaign_id == campaign_id, VisitBooking.status == "attended")
        .distinct()
        .subquery()
    )
    attended_total = int(await session.scalar(select(func.count()).select_from(attended_contacts)) or 0)
    with_record = int(
        await session.scalar(
            select(func.count(func.distinct(AdmissionRecord.contact_id))).where(
                AdmissionRecord.contact_id.in_(select(attended_contacts.c.contact_id)),
                AdmissionRecord.voided_at.is_(None),
            )
        )
        or 0
    )
    return {
        "visits": {
            "attended": attended,
            "no_show": no_show,
            "confirmed": confirmed,
            "unmarked": due - marked,
        },
        "admissions": {
            "applied": sum(1 for r in ranks if r >= STAGE_ORDER["applied"]),
            "fee_paid": sum(1 for r in ranks if r >= STAGE_ORDER["fee_paid"]),
            "joined": sum(1 for r in ranks if r >= STAGE_ORDER["joined"]),
            "lost": sum(lost.values()),
            "lost_by_reason": lost,
        },
        "completeness": {
            # Share of visits whose time is more than a day past that have been marked.
            "attendance": round(marked / due, 3) if due else None,
            # Share of families who came to a visit with any admission stage recorded.
            "admissions": round(with_record / attended_total, 3) if attended_total else None,
            "trusted_from": COMPLETENESS_TRUSTED,
        },
    }


async def _savings(session: AsyncSession, campaign_id: uuid.UUID) -> dict[str, Any]:
    """What the cost-saving rules did in this campaign."""
    closed = await _counts(
        session,
        CampaignContact.final_outcome,
        CampaignContact.campaign_id == campaign_id,
        CampaignContact.final_outcome.in_(
            ("replied_on_whatsapp", "invalid_number", "blocked_never_answers", "whatsapp_first_touch")
        ),
    )
    first_touches = await session.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.campaign_id == campaign_id,
            Message.idempotency_key.like("whatsapp:playbook:first_touch:%"),
        )
    )
    voicemail = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(CallAttempt.duration_seconds), 0)).where(
                CallAttempt.campaign_id == campaign_id,
                CallAttempt.system_outcome == "voicemail",
                CallAttempt.answered_at.is_not(None),
            )
        )
    ).one()
    return {
        "first_touch_messages": int(first_touches or 0),
        "replied_on_whatsapp_no_call": closed.get("replied_on_whatsapp", 0),
        "whatsapp_only_no_call": closed.get("whatsapp_first_touch", 0),
        "dead_numbers_stopped": closed.get("invalid_number", 0),
        "never_answering_stopped": closed.get("blocked_never_answers", 0),
        "voicemail_calls_not_charged": int(voicemail[0]),
        "voicemail_minutes_not_charged": round(int(voicemail[1]) / 60, 1),
    }


async def _experiment(
    session: AsyncSession, campaign: Campaign, campaign_id: uuid.UUID
) -> dict[str, Any] | None:
    """Each A/B variant's reach and booking rate, and whether the leader's lead is likely real."""
    spec = await _published_spec(session, campaign)
    if spec is None or spec.experiment is None:
        return None
    reached_q = (
        select(CampaignContact.variant, func.count(func.distinct(CallAttempt.contact_id)))
        .join(
            CallAttempt,
            (CallAttempt.contact_id == CampaignContact.contact_id) & (CallAttempt.campaign_id == campaign_id),
        )
        .where(CampaignContact.campaign_id == campaign_id, CallAttempt.answered_at.is_not(None))
        .group_by(CampaignContact.variant)
    )
    reached = {k: int(n) for k, n in (await session.execute(reached_q)).all()}
    booked_q = (
        select(CampaignContact.variant, func.count(func.distinct(VisitBooking.contact_id)))
        .join(
            VisitBooking,
            (VisitBooking.contact_id == CampaignContact.contact_id)
            & (VisitBooking.campaign_id == campaign_id),
        )
        .where(CampaignContact.campaign_id == campaign_id, VisitBooking.status.in_(HELD))
        .group_by(CampaignContact.variant)
    )
    booked = {k: int(n) for k, n in (await session.execute(booked_q)).all()}
    assigned = await _counts(session, CampaignContact.variant, CampaignContact.campaign_id == campaign_id)
    variants = []
    for variant in spec.experiment.variants:
        n, b = reached.get(variant.key, 0), booked.get(variant.key, 0)
        variants.append(
            {
                "key": variant.key,
                "label": variant.label,
                "contacts": assigned.get(variant.key, 0),
                "reached": n,
                "visits_booked": b,
                "booking_rate": round(b / n, 3) if n else None,
            }
        )
    result = compare({v["key"]: (v["visits_booked"], v["reached"]) for v in variants})
    return {
        "name": spec.experiment.name,
        "variants": variants,
        "leader": result.leader,
        "p_value": result.p_value,
        "significant": result.significant,
        "enough_data": result.enough_data,
        "min_reached_per_variant": MIN_REACHED,
    }


async def _published_spec(session: AsyncSession, campaign: Campaign) -> CampaignSpec | None:
    if campaign.current_version is None:
        return None
    version = await session.scalar(
        select(CampaignVersion).where(
            CampaignVersion.campaign_id == campaign.id, CampaignVersion.version == campaign.current_version
        )
    )
    return CampaignSpec.model_validate(version.spec) if version is not None else None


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
    "visit_status",
    "admission_stage",
    "admission_stage_on",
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
    # The family's first held visit in this campaign, and what became of it.
    visit = (
        select(
            VisitBooking.contact_id,
            VisitSlot.starts_at,
            VisitBooking.status,
            func.row_number()
            .over(partition_by=VisitBooking.contact_id, order_by=VisitSlot.starts_at)
            .label("n"),
        )
        .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
        .where(VisitBooking.campaign_id == campaign_id, VisitBooking.status.in_(HELD))
        .subquery()
    )
    rows = (
        await session.execute(
            select(
                CampaignContact,
                Contact,
                latest.c.label,
                latest.c.summary,
                visit.c.starts_at,
                visit.c.status,
            )
            .join(Contact, Contact.id == CampaignContact.contact_id)
            .outerjoin(latest, (latest.c.contact_id == Contact.id) & (latest.c.n == 1))
            .outerjoin(visit, (visit.c.contact_id == Contact.id) & (visit.c.n == 1))
            .where(CampaignContact.campaign_id == campaign_id)
            .order_by(Contact.name.nulls_last())
        )
    ).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(EXPORT_COLUMNS)
    for link, contact, label, summary, visit_at, visit_status in rows:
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
                visit_status or "",
                contact.admission_stage or "",
                contact.admission_stage_on.isoformat() if contact.admission_stage_on else "",
            ]
        )
    return out.getvalue(), len(rows)


def _cell(value: str) -> str:
    """Neutralise text a spreadsheet would run as a formula."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value
