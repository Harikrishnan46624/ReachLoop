"""v1 routes for the MVP loop: campaign runs, knowledge, visit slots, WhatsApp, credits and results."""

from __future__ import annotations

import hmac
import json
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import PlainTextResponse
from pydantic import SecretStr
from sqlalchemy import select

from reachloop.api.deps import (
    ADMIN,
    ALL_ROLES,
    MANAGE_CAMPAIGNS,
    Container,
    RequestContext,
    container,
    require,
)
from reachloop.api.mvp_schemas import (
    CampaignRunOut,
    CreditEntryOut,
    CreditsOut,
    FactSheetGenerate,
    FactSheetIn,
    KnowledgeDocumentOut,
    KnowledgeSetDetail,
    KnowledgeSetIn,
    KnowledgeSetOut,
    LibraryButtonOut,
    LibraryFlowOut,
    LibraryTemplateOut,
    PassageOut,
    RunAction,
    SearchIn,
    TemplateSyncOut,
    VisitBookingOut,
    VisitSlotIn,
    VisitSlotOut,
    VisitSlotUpdate,
    WhatsAppAccountIn,
    WhatsAppAccountOut,
    WhatsAppLibraryOut,
    WhatsAppNumberOut,
)
from reachloop.channels.library import message_library
from reachloop.channels.whatsapp import ChannelError
from reachloop.channels.whatsapp_cloud import valid_signature
from reachloop.config import Settings
from reachloop.db.models import (
    Campaign,
    CreditEntry,
    KnowledgeSet,
    VisitSlot,
    WhatsAppAccount,
    WhatsAppTemplateRecord,
    Workspace,
)
from reachloop.knowledge.fact_sheet import FactSheet
from reachloop.services import admissions, analytics, billing
from reachloop.services.calls import masked_from_last4
from reachloop.services.common import audit, conflict, invalid, not_found
from reachloop.services.conversations import WHAT_HAPPENS, WhatsAppProfile, load_profile, save_profile
from reachloop.services.knowledge import FactSheetFailed
from reachloop.services.usage import CostOwner
from reachloop.services.whatsapp_accounts import (
    active_account,
    connect_account,
    disconnect_account,
    own_credentials,
)
from reachloop.services.whatsapp_templates import apply_template_sync

router = APIRouter(prefix="/v1")

Reader = Annotated[RequestContext, Depends(require(*ALL_ROLES))]
Manager = Annotated[RequestContext, Depends(require(*MANAGE_CAMPAIGNS))]
Admin = Annotated[RequestContext, Depends(require(*ADMIN))]


# --- Campaign runs ----------------------------------------------------------------------------


@router.post(
    "/campaigns/{campaign_id}/runs",
    response_model=CampaignRunOut,
    status_code=status.HTTP_201_CREATED,
    tags=["campaign runs"],
    summary="Start calling. This is the approval step: it is audited with the caller's identity",
)
async def start_run(campaign_id: UUID, ctx: Manager):
    async with ctx.session() as session:
        return await ctx.container.runs.start(
            session, ctx.actor, ctx.workspace_id, campaign_id, now=ctx.now()
        )


@router.get("/campaigns/{campaign_id}/runs", response_model=list[CampaignRunOut], tags=["campaign runs"])
async def list_runs(campaign_id: UUID, ctx: Reader):
    async with ctx.session() as session:
        return await ctx.container.runs.runs(session, campaign_id)


@router.post(
    "/campaigns/{campaign_id}/runs/current/{action}",
    response_model=CampaignRunOut,
    tags=["campaign runs"],
    summary="Pause, resume or stop the campaign's run. Calls in progress finish normally",
)
async def change_run(
    campaign_id: UUID,
    action: Literal["pause", "resume", "stop"],
    ctx: Manager,
    body: RunAction | None = None,
):
    runs, now = ctx.container.runs, ctx.now()
    async with ctx.session() as session:
        if action == "pause":
            reason = body.reason if body else "paused_by_user"
            return await runs.pause(session, ctx.actor, ctx.workspace_id, campaign_id, reason=reason, now=now)
        if action == "resume":
            return await runs.resume(session, ctx.actor, ctx.workspace_id, campaign_id, now=now)
        return await runs.stop(session, ctx.actor, ctx.workspace_id, campaign_id, now=now)


# --- Results ----------------------------------------------------------------------------------


@router.get(
    "/campaigns/{campaign_id}/analytics",
    tags=["results"],
    summary="The funnel from contacts to booked visits, outcomes, messages and spend",
)
async def campaign_analytics(campaign_id: UUID, ctx: Reader) -> dict[str, Any]:
    async with ctx.session() as session:
        return await analytics.campaign_funnel(session, campaign_id, ctx.now())


