"""The platform admin's routes (/v1/platform): every workspace, money, keys, switches and health.

Only a platform key (rlp_...) opens these, and a platform key opens nothing else. A change to a
workspace is written with that workspace's id set, and logged both here and in its own log. Keys
are shown once, in the response that creates them.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from reachloop import __version__
from reachloop.api.deps import PlatformContext, authenticate_platform
from reachloop.db.models import (
    ROLES,
    ApiKey,
    AuditEvent,
    CreditEntry,
    PlatformAdmin,
    PlatformAuditEvent,
    Workspace,
)
from reachloop.observability import tracing
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services import platform
from reachloop.services.billing import PAISA
from reachloop.services.common import invalid
from reachloop.services.workspaces import create_workspace

router = APIRouter(prefix="/v1/platform", tags=["platform"])

Platform = Annotated[PlatformContext, Depends(authenticate_platform)]

# The words a reason must at least have, so the logs say something useful.
REASON = Field(min_length=10, max_length=500)


def _inr(value: Decimal) -> str:
    return str(Decimal(value).quantize(PAISA))


# --- Who is signed in -------------------------------------------------------------------------


class MeOut(BaseModel):
    id: UUID
    name: str


@router.get("/me", response_model=MeOut, summary="The signed-in platform admin")
async def me(ctx: Platform) -> MeOut:
    return MeOut(id=ctx.operator.id, name=ctx.operator.name)


# --- Workspaces -------------------------------------------------------------------------------


class WorkspaceSummary(BaseModel):
    id: UUID
    name: str
    plan: str
    created_at: datetime
    status: str = Field(description="active or suspended")
    suspended_reason: str | None
    suspended_at: datetime | None
    balance_inr: str
    spend_30d_inr: str = Field(description="Credit charged in the last 30 days.")
    cost_30d_inr: str = Field(description="What serving it cost the platform in the last 30 days.")
    contacts: int
    campaigns: int
    running_campaigns: int
    calls_30d: int
    last_call_at: datetime | None


def _summary(row: platform.WorkspaceRow) -> WorkspaceSummary:
    return WorkspaceSummary(
        id=row.id,
        name=row.name,
        plan=row.plan,
        created_at=row.created_at,
        status="suspended" if row.suspended else "active",
        suspended_reason=row.suspended_reason,
        suspended_at=row.suspended_at,
        balance_inr=_inr(row.balance_inr),
        spend_30d_inr=_inr(row.spend_inr),
        cost_30d_inr=_inr(row.cost_inr),
        contacts=row.contacts,
        campaigns=row.campaigns,
        running_campaigns=row.running_campaigns,
        calls_30d=row.calls,
        last_call_at=row.last_call_at,
    )


@router.get("/workspaces", response_model=list[WorkspaceSummary], summary="Every workspace, with its figures")
async def list_workspaces(ctx: Platform) -> list[WorkspaceSummary]:
    async with ctx.session() as session:
        rows = await platform.workspace_rows(session, now=ctx.now())
    return [_summary(r) for r in rows]


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    plan: str = Field("pilot", max_length=40)
    regulated_entity: bool = False
    a2p_declaration_ref: str | None = Field(None, max_length=200)
    owner_key_name: str = Field("owner", min_length=1, max_length=100)
    opening_credit_inr: Decimal | None = Field(None, gt=0, le=Decimal("10000000"))
    opening_credit_ref: str | None = Field(None, min_length=1, max_length=100)

    @field_validator("plan")
    @classmethod
    def _plan(cls, value: str) -> str:
        if value not in platform.PLANS:
            raise ValueError(f"The plan must be one of {', '.join(platform.PLANS)}.")
        return value


class WorkspaceCreated(BaseModel):
    workspace: WorkspaceSummary
    owner_key: str = Field(description="The owner's API key. Shown once: hand it to the school securely.")


@router.post(
    "/workspaces",
    response_model=WorkspaceCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Create a workspace and its owner key",
)
async def create(body: WorkspaceIn, ctx: Platform) -> WorkspaceCreated:
    if (body.opening_credit_inr is None) != (body.opening_credit_ref is None):
        raise invalid(
            "credit_ref_required", "Opening credit needs both an amount and its invoice or payment reference."
        )
    settings = ctx.container.settings
    async with ctx.session() as session:
        workspace = await create_workspace(
            session,
            LocalKeyWrapper(settings.master_key_bytes),
            name=body.name,
            regulated_entity=body.regulated_entity,
            a2p_declaration_ref=body.a2p_declaration_ref,
        )
        workspace.plan = body.plan
        platform.record(
            session,
            ctx.operator,
            "workspace_created",
            workspace_id=workspace.id,
            target_type="workspace",
            target_id=workspace.id,
            data={"name": body.name, "plan": body.plan},
        )
        key, _ = await platform.issue_console_key(
            session, ctx.operator, workspace.id, name=body.owner_key_name, role="owner"
        )
        if body.opening_credit_inr is not None and body.opening_credit_ref is not None:
            await platform.adjust_credit(
                session,
                ctx.operator,
                workspace.id,
                amount=body.opening_credit_inr,
                ref=body.opening_credit_ref,
                note="Opening credit",
            )
        await session.flush()
        rows = await platform.workspace_rows(session, now=ctx.now(), workspace_id=workspace.id)
    return WorkspaceCreated(workspace=_summary(rows[0]), owner_key=key)


class KeyOut(BaseModel):
    id: UUID
    name: str
    kind: str = Field(description="console or data")
    role: str
    prefix: str
    status: str = Field(description="active, expired or revoked")
    support: bool = Field(description="A platform admin's support key.")
    purpose: str | None
    scopes: list[str]
    created_by: str | None
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


def _key_out(key: ApiKey, now: datetime) -> KeyOut:
    return KeyOut(
        id=key.id,
        name=key.name,
        kind=key.kind,
        role=key.role,
        prefix=f"{'rld' if key.kind == 'data' else 'rl'}_{key.key_prefix}",
        status=platform.key_status(key, now),
        support=key.platform_admin_id is not None,
        purpose=key.purpose,
        scopes=list(key.scopes or []),
        created_by=key.created_by,
        created_at=key.created_at,
        expires_at=key.expires_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
    )


class CreditEntryOut(BaseModel):
    id: UUID
    delta_inr: str
    reason: str
    ref: str | None
    created_at: datetime


def _entry_out(entry: CreditEntry) -> CreditEntryOut:
    return CreditEntryOut(
        id=entry.id,
        delta_inr=_inr(entry.delta_inr),
        reason=entry.reason,
        ref=entry.ref,
        created_at=entry.created_at,
    )


class WorkspaceLogEntry(BaseModel):
    id: int
    actor_type: str
    actor_id: str
    action: str
    target_type: str | None
    reason: str | None
    created_at: datetime


def _log_out(event: AuditEvent) -> WorkspaceLogEntry:
    return WorkspaceLogEntry(
        id=event.id,
        actor_type=event.actor_type,
        actor_id=event.actor_id,
        action=event.action,
        target_type=event.target_type,
        reason=event.reason,
        created_at=event.created_at,
    )


class WorkspaceDetail(WorkspaceSummary):
    regulated_entity: bool
    a2p_declaration_ref: str | None
    timezone: str
    voice_rate_inr_per_minute: str
    keys: list[KeyOut]
    credit_entries: list[CreditEntryOut]
    log: list[WorkspaceLogEntry] = Field(description="The workspace's own log, newest first.")


async def _detail(ctx: PlatformContext, workspace_id: UUID) -> WorkspaceDetail:
    now = ctx.now()
    async with ctx.session(workspace_id) as session:
        workspace = await platform.get_workspace(session, workspace_id)
        rows = await platform.workspace_rows(session, now=now, workspace_id=workspace_id)
        keys = await platform.workspace_keys(session, workspace_id)
        entries = await platform.ledger(session, workspace_id)
        log = await platform.workspace_log(session, workspace_id)
    return WorkspaceDetail(
        **_summary(rows[0]).model_dump(),
        regulated_entity=workspace.regulated_entity,
        a2p_declaration_ref=workspace.a2p_declaration_ref,
        timezone=workspace.timezone,
        voice_rate_inr_per_minute=str(platform.voice_rate_of(workspace)),
        keys=[_key_out(k, now) for k in keys],
        credit_entries=[_entry_out(e) for e in entries],
        log=[_log_out(e) for e in log],
    )


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceDetail, summary="One workspace in full")
async def workspace_detail(workspace_id: UUID, ctx: Platform) -> WorkspaceDetail:
    return await _detail(ctx, workspace_id)


class WorkspacePatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=200)
    plan: str | None = Field(None, max_length=40)
    regulated_entity: bool | None = None
    a2p_declaration_ref: str | None = Field(None, max_length=200)
    voice_rate_inr_per_minute: Decimal | None = Field(None, ge=0, le=100)


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceDetail, summary="Change a workspace")
async def patch_workspace(workspace_id: UUID, body: WorkspacePatch, ctx: Platform) -> WorkspaceDetail:
    changes: dict[str, Any] = body.model_dump(exclude_unset=True)
    for required in ("name", "plan", "regulated_entity", "voice_rate_inr_per_minute"):
        if required in changes and changes[required] is None:
            changes.pop(required)
    async with ctx.session(workspace_id) as session:
        await platform.update_workspace(session, ctx.operator, workspace_id, changes=changes)
    return await _detail(ctx, workspace_id)


class ReasonIn(BaseModel):
    reason: str = REASON


class OptionalReasonIn(BaseModel):
    reason: str | None = Field(None, max_length=500)


@router.post(
    "/workspaces/{workspace_id}/suspend",
    response_model=WorkspaceDetail,
    summary="Suspend: its keys stop working and nothing is dialled or sent for it",
)
async def suspend(workspace_id: UUID, body: ReasonIn, ctx: Platform) -> WorkspaceDetail:
    async with ctx.session(workspace_id) as session:
        await platform.suspend(session, ctx.operator, workspace_id, reason=body.reason)
    return await _detail(ctx, workspace_id)


@router.post(
    "/workspaces/{workspace_id}/reactivate", response_model=WorkspaceDetail, summary="Lift a suspension"
)
async def reactivate(workspace_id: UUID, body: OptionalReasonIn, ctx: Platform) -> WorkspaceDetail:
    async with ctx.session(workspace_id) as session:
        await platform.reactivate(session, ctx.operator, workspace_id, reason=body.reason)
    return await _detail(ctx, workspace_id)


# --- Money ------------------------------------------------------------------------------------


class CreditIn(BaseModel):
    amount_inr: Decimal = Field(
        description="Positive to add credit after a payment; negative to correct a mistake.",
        ge=Decimal("-10000000"),
        le=Decimal("10000000"),
        decimal_places=2,
    )
    ref: str = Field(min_length=1, max_length=100, description="The invoice, payment or ticket number.")
    note: str | None = Field(None, max_length=500)


class CreditOut(BaseModel):
    entry: CreditEntryOut
    balance_inr: str


@router.post(
    "/workspaces/{workspace_id}/credits",
    response_model=CreditOut,
    status_code=status.HTTP_201_CREATED,
    summary="Add or correct credit",
)
async def adjust_credit(workspace_id: UUID, body: CreditIn, ctx: Platform) -> CreditOut:
    if body.amount_inr < 0 and not body.note:
        raise invalid("note_required", "Say why you are taking credit away.")
    async with ctx.session(workspace_id) as session:
        entry, total = await platform.adjust_credit(
            session, ctx.operator, workspace_id, amount=body.amount_inr, ref=body.ref, note=body.note
        )
    return CreditOut(entry=_entry_out(entry), balance_inr=_inr(total))


# --- Keys and support access ------------------------------------------------------------------


class ConsoleKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: str

    @field_validator("role")
    @classmethod
    def _role(cls, value: str) -> str:
        if value not in ROLES:
            raise ValueError(f"The role must be one of {', '.join(ROLES)}.")
        return value


class KeyCreated(KeyOut):
    key: str = Field(description="The full key. Shown once.")


@router.post(
    "/workspaces/{workspace_id}/keys",
    response_model=KeyCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Issue a console key for a workspace",
)
async def issue_key(workspace_id: UUID, body: ConsoleKeyIn, ctx: Platform) -> KeyCreated:
    async with ctx.session(workspace_id) as session:
        full, key = await platform.issue_console_key(
            session, ctx.operator, workspace_id, name=body.name, role=body.role
        )
    return KeyCreated(**_key_out(key, ctx.now()).model_dump(), key=full)


@router.post(
    "/workspaces/{workspace_id}/keys/{key_id}/revoke",
    response_model=KeyOut,
    summary="Revoke any key of a workspace, console or data",
)
async def revoke_key(workspace_id: UUID, key_id: UUID, body: OptionalReasonIn, ctx: Platform) -> KeyOut:
    async with ctx.session(workspace_id) as session:
        key = await platform.revoke_key(
            session, ctx.operator, workspace_id, key_id, reason=body.reason, now=ctx.now()
        )
    return _key_out(key, ctx.now())


class SupportAccessIn(BaseModel):
    reason: str = REASON
    minutes: int = Field(platform.SUPPORT_MINUTES_DEFAULT, ge=5, le=platform.SUPPORT_MINUTES_MAX)


class SupportAccessOut(BaseModel):
    key_id: UUID
    key: str = Field(description="An owner key of the workspace, for this session only.")
    workspace_id: UUID
    workspace_name: str
    expires_at: datetime


@router.post(
    "/workspaces/{workspace_id}/access",
    response_model=SupportAccessOut,
    status_code=status.HTTP_201_CREATED,
    summary="Open a workspace as its owner for a limited time; recorded in its own log",
)
async def open_access(workspace_id: UUID, body: SupportAccessIn, ctx: Platform) -> SupportAccessOut:
    async with ctx.session(workspace_id) as session:
        workspace = await platform.get_workspace(session, workspace_id)
        full, key = await platform.open_support_access(
            session, ctx.operator, workspace_id, reason=body.reason, minutes=body.minutes, now=ctx.now()
        )
    assert key.expires_at is not None
    return SupportAccessOut(
        key_id=key.id,
        key=full,
        workspace_id=workspace_id,
        workspace_name=workspace.name,
        expires_at=key.expires_at,
    )


# --- Platform-wide switches and health --------------------------------------------------------


class ControlsOut(BaseModel):
    calls_paused: bool
    whatsapp_paused: bool
    reason: str | None
    updated_at: datetime
    updated_by: str | None


class ControlsIn(BaseModel):
    calls_paused: bool
    whatsapp_paused: bool
    reason: str | None = Field(None, max_length=300)


def _controls_out(row: Any) -> ControlsOut:
    return ControlsOut(
        calls_paused=row.calls_paused,
        whatsapp_paused=row.whatsapp_paused,
        reason=row.reason,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )


@router.get("/controls", response_model=ControlsOut, summary="The platform-wide switches")
async def get_controls(ctx: Platform) -> ControlsOut:
    async with ctx.session() as session:
        return _controls_out(await platform.controls(session))


@router.put(
    "/controls",
    response_model=ControlsOut,
    summary="Pause or resume all outbound calls and/or all WhatsApp sends",
)
async def put_controls(body: ControlsIn, ctx: Platform) -> ControlsOut:
    async with ctx.session() as session:
        row = await platform.set_controls(
            session,
            ctx.operator,
            calls_paused=body.calls_paused,
            whatsapp_paused=body.whatsapp_paused,
            reason=body.reason,
            now=ctx.now(),
        )
        return _controls_out(row)


class TracingOut(BaseModel):
    """Language-model tracing to Langfuse: what the environment allows and the admin's switch."""

    enabled_in_env: bool = Field(description="REACHLOOP_LANGFUSE_ENABLED in the servers' environment.")
    configured: bool = Field(description="The Langfuse base URL and both keys are set.")
    host: str | None = Field(description="The Langfuse host traces go to.")
    capture_content: bool = Field(
        description="Traces also carry prompts, replies and transcripts (REACHLOOP_LANGFUSE_CAPTURE_CONTENT)."
    )
    switch_on: bool = Field(description="The platform admin's switch.")
    active: bool = Field(description="Traces are being sent: allowed, configured and switched on.")
    updated_at: datetime
    updated_by: str | None


