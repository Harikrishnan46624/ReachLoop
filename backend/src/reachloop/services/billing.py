"""Prepaid credits: top-ups, charges and the balance the dialler checks before every call.

The product prices usage at ₹5 per connected minute and messages at cost, from prepaid credits.
Every charge names what it pays for (call:<attempt id>, message:<message id>), and a unique
index on that reference makes charging the same thing twice impossible. The ledger is
append-only: a refund is a new positive entry.
"""

from __future__ import annotations

import math
import uuid
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import CreditEntry, Workspace
from reachloop.services.common import Actor, audit, invalid

DEFAULT_VOICE_RATE_INR_PER_MINUTE = Decimal("5")
PAISA = Decimal("0.01")


def call_charge(connected_seconds: int, rate_per_minute: Decimal) -> Decimal:
    """Per-second billing of connected time, rounded up to the paisa."""
    if connected_seconds <= 0:
        return Decimal(0)
    return (rate_per_minute * Decimal(connected_seconds) / Decimal(60)).quantize(
        PAISA, rounding=ROUND_CEILING
    )


async def voice_rate(session: AsyncSession, workspace_id: uuid.UUID) -> Decimal:
    settings = await session.scalar(select(Workspace.settings).where(Workspace.id == workspace_id)) or {}
    rate = settings.get("voice_rate_inr_per_minute")
    return Decimal(str(rate)) if rate is not None else DEFAULT_VOICE_RATE_INR_PER_MINUTE


async def balance(session: AsyncSession, workspace_id: uuid.UUID) -> Decimal:
    total = await session.scalar(
        select(func.coalesce(func.sum(CreditEntry.delta_inr), 0)).where(
            CreditEntry.workspace_id == workspace_id
        )
    )
    return Decimal(total or 0)


async def charge(
    session: AsyncSession, workspace_id: uuid.UUID, *, amount: Decimal, reason: str, ref: str
) -> bool:
    """Debit `amount` once per `ref`. Returns False when that ref was already charged."""
    if amount <= 0:
        return False
    result = await session.execute(
        insert(CreditEntry)
        .values(workspace_id=workspace_id, delta_inr=-amount, reason=reason[:100], ref=ref[:200])
        .on_conflict_do_nothing(index_elements=["workspace_id", "ref"], index_where=text("ref IS NOT NULL"))
    )
    return bool(result.rowcount)


async def top_up(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, *, amount: Decimal, ref: str
) -> CreditEntry:
    if amount <= 0 or not math.isfinite(float(amount)):
        raise invalid("amount_invalid", "A top-up must be a positive amount.")
    entry = CreditEntry(
        workspace_id=workspace_id, delta_inr=amount, reason="top_up", ref=f"top_up:{ref}"[:200]
    )
    session.add(entry)
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "credits.topped_up",
        target_type="workspace",
        target_id=workspace_id,
        data={"amount_inr": str(amount), "ref": ref[:100]},
    )
    return entry