@router.get(
    "/campaigns/{campaign_id}/export.csv",
    tags=["results"],
    summary="One row per contact with status, outcome and visit; numbers masked. Audited",
    response_class=PlainTextResponse,
)
async def export_campaign(campaign_id: UUID, ctx: Manager) -> Response:
    async with ctx.session() as session:
        body, rows = await analytics.export_csv(session, campaign_id)
        audit(
            session,
            ctx.workspace_id,
            ctx.actor,
            "campaign.exported",
            target_type="campaign",
            target_id=campaign_id,
            data={"rows": rows},
        )
    return Response(
        content=body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="campaign-{campaign_id}.csv"'},
    )


# --- Knowledge --------------------------------------------------------------------------------


async def _detail(ctx: RequestContext, set_id: UUID) -> KnowledgeSetDetail:
    async with ctx.session() as session:
        knowledge = await ctx.container.knowledge.get_set(session, set_id)
        documents = await ctx.container.knowledge.documents(session, set_id)
        detail = KnowledgeSetDetail.model_validate(knowledge)
        detail.documents = [KnowledgeDocumentOut.model_validate(d) for d in documents]
    return detail


@router.post(
    "/knowledge-sets",
    response_model=KnowledgeSetOut,
    status_code=status.HTTP_201_CREATED,
    tags=["knowledge"],
)
async def create_knowledge_set(body: KnowledgeSetIn, ctx: Manager):
    async with ctx.session() as session:
        return await ctx.container.knowledge.create_set(session, ctx.actor, ctx.workspace_id, name=body.name)


@router.get("/knowledge-sets", response_model=list[KnowledgeSetOut], tags=["knowledge"])
async def list_knowledge_sets(ctx: Reader):
    async with ctx.session() as session:
        return await ctx.container.knowledge.list_sets(session)


@router.get("/knowledge-sets/{set_id}", response_model=KnowledgeSetDetail, tags=["knowledge"])
async def get_knowledge_set(set_id: UUID, ctx: Reader):
    return await _detail(ctx, set_id)


@router.post(
    "/knowledge-sets/{set_id}/documents",
    response_model=KnowledgeDocumentOut,
    status_code=status.HTTP_201_CREATED,
    tags=["knowledge"],
    summary="Upload a PDF, Word, Excel, CSV, text or Markdown document to a draft set",
)
async def upload_knowledge_document(
    set_id: UUID,
    ctx: Manager,
    file: Annotated[UploadFile, File(description="PDF, DOCX, XLSX, CSV, TXT or MD")],
):
    service = ctx.container.knowledge
    data = await file.read(ctx.container.settings.max_upload_bytes + 1)
    # Parsing and embedding take seconds; no transaction is open while they run.
    prepared = await service.prepare_document(file.filename or "document.txt", file.content_type, data)
    async with ctx.session() as session:
        return await service.store_document(session, ctx.actor, ctx.workspace_id, set_id, prepared)


@router.delete(
    "/knowledge-sets/{set_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["knowledge"],
)
async def delete_knowledge_document(set_id: UUID, document_id: UUID, ctx: Manager) -> Response:
    async with ctx.session() as session:
        await ctx.container.knowledge.remove_document(
            session, ctx.actor, ctx.workspace_id, set_id, document_id
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/knowledge-sets/{set_id}/fact-sheet/generate",
    response_model=KnowledgeSetDetail,
    tags=["knowledge"],
    summary="Draft the fact sheet from the documents. Facts with figures not in their source are dropped",
)
async def generate_fact_sheet(set_id: UUID, body: FactSheetGenerate, ctx: Manager):
    service = ctx.container.knowledge
    async with ctx.session() as session:
        knowledge = await service.get_set(session, set_id)
        if knowledge.status != "draft":
            raise conflict(
                "knowledge_not_draft", "Only a draft knowledge set can be changed; revise it first."
            )
        passages = await service.source_passages(session, set_id)
    if not passages:
        raise invalid("no_documents", "Upload documents before generating the fact sheet.")
    try:
        extraction = await service.extract_fact_sheet(
            ctx.workspace_id, set_id, body.institution_name, passages
        )
    except FactSheetFailed as exc:
        if exc.calls:
            async with ctx.session() as session:
                service.record_model_calls(session, ctx.workspace_id, set_id, exc.calls)
        raise
    async with ctx.session() as session:
        await service.store_extraction(session, ctx.actor, ctx.workspace_id, set_id, extraction)
    return await _detail(ctx, set_id)


