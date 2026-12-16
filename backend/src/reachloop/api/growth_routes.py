"""v1 routes for growth and savings: visit attendance, admission stages, counsellors, lead sources,
the Insights reports, and bringing known people back into a campaign.

`router` holds the console's routes (API keys and roles). `public` holds the two routes called
from outside the console: a website form posting an enquiry with its lead-source token, and Meta's
lead ads webhook, which is signed with the Meta app's secret.
"""

from __future__ import annotations

import hmac
import json
import logging
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from reachloop.api.deps import (
    ADMIN,
    ALL_ROLES,
    MANAGE_CAMPAIGNS,
    READ_TRANSCRIPTS,
    WORK_TASKS,
    Container,
    RequestContext,
    container,
    require,
)
from reachloop.api.mvp_schemas import VisitBookingOut
from reachloop.channels.meta_leads import parse_notices
from reachloop.channels.whatsapp_cloud import valid_signature
from reachloop.db.models import LOST_REASONS, ApiKey, Contact, LeadSource
from reachloop.services import admissions, counsellors, growth_settings, insights, lead_intake, reactivation
from reachloop.services.common import not_found

logger = logging.getLogger("reachloop.api.growth")

router = APIRouter(prefix="/v1")
public = APIRouter(prefix="/v1")

Reader = Annotated[RequestContext, Depends(require(*ALL_ROLES))]
Manager = Annotated[RequestContext, Depends(require(*MANAGE_CAMPAIGNS))]
Admin = Annotated[RequestContext, Depends(require(*ADMIN))]
# Counsellors mark visits and record admission stages: they are the ones who meet the families.
FrontDesk = Annotated[RequestContext, Depends(require(*WORK_TASKS))]
PeopleReader = Annotated[RequestContext, Depends(require(*READ_TRANSCRIPTS))]

Days = Annotated[int, Query(ge=1, le=insights.MAX_DAYS, description="The report covers this many days")]
Stage = Literal["applied", "fee_paid", "joined", "lost"]


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Visit attendance -------------------------------------------------------------------------


class AttendanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["attended", "no_show"]
    actual_visitors: int | None = Field(None, ge=0, le=20, description="How many came, if attended")


class SlotAttendanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["attended", "no_show"] = Field(description="For every booking of the slot still unmarked")


class MarkedOut(BaseModel):
    marked: int


class UnmarkedOut(BaseModel):
    unmarked: int


@router.patch(
    "/visit-bookings/{booking_id}",
    response_model=VisitBookingOut,
    tags=["visits"],
    summary="Mark whether the family came; a no-show starts the no-show follow-ups",
)
async def mark_visit(booking_id: UUID, body: AttendanceIn, ctx: FrontDesk) -> VisitBookingOut:
    async with ctx.session() as session:
        booking = await admissions.mark_attendance(
            session,
            ctx.actor,
            ctx.workspace_id,
            booking_id,
            status=body.status,
            via="console",
            now=ctx.now(),
            actual_visitors=body.actual_visitors,
        )
        await session.refresh(booking)
        return VisitBookingOut.model_validate(booking)


@router.post(
    "/visit-slots/{slot_id}/attendance",
    response_model=MarkedOut,
    tags=["visits"],
    summary="Mark every still-unmarked booking of a visit slot at once",
)
async def mark_slot(slot_id: UUID, body: SlotAttendanceIn, ctx: FrontDesk) -> MarkedOut:
    async with ctx.session() as session:
        marked = await admissions.mark_unmarked(
            session, ctx.actor, ctx.workspace_id, slot_id, status=body.status, now=ctx.now()
        )
    return MarkedOut(marked=marked)


@router.get(
    "/visit-bookings-unmarked",
    response_model=UnmarkedOut,
    tags=["visits"],
    summary="How many visits more than a day past still have no attendance marked",
)
async def count_unmarked(ctx: Reader) -> UnmarkedOut:
    async with ctx.session() as session:
        return UnmarkedOut(unmarked=await admissions.unmarked_count(session, ctx.now()))


# --- Admission stages -------------------------------------------------------------------------


class AdmissionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: Stage
    occurred_on: date
    lost_reason: str | None = Field(None, description=f"Needed for lost: one of {', '.join(LOST_REASONS)}")
    external_ref: str | None = Field(None, max_length=100, description="The ERP's application or roll number")


class AdmissionRecordOut(_Out):
    id: UUID
    contact_id: UUID
    stage: str
    lost_reason: str | None
    occurred_on: date
    source: str
    recorded_by: str
    external_ref: str | None
    attributed_campaign_id: UUID | None
    attribution_rule: str
    voided_at: datetime | None
    voided_by: str | None
    created_at: datetime


class AdmissionRecorded(BaseModel):
    record: AdmissionRecordOut
    created: bool


class AdmissionImportOut(BaseModel):
    rows: int
    recorded: int
    already_recorded: int
    unmatched: int
    invalid: int
    issues: list[dict[str, Any]]


@router.get(
    "/contacts/{contact_id}/admissions",
    response_model=list[AdmissionRecordOut],
    tags=["admissions"],
    summary="A family's admission stages, newest first, voided ones included",
)
async def list_admissions(contact_id: UUID, ctx: PeopleReader) -> list[AdmissionRecordOut]:
    async with ctx.session() as session:
        if await session.get(Contact, contact_id) is None:
            raise not_found("Contact")
        return [
            AdmissionRecordOut.model_validate(r) for r in await admissions.records_for(session, contact_id)
        ]


@router.post(
    "/contacts/{contact_id}/admissions",
    response_model=AdmissionRecorded,
    tags=["admissions"],
    summary="Record that a family applied, paid the fee, joined or was lost; repeating it is harmless",
)
async def record_admission(contact_id: UUID, body: AdmissionIn, ctx: FrontDesk) -> AdmissionRecorded:
    async with ctx.session() as session:
        record, created = await admissions.record_stage(
            session,
            ctx.actor,
            ctx.workspace_id,
            contact_id,
            stage=body.stage,
            occurred_on=body.occurred_on,
            via="console",
            now=ctx.now(),
            lost_reason=body.lost_reason,
            external_ref=body.external_ref,
        )
        await session.refresh(record)
        return AdmissionRecorded(record=AdmissionRecordOut.model_validate(record), created=created)


@router.post(
    "/admission-records/{record_id}/void",
    response_model=AdmissionRecordOut,
    tags=["admissions"],
    summary="Withdraw a stage recorded by mistake; the record stays, marked void",
)
async def void_admission(record_id: UUID, ctx: FrontDesk) -> AdmissionRecordOut:
    async with ctx.session() as session:
        record = await admissions.void_record(session, ctx.actor, ctx.workspace_id, record_id, now=ctx.now())
        await session.refresh(record)
        return AdmissionRecordOut.model_validate(record)


@router.post(
    "/admission-imports",
    response_model=AdmissionImportOut,
    tags=["admissions"],
    summary="Record stages from the admissions office's sheet: phone, stage, date, and a reason if lost",
)
async def import_admissions(
    ctx: Manager, file: Annotated[UploadFile, File(description="CSV or .xlsx")]
) -> AdmissionImportOut:
    settings = ctx.container.settings
    data = await file.read(settings.max_upload_bytes + 1)
    async with ctx.session() as session:
        report = await admissions.import_admissions(
            session,
            ctx.actor,
            ctx.workspace_id,
            filename=file.filename or "admissions.csv",
            data=data,
            phone_hash_key=settings.phone_hash_key_bytes,
            default_region=settings.default_phone_region,
            max_rows=settings.max_import_rows,
            max_bytes=settings.max_upload_bytes,
            now=ctx.now(),
        )
    return AdmissionImportOut(
        rows=report.rows,
        recorded=report.recorded,
        already_recorded=report.already_recorded,
        unmatched=report.unmatched,
        invalid=report.invalid,
        issues=report.issues,
    )


# --- Counsellors ------------------------------------------------------------------------------


class CounsellorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    api_key_id: UUID | None = Field(None, description="The console key this counsellor signs in with")


class CounsellorUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=100)
    api_key_id: UUID | None = None
    active: bool | None = None


