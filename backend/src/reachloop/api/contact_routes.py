"""v1 routes for people and calls across campaigns: who is at which step of their journey, one
person's whole journey, and every call. They hold names and facts, never message text: what people
wrote and said is read through the conversation and transcript routes, which are audited."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from reachloop.api.deps import READ_TRANSCRIPTS, WORK_TASKS, RequestContext, require
from reachloop.services import analytics, calls, contact_views
from reachloop.services.common import audit, invalid

router = APIRouter(prefix="/v1")

# Names are shown to the roles that already read what people said; a viewer sees only totals.
PeopleReader = Annotated[RequestContext, Depends(require(*READ_TRANSCRIPTS))]
# Asking for one more call is follow-up work: the roles that work tasks.
FollowUpWorker = Annotated[RequestContext, Depends(require(*WORK_TASKS))]

Stage = Literal["new", "called", "reached", "messaged", "replied", "visit_booked"]
LeadTier = Literal["hot", "warm", "cold"]
AdmissionStage = Literal["applied", "fee_paid", "joined", "lost"]
# Where a family stopped in a campaign's admission funnel (domain/funnel.GROUPS).
FunnelGroup = Literal[
    "not_tried",
    "not_reached",
    "no_interest",
    "interested_no_visit",
    "hot_no_visit",
    "visit_upcoming",
    "missed_visit",
    "visit_unmarked",
    "visit_tomorrow_unconfirmed",
    "came_no_application",
    "applied_no_fee",
    "paid_not_joined",
    "joined",
]


class ScoreReason(BaseModel):
    points: int
    reason: str


class JourneyOut(BaseModel):
    """One contact in one campaign, and how far they have come."""

    contact_id: UUID
    name: str | None
    phone_masked: str
    language: str | None
    enquiry_at: datetime | None
    enquiry_source: str | None
    # The campaign fields beyond the core ones (student name, course, …), as imported.
    fields: dict[str, Any]
    opted_out: bool
    lead_score: int | None
    lead_tier: LeadTier | None
    admission_stage: AdmissionStage | None
    counsellor_id: UUID | None
    counsellor_name: str | None
    campaign_id: UUID
    campaign_name: str
    status: str
    final_outcome: str | None
    callback_at: datetime | None
    added_at: datetime
    calls: int
    reached: bool
    last_call_at: datetime | None
    latest_outcome: str | None
    latest_outcome_status: str | None
    messages: int
    failed_messages: int
    replied: bool
    visit_at: datetime | None
    open_tasks: int
    stage: Stage
    last_activity_at: datetime
    heavy_use: bool


class JourneyPage(BaseModel):
    items: list[JourneyOut]
    total: int
    stage_counts: dict[str, int]
    heavy_use_count: int


class ContactOut(BaseModel):
    id: UUID
    name: str | None
    phone_masked: str
    language: str | None
    subject_is_minor: bool
    enquiry_at: datetime | None
    enquiry_source: str | None
    fields: dict[str, Any]
    opted_out_at: datetime | None
    invalid_reason: str | None
    created_at: datetime
    lead_score: int | None
    lead_tier: LeadTier | None
    lead_score_reasons: list[ScoreReason]
    lead_scored_at: datetime | None
    admission_stage: AdmissionStage | None
    admission_stage_on: date | None
    counsellor_id: UUID | None
    counsellor_name: str | None


class OutcomeBrief(BaseModel):
    id: UUID
    label: str
    sub_label: str
    summary: str
    next_action: str
    validation_status: str
    confidence: float


class JourneyCall(BaseModel):
    id: UUID
    campaign_id: UUID
    direction: Literal["outbound", "inbound"]
    attempt_no: int
    band: str | None
    system_outcome: str | None
    started_at: datetime
    answered_at: datetime | None
    ended_at: datetime | None
    duration_seconds: int | None
    cost_inr: Decimal | None
    has_transcript: bool
    turn_count: int | None
    opening_language: str | None
    outcome: OutcomeBrief | None


class JourneyMessage(BaseModel):
    id: UUID
    campaign_id: UUID | None
    kind: Literal["template", "session"]
    template_name: str
    language: str | None
    status: str
    error: str | None
    cost_inr: Decimal | None
    created_at: datetime
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None
    replied_at: datetime | None


class JourneyTask(BaseModel):
    id: UUID
    campaign_id: UUID | None
    kind: str
    reason: str
    status: str
    due_at: datetime
    created_at: datetime
    completed_at: datetime | None
    completed_by: str | None


class JourneyVisit(BaseModel):
    id: UUID
    campaign_id: UUID | None
    call_attempt_id: UUID | None
    label: str
    starts_at: datetime
    visitors: int
    status: str
    created_at: datetime
    confirmed_at: datetime | None
    attendance_marked_at: datetime | None
    actual_visitors: int | None
    feedback: str | None


class JourneyCosts(BaseModel):
    """What the workspace was charged for this person: calls by connected time, paid WhatsApp
    templates at their price. Unanswered calls, failed messages and replies in the window are free."""

    total_inr: Decimal
    calls_inr: Decimal
    whatsapp_inr: Decimal
    calls: int
    calls_charged: int
    connected_seconds: int
    messages: int
    messages_charged: int


class UsageLimits(BaseModel):
    calls_in: int
    call_minutes: int
    messages: int


class UsageWindow(BaseModel):
    """What the person started in the window: calls to the line and WhatsApp messages they wrote."""

    hours: int
    calls_in: int
    call_seconds: int
    messages: int
    over: list[Literal["calls_in", "call_minutes", "messages"]]
    limits: UsageLimits


class HeavyUse(BaseModel):
    """Whether this person's own calls and messages reached a heavy-use limit (domain/heavy_use.py)."""

    heavy: bool
    last_24h: UsageWindow
    last_7d: UsageWindow