@router.put(
    "/knowledge-sets/{set_id}/fact-sheet",
    response_model=KnowledgeSetDetail,
    tags=["knowledge"],
    summary="Replace the facts after a person has checked and edited them",
)
async def update_fact_sheet(set_id: UUID, body: FactSheetIn, ctx: Manager):
    async with ctx.session() as session:
        await ctx.container.knowledge.update_fact_sheet(
            session, ctx.actor, ctx.workspace_id, set_id, FactSheet(facts=body.facts)
        )
    return await _detail(ctx, set_id)


@router.post(
    "/knowledge-sets/{set_id}/approve",
    response_model=KnowledgeSetDetail,
    tags=["knowledge"],
    summary="Approve the fact sheet. Calls use only approved knowledge; the approval is audited",
)
async def approve_knowledge_set(set_id: UUID, ctx: Manager):
    async with ctx.session() as session:
        await ctx.container.knowledge.approve(session, ctx.actor, ctx.workspace_id, set_id, now=ctx.now())
    return await _detail(ctx, set_id)


@router.post(
    "/knowledge-sets/{set_id}/revise",
    response_model=KnowledgeSetOut,
    status_code=status.HTTP_201_CREATED,
    tags=["knowledge"],
    summary="Start a new draft version from an approved set",
)
async def revise_knowledge_set(set_id: UUID, ctx: Manager):
    async with ctx.session() as session:
        return await ctx.container.knowledge.revise(session, ctx.actor, ctx.workspace_id, set_id)


@router.post(
    "/knowledge-sets/{set_id}/search",
    response_model=list[PassageOut],
    tags=["knowledge"],
    summary="The passages the agent's lookup tool would get for a question",
)
async def search_knowledge_set(set_id: UUID, body: SearchIn, ctx: Reader):
    async with ctx.session() as session:
        if await session.get(KnowledgeSet, set_id) is None:
            raise not_found("Knowledge set")
        passages = await ctx.container.knowledge.search(session, set_id, body.query)
        await ctx.container.knowledge.record_query_embedding(
            session,
            CostOwner.knowledge_set(ctx.workspace_id, set_id),
            set_id,
            body.query,
            kind="embedding:knowledge_search",
        )
    return [PassageOut(**vars(p)) for p in passages]


# --- Visit slots ------------------------------------------------------------------------------


@router.post(
    "/visit-slots", response_model=VisitSlotOut, status_code=status.HTTP_201_CREATED, tags=["visits"]
)
async def create_visit_slot(body: VisitSlotIn, ctx: Manager):
    async with ctx.session() as session:
        # Row-level security hides other workspaces' campaigns, so theirs are "not found" too.
        if body.campaign_id is not None and await session.get(Campaign, body.campaign_id) is None:
            raise not_found("Campaign")
        slot = VisitSlot(workspace_id=ctx.workspace_id, **body.model_dump())
        session.add(slot)
        await session.flush()
        await session.refresh(slot)
        return slot


@router.get("/visit-slots", response_model=list[VisitSlotOut], tags=["visits"])
async def list_visit_slots(
    ctx: Reader,
    starts_after: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
):
    async with ctx.session() as session:
        query = select(VisitSlot).order_by(VisitSlot.starts_at).limit(limit)
        if starts_after is not None:
            query = query.where(VisitSlot.starts_at >= starts_after)
        return list(await session.scalars(query))


@router.patch("/visit-slots/{slot_id}", response_model=VisitSlotOut, tags=["visits"])
async def update_visit_slot(slot_id: UUID, body: VisitSlotUpdate, ctx: Manager):
    async with ctx.session() as session:
        slot = await session.scalar(select(VisitSlot).where(VisitSlot.id == slot_id).with_for_update())
        if slot is None:
            raise not_found("Visit slot")
        if body.capacity is not None:
            if body.capacity < slot.booked:
                raise conflict("capacity_below_bookings", f"{slot.booked} places are already booked.")
            slot.capacity = body.capacity
        if body.status is not None:
            slot.status = body.status
        await session.flush()
        await session.refresh(slot)
        return slot