class CounsellorOut(_Out):
    id: UUID
    name: str
    api_key_id: UUID | None
    active: bool
    families: int = 0
    open_tasks: int = 0
    created_at: datetime


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    counsellor_id: UUID | None = Field(description="None hands the family back to nobody")


class AssignedOut(BaseModel):
    contact_id: UUID
    counsellor_id: UUID | None


class ConsoleKeyOut(_Out):
    """A console key, to link to a counsellor: never the key itself, nor its hash."""

    id: UUID
    name: str
    key_prefix: str
    role: str
    created_at: datetime


@router.get(
    "/console-keys",
    response_model=list[ConsoleKeyOut],
    tags=["counsellors"],
    summary="The workspace's unrevoked console keys, by name and role, to link one to a counsellor",
)
async def list_console_keys(ctx: Admin) -> list[ConsoleKeyOut]:
    async with ctx.session() as session:
        keys = await session.scalars(select(ApiKey).where(ApiKey.revoked_at.is_(None)).order_by(ApiKey.name))
        return [ConsoleKeyOut.model_validate(k) for k in keys]


@router.get("/counsellors", response_model=list[CounsellorOut], tags=["counsellors"])
async def get_counsellors(ctx: Reader) -> list[CounsellorOut]:
    async with ctx.session() as session:
        rows = await counsellors.list_counsellors(session)
    return [
        CounsellorOut.model_validate(c).model_copy(update={"families": f, "open_tasks": t})
        for c, f, t in rows
    ]


@router.get(
    "/counsellors/me",
    response_model=CounsellorOut | None,
    tags=["counsellors"],
    summary="The counsellor linked to the key making the request, if any",
)
async def get_me(ctx: Reader) -> CounsellorOut | None:
    async with ctx.session() as session:
        me = await counsellors.for_key(session, ctx.principal.api_key_id)
        return CounsellorOut.model_validate(me) if me else None


@router.post(
    "/counsellors", response_model=CounsellorOut, status_code=status.HTTP_201_CREATED, tags=["counsellors"]
)
async def create_counsellor(body: CounsellorIn, ctx: Admin) -> CounsellorOut:
    async with ctx.session() as session:
        counsellor = await counsellors.create(
            session, ctx.actor, ctx.workspace_id, name=body.name, api_key_id=body.api_key_id
        )
        await session.refresh(counsellor)
        return CounsellorOut.model_validate(counsellor)


@router.patch(
    "/counsellors/{counsellor_id}",
    response_model=CounsellorOut,
    tags=["counsellors"],
    summary="Rename, link a console key, or deactivate; deactivating hands back their families",
)
async def update_counsellor(counsellor_id: UUID, body: CounsellorUpdate, ctx: Admin) -> CounsellorOut:
    async with ctx.session() as session:
        counsellor = await counsellors.update_counsellor(
            session,
            ctx.actor,
            ctx.workspace_id,
            counsellor_id,
            name=body.name,
            api_key_id=body.api_key_id,
            set_api_key="api_key_id" in body.model_fields_set,
            active=body.active,
        )
        await session.flush()
        await session.refresh(counsellor)
        return CounsellorOut.model_validate(counsellor)


@router.put(
    "/contacts/{contact_id}/counsellor",
    response_model=AssignedOut,
    tags=["counsellors"],
    summary="Give a family, and their open tasks, to a counsellor",
)
async def assign_counsellor(contact_id: UUID, body: AssignIn, ctx: Manager) -> AssignedOut:
    async with ctx.session() as session:
        contact = await session.get(Contact, contact_id, with_for_update=True)
        if contact is None:
            raise not_found("Contact")
        await counsellors.assign(session, ctx.actor, ctx.workspace_id, contact, body.counsellor_id)
    return AssignedOut(contact_id=contact_id, counsellor_id=body.counsellor_id)


# --- Growth settings --------------------------------------------------------------------------


@router.get("/growth-settings", response_model=growth_settings.GrowthSettings, tags=["insights"])
async def get_growth_settings(ctx: Reader) -> growth_settings.GrowthSettings:
    async with ctx.session() as session:
        return await growth_settings.load(session, ctx.workspace_id)


