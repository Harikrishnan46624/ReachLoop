"""Cost analysis for the platform operator: cost to serve per line, step, journey and campaign.

These are the platform's own figures: vendor prices, what workspaces were charged, and the margin
between them. The operator CLI (`reachloop costs ...`) reads them as the schema owner; the
workspace API does not expose them.

Four levels, each a list of flat rows that export to CSV as they are:

- lines: every usage line, with its journey, step, quantity, unit and price version;
- steps: every call attempt and journey job, costed or not, so a free step still shows;
- journeys: one row per contact in a campaign: its dials, connected time, cost, charge, margin;
- campaigns: totals and unit costs, including cost per connected minute, the technical design's
  cost-to-serve measure (pilot estimate ₹3.85, target ₹2.5 or less at scale).

Cost is grouped by category, the part of a usage kind before the colon: voice (speech-to-text and
text-to-speech), llm, sarvam (the voice agent), telephony, whatsapp, embedding. Any other kind,
such as LiveKit time recorded before calls moved to Sarvam, counts as other. Knowledge-set work
(document embeddings, fact-sheet drafting) belongs to a workspace, not a campaign: it appears in
lines only.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Integer, String, and_, case, cast, exists, func, literal, null, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    CallAttempt,
    Campaign,
    CampaignContact,
    CreditEntry,
    JourneyJob,
    Message,
    UsageRecord,
    VisitBooking,
)
from reachloop.services.common import not_found

CATEGORIES = ("voice", "llm", "sarvam", "telephony", "whatsapp", "embedding")
# The design's cost-to-serve target for a connected minute at scale.
TARGET_PER_CONNECTED_MINUTE_INR = Decimal("2.5")
_ZERO = Decimal(0)
_UNIT = Decimal("0.0001")

U, J, A = UsageRecord, JourneyJob, CallAttempt
_category = func.split_part(U.kind, ":", 1)


@dataclass(frozen=True, slots=True)
class Scope:
    """Which rows to read. Time limits apply to lines and steps, by when they were recorded."""

    workspace_id: uuid.UUID | None = None
    campaign_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None


def _category_sums() -> list[Any]:
    sums = [
        func.coalesce(func.sum(U.cost_inr).filter(_category == name), 0).label(f"{name}_inr")
        for name in CATEGORIES
    ]
    other = func.coalesce(func.sum(U.cost_inr).filter(_category.not_in(CATEGORIES)), 0)
    return [*sums, other.label("other_inr")]


CATEGORY_COLUMNS = tuple(f"{name}_inr" for name in (*CATEGORIES, "other"))


def _where(scope: Scope, workspace: Any, campaign: Any, created: Any | None = None) -> list[Any]:
    where = []
    if scope.workspace_id is not None:
        where.append(workspace == scope.workspace_id)
    if scope.campaign_id is not None:
        where.append(campaign == scope.campaign_id)
    if created is not None and scope.since is not None:
        where.append(created >= scope.since)
    if created is not None and scope.until is not None:
        where.append(created < scope.until)
    return where


def _charged_for(ref_prefix: str, workspace: Any, record_id: Any) -> Any:
    """What the workspace was charged for one call or message: its credit-ledger debit."""
    return (
        select(func.coalesce(-func.sum(CreditEntry.delta_inr), 0))
        .where(
            CreditEntry.workspace_id == workspace,
            CreditEntry.ref == func.concat(ref_prefix, cast(record_id, String)),
        )
        .scalar_subquery()
    )


def _plain(row: dict[str, Any]) -> dict[str, Any]:
    """Ids and times as text, so a row writes to CSV or JSON as it is."""
    return {
        k: str(v) if isinstance(v, uuid.UUID) else v.isoformat() if isinstance(v, datetime) else v
        for k, v in row.items()
    }


def _ratio(numerator: Decimal, denominator: Decimal | int) -> Decimal | None:
    return (Decimal(numerator) / Decimal(denominator)).quantize(_UNIT) if denominator else None


# --- Lines -------------------------------------------------------------------------------------

LINE_COLUMNS = (
    "created_at",
    "workspace_id",
    "campaign_id",
    "contact_id",
    "step",
    "step_id",
    "call_attempt_id",
    "attempt_no",
    "journey_job_id",
    "category",
    "kind",
    "model",
    "quantity",
    "unit",
    "input_tokens",
    "cached_tokens",
    "output_tokens",
    "cost_inr",
    "price_version",
    "source_type",
    "source_id",
)

_step_name = case(
    (
        U.journey_job_id.is_not(None),
        case(
            (J.kind == "analyse_call", "analyse_call"),
            else_=func.concat("playbook:", J.step["action"].astext),
        ),
    ),
    (U.call_attempt_id.is_not(None), "call"),
    else_=U.source_type,
)


async def iter_lines(session: AsyncSession, scope: Scope) -> AsyncIterator[dict[str, Any]]:
    """Every usage line in scope, oldest first, streamed so a large export stays small in memory."""
    query = (
        select(
            U.created_at,
            U.workspace_id,
            U.campaign_id,
            U.contact_id,
            _step_name.label("step"),
            func.coalesce(U.journey_job_id, U.call_attempt_id).label("step_id"),
            U.call_attempt_id,
            A.attempt_no,
            U.journey_job_id,
            _category.label("category"),
            U.kind,
            U.model,
            U.quantity,
            U.unit,
            U.input_tokens,
            U.cached_tokens,
            U.output_tokens,
            U.cost_inr,
            U.price_version,
            U.source_type,
            U.source_id,
        )
        .outerjoin(J, J.id == U.journey_job_id)
        .outerjoin(A, A.id == U.call_attempt_id)
        .where(*_where(scope, U.workspace_id, U.campaign_id, U.created_at))
        .order_by(U.created_at, U.id)
    )
    result = await session.stream(query.execution_options(yield_per=1000))
    async for row in result.mappings():
        yield _plain(dict(row))


# --- Steps -------------------------------------------------------------------------------------

STEP_COLUMNS = (
    "at",
    "workspace_id",
    "campaign_id",
    "contact_id",
    "step",
    "step_id",
    "attempt_no",
    "status",
    "connected_seconds",
    "cost_inr",
    *CATEGORY_COLUMNS,
    "charged_inr",
)


async def steps(session: AsyncSession, scope: Scope, *, contact_id: uuid.UUID | None = None) -> list[dict]:
    """Every call attempt and journey job in scope with what it cost, in the order they happened.

    A dial's own lines are those without a journey job; an analysis job's lines name both its job
    and the call it analysed, and are counted on the job.
    """
    call_cost = (
        select(U.call_attempt_id.label("id"), func.sum(U.cost_inr).label("cost_inr"), *_category_sums())
        .where(U.journey_job_id.is_(None), U.call_attempt_id.is_not(None))
        .group_by(U.call_attempt_id)
        .subquery()
    )
    calls = select(
        func.coalesce(A.started_at, A.created_at).label("at"),
        A.workspace_id,
        A.campaign_id,
        A.contact_id,
        literal("call", String).label("step"),
        A.id.label("step_id"),
        A.attempt_no,
        A.system_outcome.label("status"),
        A.duration_seconds.label("connected_seconds"),
        func.coalesce(call_cost.c.cost_inr, 0).label("cost_inr"),
        *[func.coalesce(call_cost.c[name], 0).label(name) for name in CATEGORY_COLUMNS],
        _charged_for("call:", A.workspace_id, A.id).label("charged_inr"),
    ).outerjoin(call_cost, call_cost.c.id == A.id)
    calls = calls.where(*_where(scope, A.workspace_id, A.campaign_id, A.created_at))

    job_cost = (
        select(U.journey_job_id.label("id"), func.sum(U.cost_inr).label("cost_inr"), *_category_sums())
        .where(U.journey_job_id.is_not(None))
        .group_by(U.journey_job_id)
        .subquery()
    )
    message_charge = (
        select(func.coalesce(-func.sum(CreditEntry.delta_inr), 0))
        .select_from(Message)
        .join(
            CreditEntry,
            and_(
                CreditEntry.workspace_id == Message.workspace_id,
                CreditEntry.ref == func.concat("message:", cast(Message.id, String)),
            ),
        )
        .where(
            Message.workspace_id == J.workspace_id,
            Message.idempotency_key == func.concat("whatsapp:", J.idempotency_key),
        )
        .scalar_subquery()
    )
    jobs = select(
        func.coalesce(J.finished_at, J.run_at).label("at"),
        J.workspace_id,
        J.campaign_id,
        J.contact_id,
        case(
            (J.kind == "analyse_call", "analyse_call"),
            else_=func.concat("playbook:", J.step["action"].astext),
        ).label("step"),
        J.id.label("step_id"),
        cast(null(), Integer).label("attempt_no"),
        J.status,
        cast(null(), Integer).label("connected_seconds"),
        func.coalesce(job_cost.c.cost_inr, 0).label("cost_inr"),
        *[func.coalesce(job_cost.c[name], 0).label(name) for name in CATEGORY_COLUMNS],
        message_charge.label("charged_inr"),
    ).outerjoin(job_cost, job_cost.c.id == J.id)
    jobs = jobs.where(*_where(scope, J.workspace_id, J.campaign_id, J.created_at))

    if contact_id is not None:
        calls = calls.where(A.contact_id == contact_id)
        jobs = jobs.where(J.contact_id == contact_id)
    rows = [dict(r) for r in (await session.execute(calls)).mappings()]
    rows += [dict(r) for r in (await session.execute(jobs)).mappings()]
    rows.sort(key=lambda r: (r["at"], 0 if r["step"] == "call" else 1, str(r["step_id"])))
    return [_plain(r) for r in rows]


# --- Journeys ----------------------------------------------------------------------------------

JOURNEY_COLUMNS = (
    "workspace_id",
    "campaign_id",
    "contact_id",
    "status",
    "final_outcome",
    "dials",
    "answered",
    "connected_seconds",
    "steps",
    "visit_booked",
    "cost_inr",
    *CATEGORY_COLUMNS,
    "charged_inr",
    "margin_inr",
)


def _journey_parts() -> tuple[Any, Any, Any, Any]:
    cost = (
        select(U.campaign_id, U.contact_id, func.sum(U.cost_inr).label("cost_inr"), *_category_sums())
        .where(U.campaign_id.is_not(None), U.contact_id.is_not(None))
        .group_by(U.campaign_id, U.contact_id)
        .subquery()
    )
    dials = (
        select(
            A.campaign_id,
            A.contact_id,
            func.count().label("dials"),
            func.count(A.answered_at).label("answered"),
            func.coalesce(func.sum(A.duration_seconds), 0).label("connected_seconds"),
            func.coalesce(-func.sum(CreditEntry.delta_inr), 0).label("charged_inr"),
        )
        # A charge's ref is unique in its workspace, so the join adds at most one row per dial.
        .outerjoin(
            CreditEntry,
            and_(
                CreditEntry.workspace_id == A.workspace_id,
                CreditEntry.ref == func.concat("call:", cast(A.id, String)),
            ),
        )
        .group_by(A.campaign_id, A.contact_id)
        .subquery()
    )
    sent = (
        select(
            Message.campaign_id,
            Message.contact_id,
            func.coalesce(-func.sum(CreditEntry.delta_inr), 0).label("charged_inr"),
        )
        .join(
            CreditEntry,
            and_(
                CreditEntry.workspace_id == Message.workspace_id,
                CreditEntry.ref == func.concat("message:", cast(Message.id, String)),
            ),
        )
        .group_by(Message.campaign_id, Message.contact_id)
        .subquery()
    )
    jobs = (
        select(J.campaign_id, J.contact_id, func.count().label("jobs"))
        .group_by(J.campaign_id, J.contact_id)
        .subquery()
    )
    return cost, dials, sent, jobs


async def journeys(session: AsyncSession, scope: Scope, *, contact_id: uuid.UUID | None = None) -> list[dict]:
    """One row per contact in each campaign in scope: what reaching them cost, and what it earned."""
    cost, dials, sent, jobs = _journey_parts()
    CC = CampaignContact

    def on(part: Any) -> Any:
        return and_(part.c.campaign_id == CC.campaign_id, part.c.contact_id == CC.contact_id)

    total_cost = func.coalesce(cost.c.cost_inr, 0)
    charged = func.coalesce(dials.c.charged_inr, 0) + func.coalesce(sent.c.charged_inr, 0)
    booked = exists().where(
        VisitBooking.campaign_id == CC.campaign_id,
        VisitBooking.contact_id == CC.contact_id,
        VisitBooking.status == "booked",
    )
    query = (
        select(
            CC.workspace_id,
            CC.campaign_id,
            CC.contact_id,
            CC.status,
            CC.final_outcome,
            func.coalesce(dials.c.dials, 0).label("dials"),
            func.coalesce(dials.c.answered, 0).label("answered"),
            func.coalesce(dials.c.connected_seconds, 0).label("connected_seconds"),
            (func.coalesce(dials.c.dials, 0) + func.coalesce(jobs.c.jobs, 0)).label("steps"),
            booked.label("visit_booked"),
            total_cost.label("cost_inr"),
            *[func.coalesce(cost.c[name], 0).label(name) for name in CATEGORY_COLUMNS],
            charged.label("charged_inr"),
            (charged - total_cost).label("margin_inr"),
        )
        .outerjoin(cost, on(cost))
        .outerjoin(dials, on(dials))
        .outerjoin(sent, on(sent))
        .outerjoin(jobs, on(jobs))
        .where(*_where(scope, CC.workspace_id, CC.campaign_id))
        .order_by(CC.campaign_id, total_cost.desc(), CC.contact_id)
    )
    if contact_id is not None:
        query = query.where(CC.contact_id == contact_id)
    return [_plain(dict(r)) for r in (await session.execute(query)).mappings()]


# --- Campaigns ---------------------------------------------------------------------------------

CAMPAIGN_COLUMNS = (
    "workspace_id",
    "campaign_id",
    "campaign_name",
    "journeys",
    "journeys_reached",
    "visits_booked",
    "dials",
    "answered",
    "connected_minutes",
    "cost_inr",
    *CATEGORY_COLUMNS,
    "charged_inr",
    "margin_inr",
    "margin_pct",
    "cost_per_connected_minute_inr",
    "cost_per_dial_inr",
    "cost_per_journey_inr",
    "cost_per_journey_reached_inr",
    "cost_per_visit_booked_inr",
)


def _campaign_row(campaign: Campaign, journey_rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    def total(column: str) -> Decimal:
        return sum((Decimal(r[column]) for r in journey_rows), _ZERO)

    cost, charged = total("cost_inr"), total("charged_inr")
    seconds = int(total("connected_seconds"))
    dials = int(total("dials"))
    reached = sum(1 for r in journey_rows if r["answered"])
    visits = sum(1 for r in journey_rows if r["visit_booked"])
    # Cost to serve per connected minute: everything but WhatsApp, as in the design's cost table.
    voice_loop = cost - total("whatsapp_inr")
    minutes = Decimal(seconds) / 60
    return {
        "workspace_id": str(campaign.workspace_id),
        "campaign_id": str(campaign.id),
        "campaign_name": campaign.name,
        "journeys": len(journey_rows),
        "journeys_reached": reached,
        "visits_booked": visits,
        "dials": dials,
        "answered": int(total("answered")),
        "connected_minutes": minutes.quantize(Decimal("0.1")),
        "cost_inr": cost,
        **{name: total(name) for name in CATEGORY_COLUMNS},
        "charged_inr": charged,
        "margin_inr": charged - cost,
        "margin_pct": _ratio((charged - cost) * 100, charged) if charged else None,
        "cost_per_connected_minute_inr": _ratio(voice_loop, minutes) if seconds else None,
        "cost_per_dial_inr": _ratio(cost, dials),
        "cost_per_journey_inr": _ratio(cost, len(journey_rows)),
        "cost_per_journey_reached_inr": _ratio(cost, reached),
        "cost_per_visit_booked_inr": _ratio(cost, visits),
    }


async def campaigns(session: AsyncSession, scope: Scope) -> list[dict[str, Any]]:
    """One row per campaign in scope, totalled from its journeys."""
    found = (
        await session.scalars(
            select(Campaign)
            .where(*_where(scope, Campaign.workspace_id, Campaign.id))
            .order_by(Campaign.created_at)
        )
    ).all()
    by_campaign: dict[str, list[dict[str, Any]]] = {}
    for row in await journeys(session, Scope(scope.workspace_id, scope.campaign_id)):
        by_campaign.setdefault(row["campaign_id"], []).append(row)
    return [_campaign_row(c, by_campaign.get(str(c.id), [])) for c in found]


async def campaign_summary(session: AsyncSession, campaign_id: uuid.UUID) -> dict[str, Any]:
    """One campaign: its totals and unit costs, with cost by usage kind and by step."""
    campaign = await session.get(Campaign, campaign_id)
    if campaign is None:
        raise not_found("Campaign")
    scope = Scope(campaign_id=campaign_id)
    summary = _campaign_row(campaign, await journeys(session, scope))

    by_kind = await session.execute(
        select(U.kind, func.sum(U.quantity), func.min(U.unit), func.sum(U.cost_inr))
        .where(U.campaign_id == campaign_id)
        .group_by(U.kind)
        .order_by(func.sum(U.cost_inr).desc())
    )
    by_step: dict[str, dict[str, Any]] = {}
    for step in await steps(session, scope):
        entry = by_step.setdefault(step["step"], {"steps": 0, "cost_inr": _ZERO})
        entry["steps"] += 1
        entry["cost_inr"] += Decimal(step["cost_inr"])
    for entry in by_step.values():
        entry["cost_per_step_inr"] = _ratio(entry["cost_inr"], entry["steps"])
    versions = await session.scalars(
        select(U.price_version).where(U.campaign_id == campaign_id).distinct().order_by(U.price_version)
    )
    return {
        **summary,
        "target_per_connected_minute_inr": TARGET_PER_CONNECTED_MINUTE_INR,
        "by_kind": {
            kind: {"quantity": quantity, "unit": unit, "cost_inr": cost}
            for kind, quantity, unit, cost in by_kind.all()
        },
        "by_step": by_step,
        "price_versions": [v for v in versions if v is not None],
    }


async def journey_detail(
    session: AsyncSession, campaign_id: uuid.UUID, contact_id: uuid.UUID
) -> dict[str, Any]:
    """One journey, step by step, with every usage line of each step."""
    scope = Scope(campaign_id=campaign_id)
    [journey] = await journeys(session, scope, contact_id=contact_id) or [None]
    if journey is None:
        raise not_found("Journey")
    lines: dict[str, list[dict[str, Any]]] = {}
    async for line in iter_lines(session, scope):
        if line["contact_id"] == str(contact_id):
            lines.setdefault(str(line["step_id"]), []).append(
                {k: line[k] for k in ("kind", "model", "quantity", "unit", "cost_inr", "price_version")}
            )
    journey_steps = await steps(session, scope, contact_id=contact_id)
    for step in journey_steps:
        step["lines"] = lines.get(str(step["step_id"]), [])
    return {**journey, "journey_steps": journey_steps}