class ContactJourneyOut(BaseModel):
    contact: ContactOut
    costs: JourneyCosts
    usage: HeavyUse
    journeys: list[JourneyOut]
    calls: list[JourneyCall]
    messages: list[JourneyMessage]
    tasks: list[JourneyTask]
    visits: list[JourneyVisit]


class CallRow(BaseModel):
    id: UUID
    campaign_id: UUID
    campaign_name: str
    contact_id: UUID
    contact_name: str | None
    phone_masked: str
    direction: Literal["outbound", "inbound"]
    attempt_no: int
    band: str | None
    system_outcome: str | None
    started_at: datetime
    answered_at: datetime | None
    duration_seconds: int | None
    has_transcript: bool
    turn_count: int | None
    opening_language: str | None
    outcome_id: UUID | None
    outcome_label: str | None
    outcome_sub_label: str | None
    outcome_summary: str | None
    outcome_status: str | None
    # The latest call to the person in its campaign, not answered, and they may be called again.
    can_retry: bool
    # A retry was asked for after this call and has not been placed yet.
    retry_queued: bool


class CallPage(BaseModel):
    items: list[CallRow]
    total: int


@router.get(
    "/contacts",
    response_model=JourneyPage,
    tags=["contacts"],
    summary="Contacts in campaigns with the step each has reached, most recent activity first",
)
async def get_contacts(
    ctx: PeopleReader,
    campaign_id: UUID | None = None,
    stage: Stage | None = None,
    heavy_use: Annotated[
        bool, Query(description="Only people whose own calls or WhatsApp messages reached a limit")
    ] = False,
    q: Annotated[str | None, Query(max_length=100, description="A name, or the number's last digits")] = None,
    lead_tier: LeadTier | None = None,
    admission_stage: Annotated[
        Literal["applied", "fee_paid", "joined", "lost", "none"] | None,
        Query(description="An admission stage, or none for families with no stage recorded"),
    ] = None,
    counsellor_id: UUID | None = None,
    funnel_group: Annotated[
        FunnelGroup | None,
        Query(description="Where the family stopped in the campaign's admission funnel; needs campaign_id"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JourneyPage:
    if funnel_group is not None and campaign_id is None:
        raise invalid("campaign_required", "A funnel group belongs to one campaign: give campaign_id too.")
    async with ctx.session() as session:
        contact_ids = (
            await analytics.funnel_group_contacts(session, campaign_id, funnel_group, ctx.now())
            if funnel_group is not None and campaign_id is not None
            else None
        )
        page, counts, heavy = await contact_views.list_journeys(
            session,
            campaign_id=campaign_id,
            stage=stage,
            heavy_use=heavy_use,
            q=q,
            limit=limit,
            offset=offset,
            lead_tier=lead_tier,
            admission_stage=admission_stage,
            counsellor_id=counsellor_id,
            contact_ids=contact_ids,
            now=ctx.now(),
        )
    return JourneyPage(
        items=[JourneyOut.model_validate(i) for i in page.items],
        total=page.total,
        stage_counts=counts,
        heavy_use_count=heavy,
    )


@router.get(
    "/contacts/{contact_id}",
    response_model=ContactJourneyOut,
    tags=["contacts"],
    summary="One contact's whole journey: campaigns, calls, messages, tasks and visits; audited",
)
async def get_contact(contact_id: UUID, ctx: PeopleReader) -> ContactJourneyOut:
    async with ctx.session() as session:
        journey = await contact_views.contact_journey(session, contact_id, now=ctx.now())
        audit(
            session, ctx.workspace_id, ctx.actor, "contact.read", target_type="contact", target_id=contact_id
        )
    return ContactJourneyOut.model_validate(journey)


@router.get(
    "/calls",
    response_model=CallPage,
    tags=["calls"],
    summary="Call attempts across campaigns, newest first, with who was called and the outcome",
)
async def get_calls(
    ctx: PeopleReader,
    campaign_id: UUID | None = None,
    contact_id: UUID | None = None,
    result: Annotated[
        str | None, Query(max_length=30, description="A system outcome, e.g. connected")
    ] = None,
    direction: Literal["outbound", "inbound"] | None = None,
    with_transcript: bool = False,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CallPage:
    async with ctx.session() as session:
        page = await contact_views.list_calls(
            session,
            campaign_id=campaign_id,
            contact_id=contact_id,
            result=result,
            direction=direction,
            with_transcript=with_transcript,
            q=q,
            limit=limit,
            offset=offset,
        )
    return CallPage(items=[CallRow.model_validate(i) for i in page.items], total=page.total)


class RetryOut(BaseModel):
    call_id: UUID
    campaign_id: UUID
    contact_id: UUID
    queued_at: datetime
    # The dialler calls only while the campaign runs; otherwise the call waits for its next run.
    campaign_running: bool


@router.post(
    "/calls/{call_id}/retry",
    response_model=RetryOut,
    tags=["calls"],
    summary="Call the person again after an unanswered call: next in the campaign's queue; audited",
)
async def retry_call(call_id: UUID, ctx: FollowUpWorker) -> RetryOut:
    async with ctx.session() as session:
        queued = await calls.request_retry(session, ctx.actor, ctx.workspace_id, call_id, now=ctx.now())
    return RetryOut(
        call_id=queued.call_id,
        campaign_id=queued.campaign_id,
        contact_id=queued.contact_id,
        queued_at=queued.queued_at,
        campaign_running=queued.campaign_running,
    )
