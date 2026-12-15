"""Workspaces, API keys, caller IDs, WhatsApp templates and DND results."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import ApiKey, CallerId, DndEntry, WhatsAppTemplateRecord, Workspace
from reachloop.domain.compliance.rules import CallerIdSeries
from reachloop.security.crypto import KeyWrapper, new_api_key, new_data_key
from reachloop.services.common import SYSTEM, Actor, audit, conflict, invalid, not_found

# --- Workspaces and keys (admin operations) --------------------------------------------------


async def set_workspace_context(session: AsyncSession, workspace_id: uuid.UUID) -> None:
    await session.execute(select(func.set_config("app.workspace_id", str(workspace_id), True)))


async def create_workspace(
    session: AsyncSession,
    wrapper: KeyWrapper,
    *,
    name: str,
    regulated_entity: bool = False,
    a2p_declaration_ref: str | None = None,
) -> Workspace:
    workspace_id = uuid.uuid4()
    await set_workspace_context(session, workspace_id)
    workspace = Workspace(
        id=workspace_id,
        name=name,
        wrapped_data_key=wrapper.wrap(new_data_key(), workspace_id),
        key_id=wrapper.key_id,
        regulated_entity=regulated_entity,
        a2p_declaration_ref=a2p_declaration_ref,
    )
    session.add(workspace)
    await session.flush()
    audit(session, workspace_id, SYSTEM, "workspace.created", target_type="workspace", target_id=workspace_id)
    return workspace


async def issue_api_key(
    session: AsyncSession, workspace_id: uuid.UUID, *, name: str, role: str
) -> tuple[str, ApiKey]:
    """Return the full key (shown once, never stored) and its row."""
    await set_workspace_context(session, workspace_id)
    full, prefix, digest = new_api_key()
    key = ApiKey(workspace_id=workspace_id, name=name, key_prefix=prefix, key_hash=digest, role=role)
    session.add(key)
    await session.flush()
    audit(
        session,
        workspace_id,
        SYSTEM,
        "api_key.issued",
        target_type="api_key",
        target_id=key.id,
        data={"role": role, "prefix": prefix},
    )
    return full, key


async def update_workspace(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, *, a2p_declaration_ref: str | None
) -> Workspace:
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None:
        raise not_found("Workspace")
    workspace.a2p_declaration_ref = a2p_declaration_ref
    audit(
        session,
        workspace_id,
        actor,
        "workspace.a2p_declaration_set",
        target_type="workspace",
        target_id=workspace_id,
        data={"a2p_declaration_ref": a2p_declaration_ref},
    )
    return workspace


# --- Caller IDs ------------------------------------------------------------------------------

_SERIES_PATTERN = {
    CallerIdSeries.PROMOTIONAL_140: re.compile(r"^140\d{7}$"),
    CallerIdSeries.SERVICE_1600: re.compile(r"^1600\d{6}$"),
}


def normalize_caller_id(number: str, series: CallerIdSeries) -> str:
    """Return +91 followed by the 10-digit 140- or 1600-series number."""
    digits = re.sub(r"[\s\-()]", "", number)
    digits = re.sub(r"^(\+91|0091|91(?=1[46]))", "", digits).lstrip("0")
    if not _SERIES_PATTERN[series].fullmatch(digits):
        raise invalid(
            "caller_id_invalid",
            f"A {series.value}-series caller ID is 10 digits starting with {series.value}.",
        )
    return "+91" + digits


def caller_series(e164: str) -> str | None:
    """The series of an Indian 140- or 1600-series number ("140" or "1600"); None for any other."""
    if not e164.startswith("+91"):
        return None
    national = e164[3:]
    return next((s.value for s, pattern in _SERIES_PATTERN.items() if pattern.fullmatch(national)), None)


async def register_caller_id(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    number: str,
    series: CallerIdSeries,
    trunk_ref: str | None,
    declaration_ref: str | None,
    declared_at: datetime | None,
) -> CallerId:
    e164 = normalize_caller_id(number, series)
    if await session.scalar(select(CallerId.id).where(CallerId.number_e164 == e164)):
        raise conflict("caller_id_exists", "This caller ID is already registered.")
    caller = CallerId(
        workspace_id=workspace_id,
        number_e164=e164,
        series=series.value,
        trunk_ref=trunk_ref,
        declaration_ref=declaration_ref,
        declared_at=declared_at if declaration_ref else None,
    )
    session.add(caller)
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "caller_id.registered",
        target_type="caller_id",
        target_id=caller.id,
        data={"series": series.value, "declared": declaration_ref is not None},
    )
    return caller


# --- WhatsApp templates ----------------------------------------------------------------------


async def upsert_whatsapp_template(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    name: str,
    language: str,
    category: str,
    status: str,
    provider_template_id: str | None,
) -> WhatsAppTemplateRecord:
    """Record a template and its approval status. Until the provider sync exists, an admin sets the status."""
    record = await session.scalar(
        select(WhatsAppTemplateRecord).where(
            WhatsAppTemplateRecord.name == name, WhatsAppTemplateRecord.language == language
        )
    )
    if record is None:
        record = WhatsAppTemplateRecord(workspace_id=workspace_id, name=name, language=language)
        session.add(record)
    record.category = category
    record.status = status
    record.provider_template_id = provider_template_id
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "whatsapp_template.status_set",
        target_type="whatsapp_template",
        target_id=record.id,
        data={"name": name, "language": language, "status": status},
    )
    return record


# --- DND registry ----------------------------------------------------------------------------


class DndRegistry(Protocol):
    async def lookup(self, session: AsyncSession, phone_hashes: Sequence[bytes]) -> dict[bytes, list[str]]:
        """Blocked categories per phone hash; an empty list means not registered."""
        ...


class TableDndRegistry:
    """Reads the platform dnd_registry table.

    The table is filled by the scrub job that queries the operator's registry with the full
    number. Until that job exists (MVP-loop phase), a number missing from the table counts
    as not registered, which is only acceptable for development and test calls.
    """

    CHUNK = 5000

    async def lookup(self, session: AsyncSession, phone_hashes: Sequence[bytes]) -> dict[bytes, list[str]]:
        found: dict[bytes, list[str]] = {}
        for start in range(0, len(phone_hashes), self.CHUNK):
            chunk = list(phone_hashes[start : start + self.CHUNK])
            rows = await session.execute(
                select(DndEntry.phone_hash, DndEntry.categories).where(DndEntry.phone_hash.in_(chunk))
            )
            found.update({h: list(c) for h, c in rows.all()})
        return {h: found.get(h, []) for h in phone_hashes}


def chunked(items: Sequence[bytes] | Iterable[uuid.UUID], size: int = 5000) -> Iterable[list]:
    batch: list = []
    for item in items:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch
