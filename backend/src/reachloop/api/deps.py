"""Shared objects for the API, authentication and role checks."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.cache import Cache, NullCache
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender
from reachloop.config import Settings
from reachloop.db.models import ApiKey
from reachloop.db.session import Database
from reachloop.domain.campaigns.templates import TemplateRegistry
from reachloop.observability.logs import bind
from reachloop.security.agent_tokens import AgentClaims, InvalidAgentToken, verify_agent_token
from reachloop.security.crypto import API_KEY_PREFIX, DATA_KEY_PREFIX, PLATFORM_KEY_PREFIX, hash_api_key
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.calls import CallService
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import Actor, KeyRing, ServiceError
from reachloop.services.contact_imports import ContactImportService
from reachloop.services.data_keys import TOUCH_EVERY, ip_allowed
from reachloop.services.dialler import RunService, SarvamDispatcher
from reachloop.services.inbound import WhatsAppInbox
from reachloop.services.inbound_calls import InboundCallService
from reachloop.services.knowledge import KnowledgeService
from reachloop.services.lead_intake import LeadIntakeService
from reachloop.services.platform import Operator, touch_admin
from reachloop.services.test_calls import TestCallService
from reachloop.services.webhooks import WebhookSender


@dataclass
class Container:
    settings: Settings
    db: Database
    keyring: KeyRing
    templates: TemplateRegistry
    campaigns: CampaignService
    imports: ContactImportService
    calls: CallService
    knowledge: KnowledgeService
    agent_calls: AgentCallService
    runs: RunService
    inbox: WhatsAppInbox
    # The Cloud API client on the platform's number, for template sync; None in recording mode.
    whatsapp_cloud: CloudApiWhatsAppSender | None = None
    inbound_calls: InboundCallService | None = None
    # Development only, and only with Sarvam calling configured: test calls from the console.
    test_calls: TestCallService | None = None
    dispatcher: SarvamDispatcher | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    # The shared cache (Redis); NullCache when none is configured.
    cache: Cache = field(default_factory=NullCache)
    # Enquiries from website forms and Meta lead ads, into a campaign's call list.
    leads: LeadIntakeService | None = None
    # Sends the console's test pings to webhook endpoints; deliveries go from the worker.
    webhook_sender: WebhookSender | None = None


def container(request: Request) -> Container:
    return request.app.state.container


@dataclass(frozen=True)
class Principal:
    workspace_id: UUID
    role: str
    api_key_id: UUID
    # A platform admin's short-lived support key, not one of the workspace's own.
    support: bool = False

    @property
    def actor(self) -> Actor:
        return Actor("api_key", str(self.api_key_id), self.role)


_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED, "A valid API key is required.", headers={"WWW-Authenticate": "Bearer"}
)
_SUSPENDED = ServiceError(
    "workspace_suspended",
    "This workspace is suspended: nothing can be done in it until ReachLoop reactivates it.",
    status=403,
)


async def authenticate(
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    if not authorization or not authorization.startswith("Bearer "):
        raise _UNAUTHORIZED
    key = authorization.removeprefix("Bearer ").strip()
    if not key.startswith(f"{API_KEY_PREFIX}_") or len(key) > 200:
        raise _UNAUTHORIZED
    async with c.db.unscoped() as session:
        row = (
            await session.execute(
                text(
                    "SELECT api_key_id, workspace_id, role, kind, suspended, support "
                    "FROM authenticate_api_key(:h)"
                ),
                {"h": hash_api_key(key)},
            )
        ).first()
    # A data key never signs in to the console, whatever its role column says.
    if row is None or row.kind != "console":
        raise _UNAUTHORIZED
    # A suspended workspace stays readable to platform support, and to no one else.
    if row.suspended and not row.support:
        raise _SUSPENDED
    # Every line logged for the rest of this request names the workspace and the key.
    bind(workspace_id=row.workspace_id, api_key_id=row.api_key_id, role=row.role, support=row.support or None)
    return Principal(
        workspace_id=row.workspace_id, role=row.role, api_key_id=row.api_key_id, support=row.support
    )


@dataclass(frozen=True)
class RequestContext:
    principal: Principal
    container: Container

    @property
    def workspace_id(self) -> UUID:
        return self.principal.workspace_id

    @property
    def actor(self) -> Actor:
        return self.principal.actor

    def session(self) -> AbstractAsyncContextManager[AsyncSession]:
        """A transaction confined to the caller's workspace. Commit happens when the block exits,
        before the response is built, so a client never sees a result that was rolled back."""
        return self.container.db.tenant(self.principal.workspace_id)

    def now(self) -> datetime:
        return self.container.clock()


ALL_ROLES = ("owner", "admin", "campaign_manager", "counsellor", "reviewer", "viewer")
ADMIN = ("owner", "admin")
MANAGE_CAMPAIGNS = ("owner", "admin", "campaign_manager")
RECORD_OPT_OUTS = ("owner", "admin", "campaign_manager", "counsellor")
REVIEW_OUTCOMES = ("owner", "admin", "campaign_manager", "reviewer")
WORK_TASKS = ("owner", "admin", "campaign_manager", "counsellor")
# Transcripts hold what parents said; reading one is audited.
READ_TRANSCRIPTS = ("owner", "admin", "campaign_manager", "reviewer", "counsellor")


def require(*roles: str) -> Callable[..., Coroutine[Any, Any, RequestContext]]:
    async def dependency(
        principal: Annotated[Principal, Depends(authenticate)],
        c: Annotated[Container, Depends(container)],
    ) -> RequestContext:
        if principal.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this.")
        return RequestContext(principal, c)

    return dependency


# --- The voice agent ----------------------------------------------------------------------------

_AGENT_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED, "A valid agent token is required.", headers={"WWW-Authenticate": "Bearer"}
)


@dataclass(frozen=True)
class AgentRequest:
    """A request from the agent job holding one call attempt's token."""

    claims: AgentClaims
    container: Container

    def session(self) -> AbstractAsyncContextManager[AsyncSession]:
        return self.container.db.tenant(self.claims.workspace_id)

    def now(self) -> datetime:
        return self.container.clock()


def agent_token_from_headers(authorization: str | None, x_reachloop_token: str | None) -> str | None:
    """The call token a request carries: `Authorization: Bearer <token>`, or the bare token in
    `X-ReachLoop-Token` or `Authorization`. Sarvam's dashboard API tools fill a header from an
    agent variable, and may not let text sit in front of the variable, so the bare forms count too."""
    for value in (x_reachloop_token, authorization):
        token = (value or "").strip().removeprefix("Bearer ").strip()
        if token:
            return token
    return None


def agent_request(c: Container, token: str | None) -> AgentRequest:
    """The request of the call attempt the token names. The token alone says which attempt."""
    if not token:
        raise _AGENT_UNAUTHORIZED
    try:
        claims = verify_agent_token(c.settings.agent_token_key_bytes, token, now=c.clock())
    except InvalidAgentToken:
        raise _AGENT_UNAUTHORIZED from None
    bind(workspace_id=claims.workspace_id, attempt_id=claims.attempt_id, actor="agent")
    return AgentRequest(claims, c)


async def authenticate_agent(
    attempt_id: UUID,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
) -> AgentRequest:
    if not authorization or not authorization.startswith("Bearer "):
        raise _AGENT_UNAUTHORIZED
    agent = agent_request(c, authorization.removeprefix("Bearer ").strip())
    if agent.claims.attempt_id != attempt_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This token is for another call attempt.")
    return agent


# --- The data API (/v1/data) --------------------------------------------------------------------

_DATA_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    "A valid, unexpired data key is required.",
    headers={"WWW-Authenticate": "Bearer"},
)


@dataclass(frozen=True)
class DataPrincipal:
    workspace_id: UUID
    api_key_id: UUID
    scopes: frozenset[str]

    @property
    def actor(self) -> Actor:
        return Actor("api_key", str(self.api_key_id), "data")


@dataclass(frozen=True)
class DataContext:
    principal: DataPrincipal
    container: Container

    @property
    def workspace_id(self) -> UUID:
        return self.principal.workspace_id

    @property
    def scopes(self) -> frozenset[str]:
        return self.principal.scopes

    def can(self, scope: str) -> bool:
        return scope in self.principal.scopes

    def session(self) -> AbstractAsyncContextManager[AsyncSession]:
        return self.container.db.tenant(self.principal.workspace_id)

    def now(self) -> datetime:
        return self.container.clock()


