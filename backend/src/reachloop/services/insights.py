"""Workspace reports for the Insights page: what the service saved, why families say no, when
people pick up, and how each counsellor's families are doing.

Every report covers the last `days` days and is counted at request time from the operational
tables, under the workspace's row-level security. The time saved is an estimate from the
workspace's own assumptions (services/growth_settings.py), and the report says so.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    AdmissionRecord,
    CallAttempt,
    Contact,
    ConversationTurn,
    Counsellor,
    Message,
    Outcome,
    Task,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.insights import LABELS, categorise, clean_competitor
from reachloop.services import growth_settings
from reachloop.services.billing import PAISA
from reachloop.services.call_times import COUNTED, MIN_DIALS, PICKED_UP, band_stats
from reachloop.services.counsellors import OPEN_TASK

MAX_DAYS = 365
UNANSWERED = ("no_answer", "busy", "voicemail")
TOP_COMPETITORS = 10
SAMPLES_PER_REASON = 3


def _money(value: Decimal | int | float | None) -> str:
    return str(Decimal(value or 0).quantize(PAISA))


async def value_report(
    session: AsyncSession, workspace_id: uuid.UUID, now: datetime, days: int
) -> dict[str, Any]:
    """Counsellor time the calls and chats replaced, what the service cost, and cost per admission."""
    since = now - timedelta(days=days)
    settings = await growth_settings.load(session, workspace_id)
    calls = (
        await session.execute(
            select(
                func.count().filter(CallAttempt.system_outcome.in_(PICKED_UP)),
                func.count().filter(CallAttempt.system_outcome.in_(UNANSWERED)),
                func.coalesce(
                    func.sum(CallAttempt.duration_seconds).filter(CallAttempt.system_outcome.in_(PICKED_UP)),
                    0,
                ),
                func.coalesce(func.sum(CallAttempt.cost_inr), 0),
            ).where(CallAttempt.started_at >= since, CallAttempt.started_at < now)
        )
    ).one()
    connected, unanswered, connected_seconds, call_spend = (
        int(calls[0]),
        int(calls[1]),
        int(calls[2]),
        calls[3],
    )
    chats = int(
        await session.scalar(
            select(func.count(func.distinct(ConversationTurn.contact_id))).where(
                ConversationTurn.channel == "whatsapp",
                ConversationTurn.speaker == "person",
                ConversationTurn.at >= since,
                ConversationTurn.at < now,
            )
        )
        or 0
    )
    message_spend = await session.scalar(
        select(func.coalesce(func.sum(Message.cost_inr), 0)).where(
            Message.created_at >= since, Message.created_at < now
        )
    )
    visits = (
        await session.execute(
            # Visits whose time fell in the period: held (booked, came or not) and attended.
            select(
                func.count().filter(VisitBooking.status.in_(("booked", "attended", "no_show"))),
                func.count().filter(VisitBooking.status == "attended"),
            )
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(VisitSlot.starts_at >= since, VisitSlot.starts_at < now)
        )
    ).one()
    joined = int(
        await session.scalar(
            select(func.count(func.distinct(AdmissionRecord.contact_id))).where(
                AdmissionRecord.stage == "joined",
                AdmissionRecord.voided_at.is_(None),
                AdmissionRecord.occurred_on >= since.date(),
                AdmissionRecord.occurred_on <= now.date(),
            )
        )
        or 0
    )
    minutes = (
        connected * settings.minutes_per_connected_call
        + unanswered * settings.minutes_per_unanswered_dial
        + chats * settings.minutes_per_whatsapp_conversation
    )
    hours = Decimal(minutes) / 60
    spend = Decimal(call_spend or 0) + Decimal(message_spend or 0)
    per_admission = spend / joined if joined else None
    baseline = settings.baseline_cost_per_admission_inr
    return {
        "days": days,
        "work": {
            "calls_connected": connected,
            "connected_minutes": round(connected_seconds / 60, 1),
            "dials_unanswered": unanswered,
            "whatsapp_conversations": chats,
        },
        "time_saved": {
            "hours": str(hours.quantize(Decimal("0.1"))),
            "value_inr": _money(hours * settings.counsellor_hourly_cost_inr),
            "assumptions": settings.model_dump(
                include={
                    "minutes_per_connected_call",
                    "minutes_per_unanswered_dial",
                    "minutes_per_whatsapp_conversation",
                    "counsellor_hourly_cost_inr",
                }
            ),
        },
        "spend_inr": {
            "calls": _money(call_spend),
            "whatsapp": _money(message_spend),
            "total": _money(spend),
        },
        "results": {
            "visits_held": int(visits[0]),
            "visits_attended": int(visits[1]),
            "admissions_joined": joined,
            "cost_per_admission_inr": _money(per_admission) if per_admission is not None else None,
            "baseline_cost_per_admission_inr": _money(baseline) if baseline is not None else None,
            # What the same admissions would have cost at the baseline, less what they cost here.
            "saved_against_baseline_inr": (
                _money((Decimal(baseline) - per_admission) * joined)
                if baseline is not None and per_admission is not None
                else None
            ),
        },
    }


async def reasons_report(
    session: AsyncSession, now: datetime, days: int, campaign_id: uuid.UUID | None = None
) -> dict[str, Any]:
    """Why families said no on calls, why counsellors marked them lost, and who they chose instead."""
    since = now - timedelta(days=days)
    query = (
        select(Outcome.fields, Outcome.review)
        .join(CallAttempt, CallAttempt.id == Outcome.call_attempt_id)
        .where(
            Outcome.created_at >= since, Outcome.created_at < now, Outcome.validation_status != "needs_review"
        )
    )
    if campaign_id is not None:
        query = query.where(CallAttempt.campaign_id == campaign_id)
    objections: Counter[str] = Counter()
    samples: dict[str, list[str]] = {}
    competitors: Counter[str] = Counter()
    competitor_names: dict[str, str] = {}
    for fields, review in (await session.execute(query)).all():
        answer = (review or {}).get("fields") or fields or {}
        category = answer.get("objection_category")
        objection = answer.get("objection")
        if category not in LABELS:
            category = categorise(objection if isinstance(objection, str) else None)
        if category is not None:
            objections[category] += 1
            if isinstance(objection, str) and objection.strip():
                bucket = samples.setdefault(category, [])
                if len(bucket) < SAMPLES_PER_REASON:
                    bucket.append(objection.strip()[:120])
        name = clean_competitor(
            answer.get("competitor") if isinstance(answer.get("competitor"), str) else None
        )
        if name:
            competitors[name.casefold()] += 1
            competitor_names.setdefault(name.casefold(), name)
    lost_query = select(AdmissionRecord.lost_reason, func.count()).where(
        AdmissionRecord.stage == "lost",
        AdmissionRecord.voided_at.is_(None),
        AdmissionRecord.occurred_on >= since.date(),
    )
    if campaign_id is not None:
        lost_query = lost_query.where(AdmissionRecord.attributed_campaign_id == campaign_id)
    lost = {
        str(k or "other"): int(n)
        for k, n in (await session.execute(lost_query.group_by(AdmissionRecord.lost_reason))).all()
    }
    total = sum(objections.values())
    return {
        "days": days,
        "campaign_id": str(campaign_id) if campaign_id else None,
        "objections": [
            {
                "category": key,
                "label": LABELS.get(key, key),
                "count": count,
                "share": round(count / total, 3) if total else 0,
                "examples": samples.get(key, []),
            }
            for key, count in objections.most_common()
        ],
        "lost": [
            {"reason": key, "label": LABELS.get(key, key.replace("_", " ").capitalize()), "count": count}
            for key, count in sorted(lost.items(), key=lambda kv: -kv[1])
        ],
        "competitors": [
            {"name": competitor_names[key], "mentions": count}
            for key, count in competitors.most_common(TOP_COMPETITORS)
        ],
    }


async def call_times_report(session: AsyncSession, now: datetime) -> dict[str, Any]:
    """Pick-up rates by retry band and by hour of the day (IST), over the retry planner's lookback."""
    bands = await band_stats(session, now)
    hour = func.extract("hour", func.timezone("Asia/Kolkata", CallAttempt.started_at))
    rows = await session.execute(
        select(hour, func.count(), func.count().filter(CallAttempt.system_outcome.in_(PICKED_UP)))
        .where(
            CallAttempt.direction == "outbound",
            CallAttempt.started_at >= now - timedelta(days=60),
            CallAttempt.system_outcome.in_(COUNTED),
        )
        .group_by(hour)
        .order_by(hour)
    )

    def rate(dials: int, picked: int) -> float | None:
        return round(picked / dials, 3) if dials else None

    return {
        "lookback_days": 60,
        "min_dials": MIN_DIALS,
        "bands": [
            {
                "band": band,
                "dials": dials,
                "picked_up": picked,
                "rate": rate(dials, picked),
                "trusted": dials >= MIN_DIALS,
            }
            for band, (dials, picked) in sorted(bands.items())
        ],
        "hours": [
            {"hour": int(h), "dials": int(d), "picked_up": int(p), "rate": rate(int(d), int(p))}
            for h, d, p in rows.all()
        ],
    }