@router.get(
    "/visit-bookings",
    response_model=list[VisitBookingOut],
    tags=["visits"],
    summary="Visit bookings, latest visit first, with the visit's time and the family",
)
async def list_visit_bookings(
    ctx: Reader,
    campaign_id: Annotated[UUID | None, Query()] = None,
    unmarked: Annotated[
        bool, Query(description="Only visits over a day past whose attendance is not marked yet")
    ] = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[VisitBookingOut]:
    async with ctx.session() as session:
        rows = await admissions.list_bookings(
            session, campaign_id=campaign_id, unmarked=unmarked, now=ctx.now(), limit=limit
        )
    return [
        VisitBookingOut.model_validate(booking).model_copy(
            update={
                "slot_label": slot.label,
                "starts_at": slot.starts_at,
                "ends_at": slot.ends_at,
                "contact_name": contact.name,
                "phone_masked": masked_from_last4(contact.phone_last4),
            }
        )
        for booking, slot, contact in rows
    ]


# --- WhatsApp ---------------------------------------------------------------------------------
# A workspace sends from the WhatsApp Business number it connected, or, without one, from the
# platform's number set in the server's settings. Connecting is optional and can be undone.


def _is_set(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value().strip())


def _number_out(settings: Settings, account: WhatsAppAccount | None) -> WhatsAppNumberOut:
    webhooks = _is_set(settings.whatsapp_app_secret) and _is_set(settings.whatsapp_verify_token)
    if account is not None:
        return WhatsAppNumberOut(
            source="own",
            display_number=account.display_number,
            sending=settings.whatsapp_mode == "cloud_api",
            receiving_replies=webhooks,
            platform_display_number=settings.whatsapp_display_number,
            own_account=WhatsAppAccountOut.model_validate(account),
        )
    return WhatsAppNumberOut(
        source="platform",
        display_number=settings.whatsapp_display_number,
        sending=settings.whatsapp_mode == "cloud_api",
        receiving_replies=webhooks and bool(settings.whatsapp_phone_number_id),
        platform_display_number=settings.whatsapp_display_number,
        own_account=None,
    )


@router.get(
    "/whatsapp-number",
    response_model=WhatsAppNumberOut,
    tags=["whatsapp"],
    summary="The number follow-ups go out from: the workspace's own, or the platform's",
)
async def get_whatsapp_number(ctx: Reader) -> WhatsAppNumberOut:
    async with ctx.session() as session:
        return _number_out(ctx.container.settings, await active_account(session))


@router.put(
    "/whatsapp-account",
    response_model=WhatsAppNumberOut,
    tags=["whatsapp"],
    summary="Send from the workspace's own WhatsApp Business number instead of the platform's",
)
async def put_whatsapp_account(body: WhatsAppAccountIn, ctx: Admin) -> WhatsAppNumberOut:
    async with ctx.session() as session:
        account = await connect_account(
            session,
            ctx.container.keyring,
            ctx.actor,
            ctx.workspace_id,
            phone_number_id=body.phone_number_id,
            waba_id=body.waba_id,
            display_number=body.display_number.strip(),
            access_token=body.access_token.strip(),
            platform_number_id=ctx.container.settings.whatsapp_phone_number_id,
        )
        await session.refresh(account)
        return _number_out(ctx.container.settings, account)


@router.delete(
    "/whatsapp-account",
    response_model=WhatsAppNumberOut,
    tags=["whatsapp"],
    summary="Disconnect the workspace's own number and go back to the platform's",
)
async def delete_whatsapp_account(ctx: Admin) -> WhatsAppNumberOut:
    async with ctx.session() as session:
        await disconnect_account(session, ctx.actor, ctx.workspace_id)
    return _number_out(ctx.container.settings, None)


@router.post(
    "/whatsapp-templates/sync",
    response_model=TemplateSyncOut,
    tags=["whatsapp"],
    summary="Fetch template approval status and variables from the business account of the number in use",
)
async def sync_whatsapp_templates(ctx: Admin):
    cloud = ctx.container.whatsapp_cloud
    if cloud is None:
        raise conflict(
            "whatsapp_not_configured",
            "Template sync is not set up on the platform yet: it needs REACHLOOP_WHATSAPP_MODE=cloud_api.",
        )
    async with ctx.session() as session:
        own = await own_credentials(session, ctx.container.keyring, ctx.workspace_id)
    if own is not None:
        waba_id, credentials = own[0].waba_id, own[1]
    else:
        waba_id, credentials = ctx.container.settings.whatsapp_business_account_id or "", None
        if not waba_id:
            raise conflict(
                "whatsapp_not_configured",
                "Template sync for the platform's number needs REACHLOOP_WHATSAPP_BUSINESS_ACCOUNT_ID.",
            )
    try:
        templates = await cloud.list_templates(waba_id, credentials)
    except ChannelError as exc:
        raise conflict("template_sync_failed", f"The provider refused the request ({exc.code}).") from exc
    async with ctx.session() as session:
        counts = await apply_template_sync(session, ctx.actor, ctx.workspace_id, templates)
    return TemplateSyncOut(added=counts.added, updated=counts.updated, skipped=counts.skipped)


@router.get(
    "/whatsapp-library",
    response_model=WhatsAppLibraryOut,
    tags=["whatsapp"],
    summary="Ready-made templates with their buttons, a preview and this workspace's approval status",
)
async def get_whatsapp_library(ctx: Reader) -> WhatsAppLibraryOut:
    library = message_library()
    async with ctx.session() as session:
        name = await session.scalar(select(Workspace.name).where(Workspace.id == ctx.workspace_id))
        statuses = {
            (r.name, r.language): r.status for r in await session.scalars(select(WhatsAppTemplateRecord))
        }
    samples = {**library.samples, "institution_name": name or library.samples["institution_name"]}
    templates = [
        LibraryTemplateOut(
            name=t.name,
            category=t.category.value,
            language=t.language.value,
            purpose=t.purpose,
            header=t.header,
            body=t.body,
            footer=t.footer,
            preview=t.render(samples),
            variables=t.variables,
            buttons=[
                LibraryButtonOut(text=b.text, action=b.payload, does=WHAT_HAPPENS.get(b.payload, ""))
                for b in t.buttons
            ],
            status=statuses.get((t.name, t.language.value)),
        )
        for t in library.templates
    ]
    return WhatsAppLibraryOut(
        templates=templates,
        flows=[LibraryFlowOut(name=f.name, purpose=f.purpose) for f in library.flows],
        flows_enabled=ctx.container.settings.whatsapp_flows,
    )


@router.get(
    "/whatsapp-profile",
    response_model=WhatsAppProfile,
    tags=["whatsapp"],
    summary="The website, brochure and campus location that WhatsApp replies share",
)
async def get_whatsapp_profile(ctx: Reader) -> WhatsAppProfile:
    async with ctx.session() as session:
        return await load_profile(session, ctx.workspace_id)


@router.put(
    "/whatsapp-profile",
    response_model=WhatsAppProfile,
    tags=["whatsapp"],
    summary="Set the website, brochure and campus location that WhatsApp replies share",
)
async def put_whatsapp_profile(body: WhatsAppProfile, ctx: Admin) -> WhatsAppProfile:
    async with ctx.session() as session:
        return await save_profile(session, ctx.actor, ctx.workspace_id, body)


@router.get("/webhooks/whatsapp", tags=["webhooks"], response_class=PlainTextResponse)
async def verify_whatsapp_webhook(
    c: Annotated[Container, Depends(container)],
    mode: Annotated[str, Query(alias="hub.mode")] = "",
    token: Annotated[str, Query(alias="hub.verify_token")] = "",
    challenge: Annotated[str, Query(alias="hub.challenge", max_length=200)] = "",
) -> str:
    expected = c.settings.whatsapp_verify_token
    wanted = expected.get_secret_value().encode() if expected is not None else b""
    if not wanted or mode != "subscribe" or not hmac.compare_digest(token.encode(), wanted):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Verification failed.")
    return challenge


@router.post("/webhooks/whatsapp", tags=["webhooks"])
async def receive_whatsapp_webhook(
    request: Request,
    c: Annotated[Container, Depends(container)],
    signature: Annotated[str | None, Header(alias="X-Hub-Signature-256")] = None,
) -> dict[str, int]:
    secret = c.settings.whatsapp_app_secret
    if secret is None or not secret.get_secret_value():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "WhatsApp webhooks are not configured.")
    body = await request.body()
    if not valid_signature(secret.get_secret_value().encode(), body, signature):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bad signature.")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The body is not JSON.") from None
    if not isinstance(payload, dict):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The body is not a JSON object.")
    counts = await c.inbox.handle(payload, platform_number=c.settings.whatsapp_phone_number_id, now=c.clock())
    return {
        "stored": counts.stored,
        "duplicates": counts.duplicates,
        "unknown_number": counts.unknown_number,
        "unrouted": counts.unrouted,
    }


# --- Credits ----------------------------------------------------------------------------------


@router.get(
    "/credits",
    response_model=CreditsOut,
    tags=["credits"],
    summary="Prepaid balance, the per-minute rate and recent ledger entries",
)
async def get_credits(ctx: Reader, limit: Annotated[int, Query(ge=1, le=200)] = 50) -> CreditsOut:
    async with ctx.session() as session:
        entries = await session.scalars(
            select(CreditEntry).order_by(CreditEntry.created_at.desc()).limit(limit)
        )
        return CreditsOut(
            balance_inr=(await billing.balance(session, ctx.workspace_id)).quantize(billing.PAISA),
            voice_rate_inr_per_minute=await billing.voice_rate(session, ctx.workspace_id),
            recent=[CreditEntryOut.model_validate(e) for e in entries],
        )