class TracingIn(BaseModel):
    enabled: bool


def _tracing_out(ctx: PlatformContext, row: Any) -> TracingOut:
    settings = ctx.container.settings
    configured = bool(
        settings.langfuse_base_url and settings.langfuse_public_key and settings.langfuse_secret_key
    )
    return TracingOut(
        enabled_in_env=settings.langfuse_enabled,
        configured=configured,
        host=urlsplit(settings.langfuse_base_url).hostname if settings.langfuse_base_url else None,
        capture_content=settings.langfuse_capture_content,
        switch_on=row.llm_tracing,
        active=settings.langfuse_enabled and configured and row.llm_tracing,
        updated_at=row.updated_at,
        updated_by=row.updated_by,
    )


@router.get("/tracing", response_model=TracingOut, summary="Language-model tracing (Langfuse)")
async def get_tracing(ctx: Platform) -> TracingOut:
    async with ctx.session() as session:
        return _tracing_out(ctx, await platform.controls(session))


@router.put(
    "/tracing",
    response_model=TracingOut,
    summary="Turn language-model tracing on or off for every process, without a restart",
)
async def put_tracing(body: TracingIn, ctx: Platform) -> TracingOut:
    async with ctx.session() as session:
        row = await platform.set_tracing(session, ctx.operator, enabled=body.enabled, now=ctx.now())
        out = _tracing_out(ctx, row)
    # This process follows at once; the worker and the dialler within half a minute.
    tracing.set_switch(body.enabled)
    return out


class HealthOut(BaseModel):
    version: str
    database: str
    cache: str
    jobs_due: int
    jobs_overdue: int = Field(
        description="Due more than 10 minutes ago and not started: is a worker running?"
    )
    jobs_stuck: int = Field(description="Leased to a worker whose lease ran out.")
    jobs_failed_24h: int
    calls_24h: int
    call_failures_24h: int
    messages_24h: int
    message_failures_24h: int
    webhooks_disabled: int
    runs_running: int
    runs_paused: int


class OverviewOut(BaseModel):
    workspaces: int
    suspended: int
    balance_inr: str = Field(description="Prepaid credit the platform holds across workspaces.")
    spend_30d_inr: str
    cost_30d_inr: str
    margin_30d_inr: str
    calls_30d: int
    contacts: int
    controls: ControlsOut
    health: HealthOut
    low_balance: list[WorkspaceSummary] = Field(description="Active workspaces below the dialler's minimum.")


async def _health(ctx: PlatformContext) -> HealthOut:
    cache = ctx.container.cache
    cache_status = "off" if cache.kind == "off" else ("ok" if await cache.ping() else "unreachable")
    async with ctx.session() as session:
        figures = await platform.health(session, now=ctx.now())
    return HealthOut(version=__version__, database="ok", cache=cache_status, **figures.__dict__)