async def authenticate_data(
    request: Request,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
) -> DataPrincipal:
    """A data key: unrevoked, unexpired, used from an allowed address. Console keys are refused."""
    if not authorization or not authorization.startswith("Bearer "):
        raise _DATA_UNAUTHORIZED
    key = authorization.removeprefix("Bearer ").strip()
    if not key.startswith(f"{DATA_KEY_PREFIX}_") or len(key) > 200:
        raise _DATA_UNAUTHORIZED
    async with c.db.unscoped() as session:
        row = (
            await session.execute(
                text(
                    "SELECT api_key_id, workspace_id, kind, scopes, allowed_cidrs, last_used_at, suspended "
                    "FROM authenticate_api_key(:h)"
                ),
                {"h": hash_api_key(key)},
            )
        ).first()
    if row is None or row.kind != "data":
        raise _DATA_UNAUTHORIZED
    if row.suspended:
        raise _SUSPENDED
    address = request.client.host if request.client else None
    if not ip_allowed(address, list(row.allowed_cidrs or [])):
        raise ServiceError("ip_not_allowed", "This key may not be used from this address.", status=403)
    bind(workspace_id=row.workspace_id, api_key_id=row.api_key_id, actor="data_key")
    now = c.clock()
    if row.last_used_at is None or now - row.last_used_at >= TOUCH_EVERY:
        async with c.db.tenant(row.workspace_id) as session:
            await session.execute(update(ApiKey).where(ApiKey.id == row.api_key_id).values(last_used_at=now))
    return DataPrincipal(
        workspace_id=row.workspace_id, api_key_id=row.api_key_id, scopes=frozenset(row.scopes or [])
    )


def require_scope(*scopes: str) -> Callable[..., Coroutine[Any, Any, DataContext]]:
    """Every scope named must be on the key."""

    async def dependency(
        principal: Annotated[DataPrincipal, Depends(authenticate_data)],
        c: Annotated[Container, Depends(container)],
    ) -> DataContext:
        missing = [s for s in scopes if s not in principal.scopes]
        if missing:
            raise ServiceError(
                "scope_missing", f"This key lacks the scope {', '.join(missing)}.", missing, status=403
            )
        return DataContext(principal, c)

    return dependency


# --- The platform admin (/v1/platform) ----------------------------------------------------------

_PLATFORM_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED, "A valid platform key is required.", headers={"WWW-Authenticate": "Bearer"}
)


@dataclass(frozen=True)
class PlatformContext:
    """A request from a platform admin. Workspace keys never get here, nor platform keys elsewhere."""

    operator: Operator
    container: Container

    def session(self, workspace_id: UUID | None = None) -> AbstractAsyncContextManager[AsyncSession]:
        """A platform transaction; give `workspace_id` to change that workspace."""
        return self.container.db.platform(workspace_id)

    def now(self) -> datetime:
        return self.container.clock()


async def authenticate_platform(
    request: Request,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
) -> PlatformContext:
    if not authorization or not authorization.startswith("Bearer "):
        raise _PLATFORM_UNAUTHORIZED
    key = authorization.removeprefix("Bearer ").strip()
    if not key.startswith(f"{PLATFORM_KEY_PREFIX}_") or len(key) > 200:
        raise _PLATFORM_UNAUTHORIZED
    async with c.db.unscoped() as session:
        row = (
            await session.execute(
                text("SELECT admin_id, name, allowed_cidrs, last_used_at FROM authenticate_platform_key(:h)"),
                {"h": hash_api_key(key)},
            )
        ).first()
    if row is None:
        raise _PLATFORM_UNAUTHORIZED
    address = request.client.host if request.client else None
    if not ip_allowed(address, list(row.allowed_cidrs or [])):
        raise ServiceError("ip_not_allowed", "This key may not be used from this address.", status=403)
    bind(platform_admin_id=row.admin_id, actor="platform_admin")
    now = c.clock()
    if row.last_used_at is None or now - row.last_used_at >= TOUCH_EVERY:
        async with c.db.platform() as session:
            await touch_admin(session, row.admin_id, now)
    return PlatformContext(Operator(id=row.admin_id, name=row.name, ip=address), c)
