"""Errors, the acting principal, the audit log and the workspace key ring."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import AuditEvent, Workspace
from reachloop.security.crypto import FieldCipher, KeyWrapper

# --- Errors ----------------------------------------------------------------------------------


@dataclass
class ServiceError(Exception):
    code: str
    message: str
    details: list[Any] = field(default_factory=list)
    status: int = 400

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


def not_found(what: str) -> ServiceError:
    return ServiceError("not_found", f"{what} not found.", status=404)


def conflict(code: str, message: str) -> ServiceError:
    return ServiceError(code, message, status=409)


def invalid(code: str, message: str, details: list[Any] | None = None) -> ServiceError:
    return ServiceError(code, message, details or [], status=422)


# --- Actor and audit -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Actor:
    type: str  # api_key, user, system or agent
    id: str
    role: str

    @property
    def ref(self) -> str:
        return f"{self.type}:{self.id}"


SYSTEM = Actor("system", "reachloop", "owner")


def audit(
    session: AsyncSession,
    workspace_id: UUID,
    actor: Actor,
    action: str,
    *,
    target_type: str | None = None,
    target_id: Any = None,
    reason: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Record who did what. Never put phone numbers or names in `data`."""
    session.add(
        AuditEvent(
            workspace_id=workspace_id,
            actor_type=actor.type,
            actor_id=actor.id,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            reason=reason,
            data=data or {},
        )
    )


# --- Key ring --------------------------------------------------------------------------------


class KeyRing:
    """Unwraps each workspace's data key once and keeps the cipher in memory."""

    def __init__(self, wrapper: KeyWrapper) -> None:
        self._wrapper = wrapper
        self._ciphers: dict[UUID, FieldCipher] = {}

    async def cipher(self, session: AsyncSession, workspace_id: UUID) -> FieldCipher:
        cipher = self._ciphers.get(workspace_id)
        if cipher is None:
            wrapped = await session.scalar(
                select(Workspace.wrapped_data_key).where(Workspace.id == workspace_id)
            )
            if wrapped is None:
                raise not_found("Workspace")
            cipher = FieldCipher(self._wrapper.unwrap(wrapped, workspace_id))
            self._ciphers[workspace_id] = cipher
        return cipher


def object_context(key: str) -> str:
    return f"object:{key}"