@router.get("/health", response_model=HealthOut, summary="Workers, calls, messages and webhooks")
async def get_health(ctx: Platform) -> HealthOut:
    return await _health(ctx)


@router.get("/overview", response_model=OverviewOut, summary="The platform at a glance")
async def overview(ctx: Platform) -> OverviewOut:
    async with ctx.session() as session:
        rows = await platform.workspace_rows(session, now=ctx.now())
        controls = _controls_out(await platform.controls(session))
    health = await _health(ctx)
    minimum = Decimal(ctx.container.settings.min_credit_balance_inr)
    spend = sum((r.spend_inr for r in rows), Decimal(0))
    cost = sum((r.cost_inr for r in rows), Decimal(0))
    return OverviewOut(
        workspaces=len(rows),
        suspended=sum(1 for r in rows if r.suspended),
        balance_inr=_inr(sum((r.balance_inr for r in rows), Decimal(0))),
        spend_30d_inr=_inr(spend),
        cost_30d_inr=_inr(cost),
        margin_30d_inr=_inr(spend - cost),
        calls_30d=sum(r.calls for r in rows),
        contacts=sum(r.contacts for r in rows),
        controls=controls,
        health=health,
        low_balance=[_summary(r) for r in rows if not r.suspended and r.balance_inr < minimum],
    )


