"""Read views of people and their journeys: who is where, and everything that happened to one person.

A journey is one contact in one campaign. Its stage is the furthest step it has reached:

    new -> called -> reached -> messaged -> replied -> visit_booked

new: not called yet; called: dialled but never answered; reached: a call was answered; messaged:
a WhatsApp message went out; replied: the person wrote back on WhatsApp; visit_booked: a campus
visit is booked. Steps can be skipped (an unreached contact is messaged), so the stage is a summary
and the journey view shows each step on its own.

Everything here is counted from the operational tables at request time and holds no message text:
the words people wrote and said are read through the conversation and transcript routes, which
are audited.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Select, Subquery, and_, case, exists, false, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from reachloop.db.models import (
    CallAttempt,
    CallTranscript,
    Campaign,
    CampaignContact,
    Contact,
    ConversationTurn,
    Counsellor,
    Message,
    Outcome,
    Task,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.heavy_use import WINDOWS, Activity, over_limits
from reachloop.services.billing import PAISA
from reachloop.services.calls import RETRYABLE, masked_from_last4
from reachloop.services.common import not_found

STAGES = ("new", "called", "reached", "messaged", "replied", "visit_booked")
OPEN_TASK_STATUSES = ("open", "acknowledged")
_DIGITS = re.compile(r"\d")


@dataclass(frozen=True)
class Page:
    items: list[dict[str, Any]]
    total: int


def _effective_label() -> Any:
    """A reviewer's label wins over the model's."""
    return func.coalesce(Outcome.review_label, Outcome.label)


def _search(q: str | None) -> Any:
    """Match a name, or the last four digits of the number when the search holds four or more."""
    if not q or not q.strip():
        return None
    q = q.strip()
    digits = "".join(_DIGITS.findall(q))
    clauses = [Contact.name.ilike(f"%{_escape_like(q)}%", escape="\\")]
    if len(digits) >= 4:
        clauses.append(Contact.phone_last4 == digits[-4:])
    return or_(*clauses)


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _activity(now: datetime) -> tuple[Subquery, Subquery]:
    """Per contact, the calls they made to the line and the WhatsApp messages they wrote, counted
    in each heavy-use window (see domain/heavy_use.py)."""
    longest = now - timedelta(hours=max(w.hours for w in WINDOWS))
    started = func.coalesce(CallAttempt.started_at, CallAttempt.created_at)
    call_columns: list[Any] = []
    message_columns: list[Any] = []
    for w in WINDOWS:
        since = now - timedelta(hours=w.hours)
        call_columns += [
            func.count().filter(started >= since).label(f"calls_in_{w.key}"),
            func.coalesce(func.sum(CallAttempt.duration_seconds).filter(started >= since), 0).label(
                f"call_seconds_{w.key}"
            ),
        ]
        message_columns.append(func.count().filter(ConversationTurn.at >= since).label(f"messages_{w.key}"))
    calls_in = (
        select(CallAttempt.contact_id, *call_columns)
        .where(CallAttempt.direction == "inbound", started >= longest)
        .group_by(CallAttempt.contact_id)
        .subquery("calls_in")
    )
    wrote = (
        select(ConversationTurn.contact_id, *message_columns)
        .where(
            ConversationTurn.speaker == "person",
            ConversationTurn.channel == "whatsapp",
            ConversationTurn.at >= longest,
        )
        .group_by(ConversationTurn.contact_id)
        .subquery("wrote")
    )
    return calls_in, wrote


def _heavy(calls_in: Subquery, wrote: Subquery) -> ColumnElement[bool]:
    """True when any measure reached its limit in any window."""
    clauses = []
    for w in WINDOWS:
        clauses += [
            func.coalesce(calls_in.c[f"calls_in_{w.key}"], 0) >= w.calls_in,
            func.coalesce(calls_in.c[f"call_seconds_{w.key}"], 0) >= w.call_minutes * 60,
            func.coalesce(wrote.c[f"messages_{w.key}"], 0) >= w.messages,
        ]
    return or_(*clauses)


def _journeys(campaign_id: uuid.UUID | None, q: str | None, now: datetime) -> Select[Any]:
    """One row per contact in a campaign, with the counts its stage is worked out from."""
    call_scope = [CallAttempt.campaign_id == campaign_id] if campaign_id else []
    calls = (
        select(
            CallAttempt.contact_id,
            CallAttempt.campaign_id,
            func.count().label("calls"),
            func.bool_or(CallAttempt.answered_at.is_not(None)).label("reached"),
            func.max(func.coalesce(CallAttempt.started_at, CallAttempt.created_at)).label("last_call_at"),
        )
        .where(*call_scope)
        .group_by(CallAttempt.contact_id, CallAttempt.campaign_id)
        .subquery("calls")
    )
    ranked = (
        select(
            CallAttempt.contact_id,
            CallAttempt.campaign_id,
            _effective_label().label("label"),
            Outcome.validation_status,
            func.row_number()
            .over(
                partition_by=(CallAttempt.contact_id, CallAttempt.campaign_id),
                order_by=Outcome.created_at.desc(),
            )
            .label("n"),
        )
        .join(Outcome, Outcome.call_attempt_id == CallAttempt.id)
        .where(*call_scope)
        .subquery("ranked")
    )
    message_scope = [Message.campaign_id == campaign_id] if campaign_id else []
    messages = (
        select(
            Message.contact_id,
            Message.campaign_id,
            func.count().filter(Message.status != "failed").label("messages"),
            func.count().filter(Message.status == "failed").label("failed_messages"),
            func.max(Message.created_at).label("last_message_at"),
        )
        .where(*message_scope)
        .group_by(Message.contact_id, Message.campaign_id)
        .subquery("messages")
    )
    turns = (
        select(
            ConversationTurn.contact_id,
            func.bool_or(
                and_(ConversationTurn.speaker == "person", ConversationTurn.channel == "whatsapp")
            ).label("replied"),
            func.max(ConversationTurn.at).label("last_turn_at"),
        )
        .group_by(ConversationTurn.contact_id)
        .subquery("turns")
    )
    tasks = (
        select(Task.contact_id, func.count().label("open_tasks"))
        .where(Task.status.in_(OPEN_TASK_STATUSES))
        .group_by(Task.contact_id)
        .subquery("tasks")
    )
    # A visit belongs to the campaign it was booked in; one booked on WhatsApp without a campaign
    # counts for every campaign the person is in.
    visit_at = (
        select(func.min(VisitSlot.starts_at))
        .select_from(VisitBooking)
        .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
        .where(
            VisitBooking.contact_id == CampaignContact.contact_id,
            VisitBooking.status == "booked",
            or_(VisitBooking.campaign_id == CampaignContact.campaign_id, VisitBooking.campaign_id.is_(None)),
        )
        .correlate(CampaignContact)
        .scalar_subquery()
    )

    n_calls = func.coalesce(calls.c.calls, 0)
    n_messages = func.coalesce(messages.c.messages, 0)
    reached = func.coalesce(calls.c.reached, false())
    replied = func.coalesce(turns.c.replied, false())
    stage = case(
        (visit_at.is_not(None), literal("visit_booked")),
        (replied, literal("replied")),
        (n_messages > 0, literal("messaged")),
        (reached, literal("reached")),
        (n_calls > 0, literal("called")),
        else_=literal("new"),
    )
    last_activity = func.greatest(
        CampaignContact.created_at, calls.c.last_call_at, messages.c.last_message_at, turns.c.last_turn_at
    )
    calls_in, wrote = _activity(now)
    on_link = lambda sub: and_(  # noqa: E731
        sub.c.contact_id == CampaignContact.contact_id, sub.c.campaign_id == CampaignContact.campaign_id
    )
    query = (
        select(
            Contact.id.label("contact_id"),
            Contact.name,
            Contact.phone_last4,
            Contact.language,
            # What the upload or typed entry gave for the person, shown on the campaign's Contacts tab.
            Contact.enquiry_at,
            Contact.enquiry_source,
            Contact.fields,
            Contact.opted_out_at,
            Contact.lead_score,
            Contact.lead_tier,
            Contact.admission_stage,
            Contact.counsellor_id,
            Counsellor.name.label("counsellor_name"),
            CampaignContact.campaign_id,
            Campaign.name.label("campaign_name"),
            CampaignContact.status,
            CampaignContact.final_outcome,
            CampaignContact.callback_at,
            CampaignContact.created_at.label("added_at"),
            n_calls.label("calls"),
            reached.label("reached"),
            calls.c.last_call_at,
            ranked.c.label.label("latest_outcome"),
            ranked.c.validation_status.label("latest_outcome_status"),
            n_messages.label("messages"),
            func.coalesce(messages.c.failed_messages, 0).label("failed_messages"),
            replied.label("replied"),
            visit_at.label("visit_at"),
            func.coalesce(tasks.c.open_tasks, 0).label("open_tasks"),
            stage.label("stage"),
            last_activity.label("last_activity_at"),
            _heavy(calls_in, wrote).label("heavy_use"),
        )
        .select_from(CampaignContact)
        .join(Contact, Contact.id == CampaignContact.contact_id)
        .join(Campaign, Campaign.id == CampaignContact.campaign_id)
        .outerjoin(Counsellor, Counsellor.id == Contact.counsellor_id)
        .outerjoin(calls, on_link(calls))
        .outerjoin(ranked, and_(on_link(ranked), ranked.c.n == 1))
        .outerjoin(messages, on_link(messages))
        .outerjoin(turns, turns.c.contact_id == CampaignContact.contact_id)
        .outerjoin(tasks, tasks.c.contact_id == CampaignContact.contact_id)
        .outerjoin(calls_in, calls_in.c.contact_id == CampaignContact.contact_id)
        .outerjoin(wrote, wrote.c.contact_id == CampaignContact.contact_id)
    )
    if campaign_id:
        query = query.where(CampaignContact.campaign_id == campaign_id)
    matched = _search(q)
    if matched is not None:
        query = query.where(matched)
    return query


def _journey_row(row: Any) -> dict[str, Any]:
    out = dict(row._mapping)
    out["phone_masked"] = masked_from_last4(out.pop("phone_last4"))
    out["opted_out"] = out.pop("opted_out_at") is not None or out["final_outcome"] == "do_not_call"
    return out


async def list_journeys(
    session: AsyncSession,
    *,
    campaign_id: uuid.UUID | None,
    stage: str | None,
    heavy_use: bool = False,
    q: str | None,
    limit: int,
    offset: int,
    lead_tier: str | None = None,
    admission_stage: str | None = None,
    counsellor_id: uuid.UUID | None = None,
    contact_ids: set[uuid.UUID] | None = None,
    now: datetime,
) -> tuple[Page, dict[str, int], int]:
    """A page of journeys, most recent activity first, how many sit at each stage, and how many
    are heavy users.

    The counts follow the campaign and search filters but not the stage or heavy-use filters, so
    they can be shown as the choices those filters offer.
    """
    journeys = _journeys(campaign_id, q, now).subquery("journeys")
    people = []
    if lead_tier:
        people.append(journeys.c.lead_tier == lead_tier)
    if admission_stage == "none":
        people.append(journeys.c.admission_stage.is_(None))
    elif admission_stage:
        people.append(journeys.c.admission_stage == admission_stage)
    if counsellor_id:
        people.append(journeys.c.counsellor_id == counsellor_id)
    if contact_ids is not None:
        # A funnel group, worked out by services/analytics; an empty group lists nobody.
        people.append(journeys.c.contact_id.in_(contact_ids) if contact_ids else false())
    counts = {key: 0 for key in STAGES}
    for key, n in (
        await session.execute(
            select(journeys.c.stage, func.count()).where(*people).group_by(journeys.c.stage)
        )
    ).all():
        counts[key] = int(n)
    heavy_count = await session.scalar(
        select(func.count()).select_from(journeys).where(*people, journeys.c.heavy_use)
    )
    where: list[Any] = [*people, journeys.c.stage == stage] if stage else list(people)
    if heavy_use:
        where.append(journeys.c.heavy_use)
    total = await session.scalar(select(func.count()).select_from(journeys).where(*where))
    rows = (
        await session.execute(
            select(journeys)
            .where(*where)
            .order_by(journeys.c.last_activity_at.desc(), journeys.c.contact_id)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return Page([_journey_row(r) for r in rows], int(total or 0)), counts, int(heavy_count or 0)


# --- One person ------------------------------------------------------------------------------


async def contact_journey(session: AsyncSession, contact_id: uuid.UUID, *, now: datetime) -> dict[str, Any]:
    """Everything that happened to one contact, across campaigns: no message text, only facts."""
    contact = await session.get(Contact, contact_id)
    if contact is None:
        raise not_found("Contact")

    journeys = [
        _journey_row(r)
        for r in (
            await session.execute(
                _journeys(None, None, now)
                .where(CampaignContact.contact_id == contact_id)
                .order_by(CampaignContact.created_at)
            )
        ).all()
    ]

    calls = (
        await session.execute(
            select(CallAttempt, Outcome, CallTranscript.turn_count, CallTranscript.opening_language)
            .outerjoin(Outcome, Outcome.call_attempt_id == CallAttempt.id)
            .outerjoin(CallTranscript, CallTranscript.call_attempt_id == CallAttempt.id)
            .where(CallAttempt.contact_id == contact_id)
            .order_by(func.coalesce(CallAttempt.started_at, CallAttempt.created_at))
        )
    ).all()
    messages = (
        await session.scalars(
            select(Message).where(Message.contact_id == contact_id).order_by(Message.created_at)
        )
    ).all()
    tasks = (
        await session.scalars(select(Task).where(Task.contact_id == contact_id).order_by(Task.created_at))
    ).all()
    visits = (
        await session.execute(
            select(VisitBooking, VisitSlot)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(VisitBooking.contact_id == contact_id)
            .order_by(VisitBooking.created_at)
        )
    ).all()
    counsellor = await session.get(Counsellor, contact.counsellor_id) if contact.counsellor_id else None

    return {
        "costs": _costs([attempt for attempt, *_ in calls], messages),
        "usage": await _usage(session, contact_id, now),
        "contact": {
            "id": contact.id,
            "name": contact.name,
            "phone_masked": masked_from_last4(contact.phone_last4),
            "language": contact.language,
            "subject_is_minor": contact.subject_is_minor,
            "enquiry_at": contact.enquiry_at,
            "enquiry_source": contact.enquiry_source,
            "fields": contact.fields,
            "opted_out_at": contact.opted_out_at,
            "invalid_reason": contact.invalid_reason,
            "created_at": contact.created_at,
            "lead_score": contact.lead_score,
            "lead_tier": contact.lead_tier,
            "lead_score_reasons": contact.lead_score_reasons or [],
            "lead_scored_at": contact.lead_scored_at,
            "admission_stage": contact.admission_stage,
            "admission_stage_on": contact.admission_stage_on,
            "counsellor_id": contact.counsellor_id,
            "counsellor_name": counsellor.name if counsellor else None,
        },
        "journeys": journeys,
        "calls": [
            {
                "id": attempt.id,
                "campaign_id": attempt.campaign_id,
                "direction": attempt.direction,
                "attempt_no": attempt.attempt_no,
                "band": attempt.band,
                "system_outcome": attempt.system_outcome,
                "started_at": attempt.started_at or attempt.created_at,
                "answered_at": attempt.answered_at,
                "ended_at": attempt.ended_at,
                "duration_seconds": attempt.duration_seconds,
                "cost_inr": attempt.cost_inr,
                "has_transcript": turn_count is not None,
                "turn_count": turn_count,
                "opening_language": language,
                "outcome": _outcome_brief(outcome),
            }
            for attempt, outcome, turn_count, language in calls
        ],
        "messages": [
            {
                "id": m.id,
                "campaign_id": m.campaign_id,
                "kind": m.kind,
                "template_name": m.template_name,
                "language": m.template_language,
                "status": m.status,
                "error": m.error,
                "cost_inr": m.cost_inr,
                "created_at": m.created_at,
                "sent_at": m.sent_at,
                "delivered_at": m.delivered_at,
                "read_at": m.read_at,
                "replied_at": m.replied_at,
            }
            for m in messages
        ],
        "tasks": [
            {
                "id": t.id,
                "campaign_id": t.campaign_id,
                "kind": t.kind,
                "reason": t.reason,
                "status": t.status,
                "due_at": t.due_at,
                "created_at": t.created_at,
                "completed_at": t.completed_at,
                "completed_by": t.completed_by,
            }
            for t in tasks
        ],
        "visits": [
            {
                "id": booking.id,
                "campaign_id": booking.campaign_id,
                "call_attempt_id": booking.call_attempt_id,
                "label": slot.label,
                "starts_at": slot.starts_at,
                "visitors": booking.visitors,
                "status": booking.status,
                "created_at": booking.created_at,
                "confirmed_at": booking.confirmed_at,
                "attendance_marked_at": booking.attendance_marked_at,
                "actual_visitors": booking.actual_visitors,
                "feedback": booking.feedback,
            }
            for booking, slot in visits
        ],
    }


async def _usage(session: AsyncSession, contact_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """The calls and messages this person started in each window, and whether any is heavy."""
    calls_in, wrote = _activity(now)
    called = (
        (await session.execute(select(calls_in).where(calls_in.c.contact_id == contact_id)))
        .mappings()
        .first()
    )
    written = (
        (await session.execute(select(wrote).where(wrote.c.contact_id == contact_id))).mappings().first()
    )
    out: dict[str, Any] = {"heavy": False}
    for w in WINDOWS:
        activity = Activity(
            calls_in=int(called[f"calls_in_{w.key}"]) if called else 0,
            call_seconds=int(called[f"call_seconds_{w.key}"]) if called else 0,
            messages=int(written[f"messages_{w.key}"]) if written else 0,
        )
        over = over_limits(w, activity)
        out["heavy"] = out["heavy"] or bool(over)
        out[w.key] = {
            "hours": w.hours,
            "calls_in": activity.calls_in,
            "call_seconds": activity.call_seconds,
            "messages": activity.messages,
            "over": over,
            "limits": {"calls_in": w.calls_in, "call_minutes": w.call_minutes, "messages": w.messages},
        }
    return out


def _costs(attempts: Sequence[CallAttempt], messages: Sequence[Message]) -> dict[str, Any]:
    """What the workspace was charged for this person, the same figures as a campaign's spend.

    A call is charged for its connected time and a template message at its category's price; an
    unanswered call, a failed message and a reply inside the service window cost nothing.
    """
    charged_calls = [a for a in attempts if a.cost_inr]
    sent = [m for m in messages if m.status != "failed"]
    paid = [m for m in sent if m.cost_inr]
    calls_inr = sum((a.cost_inr for a in charged_calls if a.cost_inr), Decimal(0)).quantize(PAISA)
    whatsapp_inr = sum((m.cost_inr for m in paid if m.cost_inr), Decimal(0)).quantize(PAISA)
    return {
        "total_inr": calls_inr + whatsapp_inr,
        "calls_inr": calls_inr,
        "whatsapp_inr": whatsapp_inr,
        "calls": len(attempts),
        "calls_charged": len(charged_calls),
        "connected_seconds": sum(a.duration_seconds or 0 for a in charged_calls),
        "messages": len(sent),
        "messages_charged": len(paid),
    }


def _outcome_brief(outcome: Outcome | None) -> dict[str, Any] | None:
    if outcome is None:
        return None
    return {
        "id": outcome.id,
        "label": outcome.review_label or outcome.label,
        "sub_label": outcome.sub_label,
        "summary": outcome.summary,
        "next_action": outcome.next_action,
        "validation_status": outcome.validation_status,
        "confidence": float(outcome.confidence),
    }


# --- Calls -----------------------------------------------------------------------------------


async def list_calls(
    session: AsyncSession,
    *,
    campaign_id: uuid.UUID | None,
    contact_id: uuid.UUID | None,
    result: str | None,
    direction: str | None,
    with_transcript: bool,
    q: str | None,
    limit: int,
    offset: int,
) -> Page:
    """Call attempts, newest first, with who was called and what the analysis found."""
    started = func.coalesce(CallAttempt.started_at, CallAttempt.created_at)
    where: list[Any] = []
    if campaign_id:
        where.append(CallAttempt.campaign_id == campaign_id)
    if contact_id:
        where.append(CallAttempt.contact_id == contact_id)
    if result:
        where.append(CallAttempt.system_outcome == result)
    if direction:
        where.append(CallAttempt.direction == direction)
    if with_transcript:
        where.append(CallTranscript.id.is_not(None))
    matched = _search(q)
    if matched is not None:
        where.append(matched)

    # The Retry button: the latest call to the person in its campaign, made by the agent, nobody
    # spoke, and the person may still be called there (request_retry checks it all again).
    newer = aliased(CallAttempt)
    latest = ~exists().where(
        newer.campaign_id == CallAttempt.campaign_id,
        newer.contact_id == CallAttempt.contact_id,
        newer.created_at > CallAttempt.created_at,
    )
    retry_queued = and_(
        latest,
        CampaignContact.status == "pending",
        CampaignContact.retry_requested_at.is_not(None),
    )
    can_retry = and_(
        latest,
        CallAttempt.direction == "outbound",
        CallAttempt.system_outcome.in_([o.value for o in RETRYABLE]),
        Contact.invalid_reason.is_(None),
        Contact.opted_out_at.is_(None),
        Campaign.status != "archived",
        CampaignContact.status.not_in(("stopped", "in_progress")),
        ~retry_queued,
    )

    base = (
        select(
            CallAttempt.id,
            CallAttempt.campaign_id,
            Campaign.name.label("campaign_name"),
            CallAttempt.contact_id,
            Contact.name.label("contact_name"),
            Contact.phone_last4,
            CallAttempt.direction,
            CallAttempt.attempt_no,
            CallAttempt.band,
            CallAttempt.system_outcome,
            started.label("started_at"),
            CallAttempt.answered_at,
            CallAttempt.duration_seconds,
            CallTranscript.turn_count,
            CallTranscript.opening_language,
            Outcome.id.label("outcome_id"),
            _effective_label().label("outcome_label"),
            Outcome.sub_label.label("outcome_sub_label"),
            Outcome.summary.label("outcome_summary"),
            Outcome.validation_status.label("outcome_status"),
            func.coalesce(can_retry, false()).label("can_retry"),
            func.coalesce(retry_queued, false()).label("retry_queued"),
        )
        .select_from(CallAttempt)
        .join(Contact, Contact.id == CallAttempt.contact_id)
        .join(Campaign, Campaign.id == CallAttempt.campaign_id)
        .outerjoin(
            CampaignContact,
            and_(
                CampaignContact.campaign_id == CallAttempt.campaign_id,
                CampaignContact.contact_id == CallAttempt.contact_id,
            ),
        )
        .outerjoin(CallTranscript, CallTranscript.call_attempt_id == CallAttempt.id)
        .outerjoin(Outcome, Outcome.call_attempt_id == CallAttempt.id)
        .where(*where)
    )
    total = await session.scalar(select(func.count()).select_from(base.subquery()))
    rows = (
        await session.execute(base.order_by(started.desc(), CallAttempt.id).limit(limit).offset(offset))
    ).all()
    items = []
    for row in rows:
        item = dict(row._mapping)
        item["phone_masked"] = masked_from_last4(item.pop("phone_last4"))
        item["has_transcript"] = item["turn_count"] is not None
        items.append(item)
    return Page(items, int(total or 0))


async def message_statuses(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The delivery status of each outbound message named."""
    if not ids:
        return {}
    rows = await session.execute(select(Message.id, Message.status).where(Message.id.in_(ids)))
    return {message_id: status for message_id, status in rows.all()}


def parse_uuid(text: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(text)
    except ValueError:
        return None
