"""Shared objects for the API, authentication and role checks."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.config import Settings
from reachloop.db.session import Database
from reachloop.domain.campaigns.templates import TemplateRegistry
from reachloop.security.crypto import API_KEY_PREFIX, hash_api_key
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import Actor, KeyRing
from reachloop.services.contact_imports import ContactImportService


@dataclass
class Container:
    settings: Settings
    db: Database
    keyring: KeyRing
    templates: TemplateRegistry
    campaigns: CampaignService
    imports: ContactImportService
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)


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


def require(*roles: str) -> Callable[..., Coroutine[Any, Any, RequestContext]]:
    async def dependency(
        principal: Annotated[Principal, Depends(authenticate)],
        c: Annotated[Container, Depends(container)],
    ) -> RequestContext:
        if principal.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this.")
        return RequestContext(principal, c)

    return dependency