# --- Platform admins --------------------------------------------------------------------------


class AdminOut(BaseModel):
    id: UUID
    name: str
    email: str | None
    prefix: str
    status: str = Field(description="active or revoked")
    allowed_cidrs: list[str]
    created_by: str | None
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


def _admin_out(admin: PlatformAdmin) -> AdminOut:
    return AdminOut(
        id=admin.id,
        name=admin.name,
        email=admin.email,
        prefix=f"rlp_{admin.key_prefix}",
        status="revoked" if admin.revoked_at else "active",
        allowed_cidrs=list(admin.allowed_cidrs or []),
        created_by=admin.created_by,
        created_at=admin.created_at,
        last_used_at=admin.last_used_at,
        revoked_at=admin.revoked_at,
    )


class AdminIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: str | None = Field(None, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    allowed_cidrs: list[str] = Field(default_factory=list, max_length=20)


class AdminCreated(AdminOut):
    key: str = Field(description="The new admin's platform key. Shown once.")


@router.get("/admins", response_model=list[AdminOut], summary="Platform admins")
async def list_admins(ctx: Platform) -> list[AdminOut]:
    async with ctx.session() as session:
        return [_admin_out(a) for a in await platform.list_admins(session)]


@router.post(
    "/admins",
    response_model=AdminCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Add a platform admin",
)
async def add_admin(body: AdminIn, ctx: Platform) -> AdminCreated:
    async with ctx.session() as session:
        full, admin = await platform.issue_admin(
            session,
            name=body.name,
            email=body.email,
            allowed_cidrs=body.allowed_cidrs,
            created_by=ctx.operator.ref,
        )
        platform.record(
            session,
            ctx.operator,
            "admin_added",
            target_type="platform_admin",
            target_id=admin.id,
            data={"name": body.name},
        )
    return AdminCreated(**_admin_out(admin).model_dump(), key=full)


@router.post("/admins/{admin_id}/revoke", response_model=AdminOut, summary="Revoke a platform admin's key")
async def revoke_admin(admin_id: UUID, ctx: Platform) -> AdminOut:
    async with ctx.session() as session:
        admin = await platform.revoke_admin(session, ctx.operator, admin_id, now=ctx.now())
    return _admin_out(admin)


# --- The platform's log -----------------------------------------------------------------------


class PlatformLogEntry(BaseModel):
    id: int
    actor: str
    admin_name: str | None
    action: str
    workspace_id: UUID | None
    workspace_name: str | None
    target_type: str | None
    target_id: str | None
    reason: str | None
    data: dict[str, Any]
    ip: str | None
    created_at: datetime


@router.get("/audit", response_model=list[PlatformLogEntry], summary="What platform admins did, newest first")
async def audit_log(
    ctx: Platform,
    workspace_id: UUID | None = None,
    before: Annotated[int | None, Query(description="Page back from this entry's id.")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[PlatformLogEntry]:
    async with ctx.session() as session:
        events = await platform.platform_log(session, workspace_id=workspace_id, before=before, limit=limit)
        admins = {a.id: a.name for a in await platform.list_admins(session)}
        names = {r.id: r.name for r in await session.execute(select(Workspace.id, Workspace.name))}
    return [_platform_log_out(e, admins, names) for e in events]


def _platform_log_out(
    event: PlatformAuditEvent, admins: dict[UUID, str], names: dict[UUID, str]
) -> PlatformLogEntry:
    return PlatformLogEntry(
        id=event.id,
        actor=event.actor,
        admin_name=admins.get(event.admin_id) if event.admin_id else None,
        action=event.action,
        workspace_id=event.workspace_id,
        workspace_name=names.get(event.workspace_id) if event.workspace_id else None,
        target_type=event.target_type,
        target_id=event.target_id,
        reason=event.reason,
        data=event.data or {},
        ip=event.ip,
        created_at=event.created_at,
    )