async def counsellors_report(session: AsyncSession, now: datetime, days: int) -> dict[str, Any]:
    """For each counsellor: their families, task follow-through, and where their families got to."""
    since = now - timedelta(days=days)
    counsellors = list(
        await session.scalars(select(Counsellor).order_by(Counsellor.active.desc(), Counsellor.name))
    )
    families = dict(
        (
            await session.execute(
                select(Contact.counsellor_id, func.count())
                .where(Contact.counsellor_id.is_not(None))
                .group_by(Contact.counsellor_id)
            )
        ).all()
    )
    hot = dict(
        (
            await session.execute(
                select(Contact.counsellor_id, func.count())
                .where(Contact.counsellor_id.is_not(None), Contact.lead_tier == "hot")
                .group_by(Contact.counsellor_id)
            )
        ).all()
    )
    tasks = {
        cid: (int(done), int(open_), int(overdue), hours)
        for cid, done, open_, overdue, hours in (
            await session.execute(
                select(
                    Task.counsellor_id,
                    func.count().filter(Task.status == "done", Task.completed_at >= since),
                    func.count().filter(Task.status.in_(OPEN_TASK)),
                    func.count().filter(Task.status.in_(OPEN_TASK), Task.due_at < now),
                    func.percentile_cont(0.5)
                    .within_group(func.extract("epoch", Task.completed_at - Task.created_at) / 3600)
                    .filter(Task.status == "done", Task.completed_at >= since),
                )
                .where(Task.counsellor_id.is_not(None))
                .group_by(Task.counsellor_id)
            )
        ).all()
    }
    attended = dict(
        (
            await session.execute(
                select(Contact.counsellor_id, func.count(func.distinct(VisitBooking.contact_id)))
                .join(VisitBooking, VisitBooking.contact_id == Contact.id)
                .where(
                    Contact.counsellor_id.is_not(None),
                    VisitBooking.status == "attended",
                    VisitBooking.attendance_marked_at >= since,
                )
                .group_by(Contact.counsellor_id)
            )
        ).all()
    )
    joined = dict(
        (
            await session.execute(
                select(Contact.counsellor_id, func.count(func.distinct(AdmissionRecord.contact_id)))
                .join(AdmissionRecord, AdmissionRecord.contact_id == Contact.id)
                .where(
                    Contact.counsellor_id.is_not(None),
                    AdmissionRecord.stage == "joined",
                    AdmissionRecord.voided_at.is_(None),
                    AdmissionRecord.occurred_on >= since.date(),
                )
                .group_by(Contact.counsellor_id)
            )
        ).all()
    )
    out = []
    for counsellor in counsellors:
        done, open_, overdue, hours = tasks.get(counsellor.id, (0, 0, 0, None))
        count = int(families.get(counsellor.id, 0))
        enrolled = int(joined.get(counsellor.id, 0))
        out.append(
            {
                "id": str(counsellor.id),
                "name": counsellor.name,
                "active": counsellor.active,
                "families": count,
                "hot_families": int(hot.get(counsellor.id, 0)),
                "tasks_done": done,
                "tasks_open": open_,
                "tasks_overdue": overdue,
                "median_hours_to_done": round(float(hours), 1) if hours is not None else None,
                "visits_attended": int(attended.get(counsellor.id, 0)),
                "admissions_joined": enrolled,
                "join_rate": round(enrolled / count, 3) if count else None,
            }
        )
    return {"days": days, "counsellors": out}