@router.put(
    "/growth-settings",
    response_model=growth_settings.GrowthSettings,
    tags=["insights"],
    summary="The assumptions behind time saved, the cost per admission to beat, and auto-assignment",
)
async def put_growth_settings(
    body: growth_settings.GrowthSettings, ctx: Admin
) -> growth_settings.GrowthSettings:
    async with ctx.session() as session:
        return await growth_settings.save(session, ctx.actor, ctx.workspace_id, body)


# --- Insights ---------------------------------------------------------------------------------


@router.get(
    "/insights/value", tags=["insights"], summary="Time and money saved, spend and cost per admission"
)
async def get_value(ctx: Reader, days: Days = 30) -> dict[str, Any]:
    async with ctx.session() as session:
        return await insights.value_report(session, ctx.workspace_id, ctx.now(), days)


@router.get(
    "/insights/reasons",
    tags=["insights"],
    summary="Why families say no, why they were lost, and who they chose",
)
async def get_reasons(ctx: Reader, days: Days = 90, campaign_id: UUID | None = None) -> dict[str, Any]:
    async with ctx.session() as session:
        return await insights.reasons_report(session, ctx.now(), days, campaign_id)


@router.get("/insights/call-times", tags=["insights"], summary="Pick-up rates by retry band and hour of day")
async def get_call_times(ctx: Reader) -> dict[str, Any]:
    async with ctx.session() as session:
        return await insights.call_times_report(session, ctx.now())


@router.get(
    "/insights/counsellors",
    tags=["insights"],
    summary="Each counsellor's families, follow-through and results",
)
async def get_counsellor_report(ctx: Reader, days: Days = 30) -> dict[str, Any]:
    async with ctx.session() as session:
        return await insights.counsellors_report(session, ctx.now(), days)


# --- Bring known people into a campaign -------------------------------------------------------


class PeopleAdded(BaseModel):
    matched: int
    added: int


@router.post(
    "/campaigns/{campaign_id}/people",
    response_model=PeopleAdded,
    tags=["campaigns"],
    summary="Add people the workspace already knows, chosen by filter; dry_run counts them only",
)
async def add_people(
    campaign_id: UUID, body: reactivation.PeopleFilter, ctx: Manager, dry_run: bool = False
) -> PeopleAdded:
    async with ctx.session() as session:
        if dry_run:
            matched = await reactivation.preview(session, campaign_id, body)
            return PeopleAdded(matched=matched, added=0)
        added = await reactivation.add_people(session, ctx.actor, ctx.workspace_id, campaign_id, body)
    return PeopleAdded(matched=added, added=added)


# --- Lead sources -----------------------------------------------------------------------------


class LeadSourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    campaign_id: UUID
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["webhook", "meta_lead_ads"] = "webhook"
    meta_page_id: str | None = Field(None, pattern=r"^\d{3,40}$")
    meta_form_ids: list[Annotated[str, Field(pattern=r"^\d{3,40}$")]] = Field(
        default_factory=list, max_length=20
    )
    meta_access_token: str | None = Field(None, min_length=20, max_length=1000, repr=False)


class LeadSourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "disabled"] | None = None
    rotate_token: bool = False


class LeadSourceOut(_Out):
    id: UUID
    campaign_id: UUID
    name: str
    kind: str
    token_prefix: str
    meta_page_id: str | None
    meta_form_ids: list[str]
    status: str
    lead_count: int
    last_lead_at: datetime | None
    created_by: str
    created_at: datetime
    # Shown once, when the source is made or its token is rotated.
    token: str | None = None


class LeadIntakeOut(_Out):
    id: UUID
    source_id: UUID
    external_id: str | None
    status: str
    error: str | None
    contact_id: UUID | None
    received_at: datetime


@router.get("/lead-sources", response_model=list[LeadSourceOut], tags=["lead sources"])
async def list_lead_sources(ctx: Manager) -> list[LeadSourceOut]:
    async with ctx.session() as session:
        sources = await session.scalars(select(LeadSource).order_by(LeadSource.created_at.desc()))
        return [LeadSourceOut.model_validate(s) for s in sources]


