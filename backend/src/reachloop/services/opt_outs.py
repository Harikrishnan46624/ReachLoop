"""Opt-outs: one request blocks a number on every channel at once."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import CampaignContact, Contact, OptOut
from reachloop.domain.phone import PhoneError, normalize_phone
from reachloop.security.crypto import keyed_hash
from reachloop.services.common import Actor, audit, invalid


async def record_opt_out(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    phone: str,
    source: str,
    reason: str | None,
    hash_key: bytes,
    default_region: str,
    now: datetime,
) -> tuple[OptOut, bool]:
    """Return the active opt-out for the number and whether this call created it."""
    try:
        normalized = normalize_phone(phone, default_region)
    except PhoneError as exc:
        raise invalid(f"phone_{exc.code}", str(exc)) from exc
    return await block_phone_hash(
        session,
        actor,
        workspace_id,
        phone_hash=keyed_hash(normalized.e164, hash_key),
        masked=normalized.masked,
        source=source,
        reason=reason,
        now=now,
    )


async def block_phone_hash(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    phone_hash: bytes,
    masked: str,
    source: str,
    reason: str | None,
    now: datetime,
) -> tuple[OptOut, bool]:
    """Block a number known by its hash, as the agent's do-not-call tool and the playbook do."""
    current = await session.scalar(
        select(OptOut).where(OptOut.phone_hash == phone_hash, OptOut.reversed_at.is_(None)).with_for_update()
    )
    if current is not None:
        return current, False

    opt_out = OptOut(
        workspace_id=workspace_id, phone_hash=phone_hash, source=source, reason=reason, created_by=actor.ref
    )
    session.add(opt_out)
    await session.execute(
        update(Contact)
        .where(Contact.phone_hash == phone_hash, Contact.opted_out_at.is_(None))
        .values(opted_out_at=now)
    )
    await session.execute(
        update(CampaignContact)
        .where(
            CampaignContact.contact_id.in_(select(Contact.id).where(Contact.phone_hash == phone_hash)),
            CampaignContact.status.in_(("pending", "in_progress")),
        )
        .values(status="stopped", final_outcome="do_not_call")
    )
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "opt_out.recorded",
        target_type="opt_out",
        target_id=opt_out.id,
        reason=reason,
        data={"source": source, "phone": masked},
    )
    return opt_out, True
