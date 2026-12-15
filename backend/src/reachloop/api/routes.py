"""The v1 REST API. The web app and, later, customers with workspace API keys use the same routes."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, status
from sqlalchemy import select

from reachloop.api.deps import (
    ADMIN,
    ALL_ROLES,
    MANAGE_CAMPAIGNS,
    RECORD_OPT_OUTS,
    Container,
    RequestContext,
    container,
    require,
)
from reachloop.api.schemas import (
    CallerIdIn,
    CallerIdOut,
    CampaignContactsOut,
    CampaignCreate,
    CampaignDetail,
    CampaignSummary,
    CampaignVersionOut,
    ContactImportCommit,
    ContactImportOut,
    ContactImportSummary,
    DraftUpdate,
    FieldOut,
    OptOutIn,
    OptOutOut,
    PlatformCallerIdOut,
    TemplateDetail,
    TemplateSummary,
    WhatsAppTemplateIn,
    WhatsAppTemplateOut,
    WorkspaceOut,
    WorkspaceUpdate,
)
from reachloop.db.models import CallerId, WhatsAppTemplateRecord, Workspace
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.campaigns.templates import TemplateNotFound
from reachloop.domain.languages import Language
from reachloop.services import workspaces
from reachloop.services.common import invalid, not_found
from reachloop.services.dial_facts import platform_number
from reachloop.services.opt_outs import record_opt_out

router = APIRouter(prefix="/v1")

Reader = Annotated[RequestContext, Depends(require(*ALL_ROLES))]
Manager = Annotated[RequestContext, Depends(require(*MANAGE_CAMPAIGNS))]
Admin = Annotated[RequestContext, Depends(require(*ADMIN))]
OptOutRecorder = Annotated[RequestContext, Depends(require(*RECORD_OPT_OUTS))]


# --- Templates -------------------------------------------------------------------------------


@router.get("/templates", response_model=list[TemplateSummary], tags=["templates"])
async def list_templates(_: Reader, c: Annotated[Container, Depends(container)]) -> list[dict[str, Any]]:
    return [t.meta.model_dump() for t in c.templates.latest()]


@router.get("/templates/{key}", response_model=TemplateDetail, tags=["templates"])
async def get_template(key: str, _: Reader, c: Annotated[Container, Depends(container)]) -> dict[str, Any]:
    try:
        template = c.templates.get(key)
    except TemplateNotFound as exc:
        raise not_found("Template") from exc
    return {**template.meta.model_dump(), "spec": template.spec.model_dump(mode="json")}


# --- Campaigns -------------------------------------------------------------------------------


@router.post(
    "/campaigns", response_model=CampaignDetail, status_code=status.HTTP_201_CREATED, tags=["campaigns"]
)
async def create_campaign(body: CampaignCreate, ctx: Manager):
    async with ctx.session() as session:
        campaign = await ctx.container.campaigns.create(
            session,
            ctx.actor,
            ctx.workspace_id,
            name=body.name,
            template_key=body.template_key,
            template_version=body.template_version,
        )
    return campaign


@router.get("/campaigns", response_model=list[CampaignSummary], tags=["campaigns"])
async def list_campaigns(ctx: Reader):
    async with ctx.session() as session:
        return await ctx.container.campaigns.list(session)


@router.get("/campaigns/{campaign_id}", response_model=CampaignDetail, tags=["campaigns"])
async def get_campaign(campaign_id: UUID, ctx: Reader):
    async with ctx.session() as session:
        return await ctx.container.campaigns.get(session, campaign_id)


@router.patch("/campaigns/{campaign_id}/draft", response_model=CampaignDetail, tags=["campaigns"])
async def update_campaign_draft(campaign_id: UUID, body: DraftUpdate, ctx: Manager):
    async with ctx.session() as session:
        campaign = await ctx.container.campaigns.update_draft(
            session, ctx.actor, ctx.workspace_id, campaign_id, revision=body.revision, changes=body.changes
        )
    return campaign


@router.post(
    "/campaigns/{campaign_id}/versions/{version}/publish",
    response_model=CampaignVersionOut,
    status_code=status.HTTP_201_CREATED,
    tags=["campaigns"],
    summary="Freeze the draft as an immutable version, after the readiness checks pass",
)
async def publish_campaign(campaign_id: UUID, version: int, ctx: Manager):
    async with ctx.session() as session:
        published = await ctx.container.campaigns.publish(
            session, ctx.actor, ctx.workspace_id, campaign_id, version=version
        )
    return published


@router.get(
    "/campaigns/{campaign_id}/versions/{version}", response_model=CampaignVersionOut, tags=["campaigns"]
)
async def get_campaign_version(campaign_id: UUID, version: int, ctx: Reader):
    async with ctx.session() as session:
        return await ctx.container.campaigns.get_version(session, campaign_id, version)


@router.get(
    "/campaigns/{campaign_id}/eligibility",
    tags=["campaigns"],
    summary="How many open contacts could be dialled right now, and why the rest cannot",
)
async def campaign_eligibility(campaign_id: UUID, ctx: Reader) -> dict[str, Any]:
    async with ctx.session() as session:
        return await ctx.container.campaigns.eligibility_preview(session, campaign_id, now=ctx.now())


# --- Contact imports -------------------------------------------------------------------------


def _import_out(record, spec: CampaignSpec | None = None) -> ContactImportOut:
    out = ContactImportOut.model_validate(record)
    if spec is not None:
        out.fields = [
            FieldOut(key=f.key, label=f.label, type=f.type.value, required=f.required)
            for f in spec.contact_fields
        ]
    return out


@router.post(
    "/contact-imports",
    response_model=ContactImportOut,
    status_code=status.HTTP_201_CREATED,
    tags=["contact imports"],
    summary="Upload a CSV or Excel list; returns the import id and a suggested column mapping",
)
async def upload_contact_import(
    ctx: Manager,
    file: Annotated[UploadFile, File(description="CSV or .xlsx")],
    campaign_id: Annotated[UUID, Form()],
):
    limit = ctx.container.settings.max_upload_bytes
    data = await file.read(limit + 1)
    async with ctx.session() as session:
        record, spec = await ctx.container.imports.upload(
            session,
            ctx.actor,
            ctx.workspace_id,
            campaign_id=campaign_id,
            filename=file.filename or "upload.csv",
            data=data,
        )
    return _import_out(record, spec)


@router.get(
    "/campaigns/{campaign_id}/contact-imports",
    response_model=CampaignContactsOut,
    tags=["contact imports"],
    summary="The campaign's uploads, newest first, and how many contacts they added together",
)
async def list_campaign_imports(campaign_id: UUID, ctx: Reader) -> CampaignContactsOut:
    async with ctx.session() as session:
        total, records = await ctx.container.imports.for_campaign(session, campaign_id)
    imports = []
    for record in records:
        report = record.report or {}
        imports.append(
            ContactImportSummary(
                id=record.id,
                filename=record.filename,
                status=record.status,
                row_count=record.row_count,
                created_at=record.created_at,
                committed_at=record.committed_at,
                added_to_campaign=report.get("added_to_campaign"),
                rejected=report.get("rejected"),
            )
        )
    return CampaignContactsOut(total_contacts=total, imports=imports)


@router.get("/contact-imports/{import_id}", response_model=ContactImportOut, tags=["contact imports"])
async def get_contact_import(import_id: UUID, ctx: Reader):
    async with ctx.session() as session:
        return _import_out(await ctx.container.imports.get(session, import_id))


@router.post(
    "/contact-imports/{import_id}/commit",
    response_model=ContactImportOut,
    tags=["contact imports"],
    summary="Confirm the column mapping and add the contacts to the campaign",
)
async def commit_contact_import(import_id: UUID, body: ContactImportCommit, ctx: Manager):
    async with ctx.session() as session:
        record = await ctx.container.imports.commit(
            session,
            ctx.actor,
            ctx.workspace_id,
            import_id,
            mapping=body.mapping,
            keep_unmapped=body.keep_unmapped_columns,
            stated_enquiry_date=body.stated_enquiry_date,
            now=ctx.now(),
        )
    return _import_out(record)


# --- Workspace -------------------------------------------------------------------------------


@router.get("/workspace", response_model=WorkspaceOut, tags=["workspace"])
async def get_workspace(ctx: Reader):
    async with ctx.session() as session:
        workspace = await session.get(Workspace, ctx.workspace_id)
        if workspace is None:
            raise not_found("Workspace")
        return workspace


@router.patch("/workspace", response_model=WorkspaceOut, tags=["workspace"])
async def update_workspace(body: WorkspaceUpdate, ctx: Admin):
    async with ctx.session() as session:
        workspace = await workspaces.update_workspace(
            session, ctx.actor, ctx.workspace_id, a2p_declaration_ref=body.a2p_declaration_ref
        )
    return workspace


@router.post(
    "/caller-ids", response_model=CallerIdOut, status_code=status.HTTP_201_CREATED, tags=["workspace"]
)
async def register_caller_id(body: CallerIdIn, ctx: Admin):
    async with ctx.session() as session:
        caller = await workspaces.register_caller_id(
            session,
            ctx.actor,
            ctx.workspace_id,
            number=body.number,
            series=body.series,
            trunk_ref=body.trunk_ref,
            declaration_ref=body.declaration_ref,
            declared_at=body.declared_at,
        )
    return caller


@router.get("/caller-ids", response_model=list[CallerIdOut], tags=["workspace"])
async def list_caller_ids(ctx: Reader):
    async with ctx.session() as session:
        return list(await session.scalars(select(CallerId).order_by(CallerId.created_at)))


@router.get(
    "/platform-caller-id",
    response_model=PlatformCallerIdOut,
    tags=["workspace"],
    summary="The platform's calling number, used by campaigns that attach no caller ID of their own",
)
async def get_platform_caller_id(ctx: Reader) -> PlatformCallerIdOut:
    settings = ctx.container.settings
    number = platform_number(settings)
    return PlatformCallerIdOut(
        number_e164=number.number_e164 if number else None,
        series=number.series if number else None,
        declared=bool(number and number.declared),
        any_series=bool(number and number.any_series),
        trunks_configured=settings.sarvam_calling_configured,
    )


@router.put(
    "/whatsapp-templates/{name}/{language}",
    response_model=WhatsAppTemplateOut,
    tags=["workspace"],
    summary="Record a WhatsApp template and its approval status at the provider",
)
async def put_whatsapp_template(name: str, language: str, body: WhatsAppTemplateIn, ctx: Admin):
    try:
        Language(language)
    except ValueError as exc:
        raise invalid("language_unknown", f"Unknown language {language!r}.") from exc
    async with ctx.session() as session:
        record = await workspaces.upsert_whatsapp_template(
            session,
            ctx.actor,
            ctx.workspace_id,
            name=name,
            language=language,
            category=body.category.value,
            status=body.status,
            provider_template_id=body.provider_template_id,
        )
    return record


@router.get("/whatsapp-templates", response_model=list[WhatsAppTemplateOut], tags=["workspace"])
async def list_whatsapp_templates(ctx: Reader):
    async with ctx.session() as session:
        return list(
            await session.scalars(select(WhatsAppTemplateRecord).order_by(WhatsAppTemplateRecord.name))
        )


# --- Opt-outs --------------------------------------------------------------------------------


@router.post(
    "/opt-outs",
    response_model=OptOutOut,
    tags=["opt-outs"],
    summary="Block a number on every channel; repeating the request is harmless",
    responses={
        201: {"description": "Opt-out recorded"},
        200: {"description": "Number was already opted out"},
    },
)
async def create_opt_out(body: OptOutIn, ctx: OptOutRecorder, response: Response) -> OptOutOut:
    settings = ctx.container.settings
    async with ctx.session() as session:
        opt_out, created = await record_opt_out(
            session,
            ctx.actor,
            ctx.workspace_id,
            phone=body.phone,
            source=body.source,
            reason=body.reason,
            hash_key=settings.phone_hash_key_bytes,
            default_region=settings.default_phone_region,
            now=ctx.now(),
        )
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return OptOutOut(
        id=opt_out.id, source=opt_out.source, created_at=opt_out.created_at or ctx.now(), created=created
    )