@router.post(
    "/lead-sources",
    response_model=LeadSourceOut,
    status_code=status.HTTP_201_CREATED,
    tags=["lead sources"],
    summary="A website form or Meta lead ads page feeding a campaign; its token is shown once",
)
async def create_lead_source(body: LeadSourceIn, ctx: Admin) -> LeadSourceOut:
    async with ctx.session() as session:
        source, token = await lead_intake.create_source(
            session,
            ctx.container.keyring,
            ctx.actor,
            ctx.workspace_id,
            campaign_id=body.campaign_id,
            name=body.name,
            kind=body.kind,
            meta_page_id=body.meta_page_id,
            meta_form_ids=body.meta_form_ids,
            meta_access_token=body.meta_access_token,
        )
        await session.refresh(source)
        return LeadSourceOut.model_validate(source).model_copy(update={"token": token})


@router.patch(
    "/lead-sources/{source_id}",
    response_model=LeadSourceOut,
    tags=["lead sources"],
    summary="Disable or re-enable a source, or rotate its token (the old one stops at once)",
)
async def update_lead_source(source_id: UUID, body: LeadSourceUpdate, ctx: Admin) -> LeadSourceOut:
    async with ctx.session() as session:
        source, token = await lead_intake.update_source(
            session,
            ctx.actor,
            ctx.workspace_id,
            source_id,
            status=body.status,
            rotate_token=body.rotate_token,
        )
        await session.flush()
        await session.refresh(source)
        return LeadSourceOut.model_validate(source).model_copy(update={"token": token})


@router.get("/lead-intakes", response_model=list[LeadIntakeOut], tags=["lead sources"])
async def list_lead_intakes(
    ctx: Manager, source_id: UUID | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[LeadIntakeOut]:
    async with ctx.session() as session:
        return [
            LeadIntakeOut.model_validate(i)
            for i in await lead_intake.recent_intakes(session, source_id, limit)
        ]


# --- Public: enquiries in -------------------------------------------------------------------


class LeadAccepted(BaseModel):
    id: UUID
    status: str


_LEAD_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    "A valid lead source token is required.",
    headers={"WWW-Authenticate": "Bearer"},
)


@public.post(
    "/leads",
    response_model=LeadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["lead sources"],
    summary="A website form's enquiry, sent with the lead source's token; it is called first, in hours",
)
async def post_lead(
    lead: lead_intake.LeadIn,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
) -> LeadAccepted:
    if c.leads is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Lead intake is not configured.")
    if not authorization or not authorization.startswith("Bearer "):
        raise _LEAD_UNAUTHORIZED
    found = await c.leads.source_for_token(authorization.removeprefix("Bearer ").strip())
    if found is None:
        raise _LEAD_UNAUTHORIZED
    source_id, workspace_id = found
    intake = await c.leads.receive(workspace_id, source_id, lead, now=c.clock())
    return LeadAccepted(id=intake.id, status=intake.status)


@public.get("/webhooks/meta-leads", tags=["webhooks"], response_class=PlainTextResponse)
async def verify_meta_leads(
    c: Annotated[Container, Depends(container)],
    mode: Annotated[str, Query(alias="hub.mode")] = "",
    token: Annotated[str, Query(alias="hub.verify_token")] = "",
    challenge: Annotated[str, Query(alias="hub.challenge", max_length=200)] = "",
) -> str:
    expected = c.settings.meta_leads_token
    wanted = expected.get_secret_value().encode() if expected is not None else b""
    if not wanted or mode != "subscribe" or not hmac.compare_digest(token.encode(), wanted):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Verification failed.")
    return challenge


@public.post("/webhooks/meta-leads", tags=["webhooks"])
async def receive_meta_leads(
    request: Request,
    c: Annotated[Container, Depends(container)],
    signature: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
) -> dict[str, int]:
    secret = c.settings.meta_leads_secret
    if secret is None or not secret.get_secret_value() or c.leads is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Meta lead webhooks are not configured.")
    body = await request.body()
    if not valid_signature(secret.get_secret_value().encode(), body, signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bad signature.")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The body is not JSON.") from None
    notices = parse_notices(payload)
    taken = 0
    for notice in notices:
        taken += len(await c.leads.receive_meta(notice, now=c.clock()))
    return {"notices": len(notices), "taken": taken}
