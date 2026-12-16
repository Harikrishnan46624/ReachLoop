"""Shared objects for the API, authentication and role checks."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.cache import Cache, NullCache
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender
from reachloop.config import Settings
from reachloop.db.session import Database
from reachloop.domain.campaigns.templates import TemplateRegistry
from reachloop.security.agent_tokens import AgentClaims, InvalidAgentToken, verify_agent_token
from reachloop.security.crypto import API_KEY_PREFIX, hash_api_key
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.calls import CallService
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import Actor, KeyRing
from reachloop.services.contact_imports import ContactImportService
from reachloop.services.dialler import RunService, SarvamDispatcher
from reachloop.services.inbound import WhatsAppInbox
from reachloop.services.inbound_calls import InboundCallService
from reachloop.services.knowledge import KnowledgeService
from reachloop.services.lead_intake import LeadIntakeService
from reachloop.services.test_calls import TestCallService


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


def container(request: Request) -> Container:
    return request.app.state.container


@dataclass(frozen=True)
class Principal:
    workspace_id: UUID
    role: str
    api_key_id: UUID

    @property
    def actor(self) -> Actor:
        return Actor("api_key", str(self.api_key_id), self.role)


_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED, "A valid API key is required.", headers={"WWW-Authenticate": "Bearer"}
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
                text("SELECT api_key_id, workspace_id, role FROM authenticate_api_key(:h)"),
                {"h": hash_api_key(key)},
            )
        ).first()
    if row is None:
        raise _UNAUTHORIZED
    return Principal(workspace_id=row.workspace_id, role=row.role, api_key_id=row.api_key_id)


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


async def authenticate_agent(
    attempt_id: UUID,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
) -> AgentRequest:
    if not authorization or not authorization.startswith("Bearer "):
        raise _AGENT_UNAUTHORIZED
    try:
        claims = verify_agent_token(
            c.settings.agent_token_key_bytes, authorization.removeprefix("Bearer ").strip(), now=c.clock()
        )
    except InvalidAgentToken:
        raise _AGENT_UNAUTHORIZED from None
    if claims.attempt_id != attempt_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This token is for another call attempt.")
    return AgentRequest(claims, c)
