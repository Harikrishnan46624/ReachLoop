"""The platform admin: every workspace, its money, its keys and the platform-wide switches.

Every function runs in a platform session (Database.platform): it may read across workspaces,
and any write to a workspace runs with that workspace's id set, so tenant_isolation still confines
it. Each change is recorded twice: in the platform's log, and in the workspace's own log, so a
school can always see what an operator did inside its workspace.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    ROLES,
    ApiKey,
    AuditEvent,
    CreditEntry,
    PlatformAdmin,
    PlatformAuditEvent,
    PlatformControls,
    Workspace,
    WorkspaceSuspension,
)
from reachloop.security.crypto import API_KEY_PREFIX, PLATFORM_KEY_PREFIX, new_api_key
from reachloop.services.billing import DEFAULT_VOICE_RATE_INR_PER_MINUTE, balance, top_up
from reachloop.services.common import Actor, audit, conflict, invalid, not_found
from reachloop.services.data_keys import normalize_cidrs

# How long a support session may last, in minutes.
SUPPORT_MINUTES_DEFAULT = 60
SUPPORT_MINUTES_MAX = 240
# The window the workspace list and overview sum spend, cost and calls over.
RECENT_DAYS = 30
PLANS = ("pilot", "starter", "growth", "enterprise")


@dataclass(frozen=True)
class Operator:
    """The signed-in platform admin."""

    id: uuid.UUID
    name: str
    ip: str | None = None

    @property
    def actor(self) -> Actor:
        return Actor("platform", str(self.id), "owner")

    @property
    def ref(self) -> str:
        return self.actor.ref


def record(
    session: AsyncSession,
    operator: Operator,
    action: str,
    *,
    workspace_id: uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: Any = None,
    reason: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Log an operator's action; one inside a workspace also goes in that workspace's log."""
    session.add(
        PlatformAuditEvent(
            admin_id=operator.id,
            actor=operator.ref,
            action=action,
            workspace_id=workspace_id,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            reason=reason,
            data=data or {},
            ip=operator.ip,
        )
    )
    if workspace_id is not None:
        audit(
            session,
            workspace_id,
            operator.actor,
            f"platform.{action}",
            target_type=target_type,
            target_id=target_id,
            reason=reason,
            data={**(data or {}), "operator": operator.name},
        )


# --- Platform admins --------------------------------------------------------------------------


async def issue_admin(
    session: AsyncSession,
    *,
    name: str,
    email: str | None,
    allowed_cidrs: list[str],
    created_by: str,
) -> tuple[str, PlatformAdmin]:
    """Return the full key (shown once, never stored) and the admin's row."""
    full, prefix, digest = new_api_key(PLATFORM_KEY_PREFIX)
    admin = PlatformAdmin(
        name=name,
        email=email,
        key_prefix=prefix,
        key_hash=digest,
        allowed_cidrs=normalize_cidrs(allowed_cidrs),
        created_by=created_by,
    )
    session.add(admin)
    await session.flush()
    return full, admin


async def list_admins(session: AsyncSession) -> list[PlatformAdmin]:
    return list((await session.scalars(select(PlatformAdmin).order_by(PlatformAdmin.created_at))).all())


async def revoke_admin(
    session: AsyncSession, operator: Operator, admin_id: uuid.UUID, *, now: datetime
) -> PlatformAdmin:
    if admin_id == operator.id:
        raise conflict("cannot_revoke_self", "You cannot revoke your own key. Ask another admin.")
    admin = await session.get(PlatformAdmin, admin_id, with_for_update=True)
    if admin is None:
        raise not_found("Platform admin")
    if admin.revoked_at is None:
        admin.revoked_at = now
        admin.revoked_by = operator.ref
        record(session, operator, "admin_revoked", target_type="platform_admin", target_id=admin.id)
    return admin


# --- Workspaces: the list and the overview ----------------------------------------------------


@dataclass(frozen=True)
class WorkspaceRow:
    id: uuid.UUID
    name: str
    plan: str
    created_at: datetime
    suspended: bool
    suspended_reason: str | None
    suspended_at: datetime | None
    balance_inr: Decimal
    spend_inr: Decimal
    cost_inr: Decimal
    contacts: int
    campaigns: int
    running_campaigns: int
    calls: int
    last_call_at: datetime | None


_WORKSPACE_ROWS = text(
    """
    SELECT w.id, w.name, w.plan, w.created_at,
           s.workspace_id IS NOT NULL AS suspended, s.reason AS suspended_reason, s.suspended_at,
           coalesce((SELECT sum(c.delta_inr) FROM credit_ledger c WHERE c.workspace_id = w.id), 0) AS balance,
           coalesce((SELECT -sum(c.delta_inr) FROM credit_ledger c
                      WHERE c.workspace_id = w.id AND c.delta_inr < 0 AND c.reason <> 'correction'
                        AND c.created_at >= :since), 0) AS spend,
           coalesce((SELECT sum(u.cost_inr) FROM usage_records u
                      WHERE u.workspace_id = w.id AND u.created_at >= :since), 0) AS cost,
           (SELECT count(*) FROM contacts k WHERE k.workspace_id = w.id) AS contacts,
           (SELECT count(*) FROM campaigns p WHERE p.workspace_id = w.id) AS campaigns,
           (SELECT count(*) FROM campaign_runs r WHERE r.workspace_id = w.id AND r.status = 'running')
               AS running_campaigns,
           (SELECT count(*) FROM call_attempts a WHERE a.workspace_id = w.id AND a.started_at >= :since)
               AS calls,
           (SELECT max(a.started_at) FROM call_attempts a WHERE a.workspace_id = w.id) AS last_call_at
      FROM workspaces w
      LEFT JOIN workspace_suspensions s ON s.workspace_id = w.id
     WHERE (CAST(:workspace_id AS uuid) IS NULL OR w.id = CAST(:workspace_id AS uuid))
     ORDER BY w.created_at
    """
)


async def workspace_rows(
    session: AsyncSession, *, now: datetime, workspace_id: uuid.UUID | None = None
) -> list[WorkspaceRow]:
    since = now - timedelta(days=RECENT_DAYS)
    rows = (await session.execute(_WORKSPACE_ROWS, {"since": since, "workspace_id": workspace_id})).all()
    return [
        WorkspaceRow(
            id=r.id,
            name=r.name,
            plan=r.plan,
            created_at=r.created_at,
            suspended=r.suspended,
            suspended_reason=r.suspended_reason,
            suspended_at=r.suspended_at,
            balance_inr=Decimal(r.balance),
            spend_inr=Decimal(r.spend),
            cost_inr=Decimal(r.cost),
            contacts=r.contacts,
            campaigns=r.campaigns,
            running_campaigns=r.running_campaigns,
            calls=r.calls,
            last_call_at=r.last_call_at,
        )
        for r in rows
    ]


@dataclass(frozen=True)
class Health:
    jobs_due: int
    jobs_overdue: int
    jobs_stuck: int
    jobs_failed_24h: int
    calls_24h: int
    call_failures_24h: int
    messages_24h: int
    message_failures_24h: int
    webhooks_disabled: int
    runs_running: int
    runs_paused: int


_HEALTH = text(
    """
    SELECT
      (SELECT count(*) FROM journey_jobs WHERE status = 'scheduled' AND run_at <= :now) AS jobs_due,
      (SELECT count(*) FROM journey_jobs WHERE status = 'scheduled' AND run_at <= :overdue) AS jobs_overdue,
      (SELECT count(*) FROM journey_jobs WHERE status = 'running' AND locked_until < :now) AS jobs_stuck,
      (SELECT count(*) FROM journey_jobs WHERE status = 'failed' AND finished_at >= :day) AS jobs_failed_24h,
      (SELECT count(*) FROM call_attempts WHERE started_at >= :day) AS calls_24h,
      (SELECT count(*) FROM call_attempts
        WHERE started_at >= :day AND system_outcome = 'platform_failure') AS call_failures_24h,
      (SELECT count(*) FROM messages WHERE created_at >= :day) AS messages_24h,
      (SELECT count(*) FROM messages WHERE created_at >= :day AND status = 'failed') AS message_failures_24h,
      (SELECT count(*) FROM webhook_endpoints WHERE status = 'disabled') AS webhooks_disabled,
      (SELECT count(*) FROM campaign_runs WHERE status = 'running') AS runs_running,
      (SELECT count(*) FROM campaign_runs WHERE status = 'paused') AS runs_paused
    """
)


async def health(session: AsyncSession, *, now: datetime) -> Health:
    row = (
        await session.execute(
            _HEALTH, {"now": now, "overdue": now - timedelta(minutes=10), "day": now - timedelta(days=1)}
        )
    ).one()
    return Health(**row._asdict())


# --- Platform-wide switches -------------------------------------------------------------------


async def controls(session: AsyncSession) -> PlatformControls:
    row = await session.get(PlatformControls, 1)
    if row is None:  # the migration inserts it; only a hand-edited database lacks it
        row = PlatformControls(id=1)
        session.add(row)
        await session.flush()
    return row


async def set_controls(
    session: AsyncSession,
    operator: Operator,
    *,
    calls_paused: bool,
    whatsapp_paused: bool,
    reason: str | None,
    now: datetime,
) -> PlatformControls:
    row = await controls(session)
    before = {"calls_paused": row.calls_paused, "whatsapp_paused": row.whatsapp_paused}
    after = {"calls_paused": calls_paused, "whatsapp_paused": whatsapp_paused}
    if before == after:
        return row
    pausing = (calls_paused and not row.calls_paused) or (whatsapp_paused and not row.whatsapp_paused)
    if pausing and not reason:
        raise invalid("reason_required", "Say why you are pausing, for the log and the other admins.")
    row.calls_paused, row.whatsapp_paused = calls_paused, whatsapp_paused
    row.reason = reason
    row.updated_at, row.updated_by = now, operator.ref
    record(session, operator, "controls_changed", reason=reason, data={"before": before, "after": after})
    return row


async def set_tracing(
    session: AsyncSession, operator: Operator, *, enabled: bool, now: datetime
) -> PlatformControls:
    """Turn language-model tracing (Langfuse) on or off for every process, without a restart."""
    row = await controls(session)
    if row.llm_tracing == enabled:
        return row
    record(session, operator, "tracing_changed", data={"before": row.llm_tracing, "after": enabled})
    row.llm_tracing = enabled
    row.updated_at, row.updated_by = now, operator.ref
    return row


# --- One workspace ----------------------------------------------------------------------------


async def get_workspace(session: AsyncSession, workspace_id: uuid.UUID) -> Workspace:
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None:
        raise not_found("Workspace")
    return workspace


def voice_rate_of(workspace: Workspace) -> Decimal:
    rate = (workspace.settings or {}).get("voice_rate_inr_per_minute")
    return Decimal(str(rate)) if rate is not None else DEFAULT_VOICE_RATE_INR_PER_MINUTE


async def update_workspace(
    session: AsyncSession,
    operator: Operator,
    workspace_id: uuid.UUID,
    *,
    changes: dict[str, Any],
) -> Workspace:
    """Change any of name, plan, voice rate, regulated entity and A2P declaration."""
    workspace = await get_workspace(session, workspace_id)
    done: dict[str, Any] = {}
    if "name" in changes and changes["name"] != workspace.name:
        workspace.name = changes["name"]
        done["name"] = changes["name"]
    if "plan" in changes and changes["plan"] != workspace.plan:
        if changes["plan"] not in PLANS:
            raise invalid("plan_invalid", f"The plan must be one of {', '.join(PLANS)}.")
        workspace.plan = changes["plan"]
        done["plan"] = changes["plan"]
    if "regulated_entity" in changes and changes["regulated_entity"] != workspace.regulated_entity:
        workspace.regulated_entity = changes["regulated_entity"]
        done["regulated_entity"] = changes["regulated_entity"]
    if "a2p_declaration_ref" in changes and changes["a2p_declaration_ref"] != workspace.a2p_declaration_ref:
        workspace.a2p_declaration_ref = changes["a2p_declaration_ref"]
        done["a2p_declaration_ref"] = changes["a2p_declaration_ref"]
    if "voice_rate_inr_per_minute" in changes:
        rate = Decimal(str(changes["voice_rate_inr_per_minute"]))
        if not math.isfinite(float(rate)) or rate < 0 or rate > 100:
            raise invalid("rate_invalid", "The voice rate must be between ₹0 and ₹100 a minute.")
        if rate != voice_rate_of(workspace):
            # A new dict, so SQLAlchemy sees the JSON column change.
            workspace.settings = {**(workspace.settings or {}), "voice_rate_inr_per_minute": str(rate)}
            done["voice_rate_inr_per_minute"] = str(rate)
    if done:
        record(
            session,
            operator,
            "workspace_updated",
            workspace_id=workspace_id,
            target_type="workspace",
            target_id=workspace_id,
            data=done,
        )
    return workspace


async def suspend(
    session: AsyncSession, operator: Operator, workspace_id: uuid.UUID, *, reason: str
) -> WorkspaceSuspension:
    await get_workspace(session, workspace_id)
    existing = await session.get(WorkspaceSuspension, workspace_id)
    if existing is not None:
        return existing
    row = WorkspaceSuspension(workspace_id=workspace_id, reason=reason, suspended_by=operator.ref)
    session.add(row)
    await session.flush()
    record(
        session,
        operator,
        "workspace_suspended",
        workspace_id=workspace_id,
        target_type="workspace",
        target_id=workspace_id,
        reason=reason,
    )
    return row


async def reactivate(
    session: AsyncSession, operator: Operator, workspace_id: uuid.UUID, *, reason: str | None
) -> None:
    await get_workspace(session, workspace_id)
    result = await session.execute(
        delete(WorkspaceSuspension).where(WorkspaceSuspension.workspace_id == workspace_id)
    )
    if result.rowcount:
        record(
            session,
            operator,
            "workspace_reactivated",
            workspace_id=workspace_id,
            target_type="workspace",
            target_id=workspace_id,
            reason=reason,
        )


# --- Money ------------------------------------------------------------------------------------


async def adjust_credit(
    session: AsyncSession,
    operator: Operator,
    workspace_id: uuid.UUID,
    *,
    amount: Decimal,
    ref: str,
    note: str | None,
) -> tuple[CreditEntry, Decimal]:
    """A positive amount is a top-up after payment; a negative one corrects a mistake. The ref
    (an invoice or ticket number) can be used once per workspace, so a double submit credits once."""
    await get_workspace(session, workspace_id)
    if not math.isfinite(float(amount)) or amount == 0:
        raise invalid("amount_invalid", "Enter an amount other than zero.")
    if abs(amount) > Decimal("10000000"):
        raise invalid("amount_invalid", "That amount is too large for one entry.")
    if await session.scalar(
        select(func.count())
        .select_from(CreditEntry)
        .where(
            CreditEntry.workspace_id == workspace_id,
            CreditEntry.ref.in_([f"top_up:{ref}"[:200], f"correction:{ref}"[:200]]),
        )
    ):
        raise conflict(
            "ref_used", "That reference was already used for this workspace. Each entry needs its own."
        )
    if amount > 0:
        entry = await top_up(session, operator.actor, workspace_id, amount=amount, ref=ref)
    else:
        entry = CreditEntry(
            workspace_id=workspace_id, delta_inr=amount, reason="correction", ref=f"correction:{ref}"[:200]
        )
        session.add(entry)
        await session.flush()
    record(
        session,
        operator,
        "credit_adjusted",
        workspace_id=workspace_id,
        target_type="credit_entry",
        target_id=entry.id,
        reason=note,
        data={"amount_inr": str(amount), "ref": ref[:100]},
    )
    return entry, await balance(session, workspace_id)


async def ledger(session: AsyncSession, workspace_id: uuid.UUID, limit: int = 50) -> list[CreditEntry]:
    return list(
        (
            await session.scalars(
                select(CreditEntry)
                .where(CreditEntry.workspace_id == workspace_id)
                .order_by(CreditEntry.created_at.desc())
                .limit(limit)
            )
        ).all()
    )


# --- Keys and support access ------------------------------------------------------------------


async def workspace_keys(session: AsyncSession, workspace_id: uuid.UUID) -> list[ApiKey]:
    return list(
        (
            await session.scalars(
                select(ApiKey).where(ApiKey.workspace_id == workspace_id).order_by(ApiKey.created_at.desc())
            )
        ).all()
    )


async def issue_console_key(
    session: AsyncSession, operator: Operator, workspace_id: uuid.UUID, *, name: str, role: str
) -> tuple[str, ApiKey]:
    await get_workspace(session, workspace_id)
    if role not in ROLES:
        raise invalid("role_invalid", f"The role must be one of {', '.join(ROLES)}.")
    full, prefix, digest = new_api_key(API_KEY_PREFIX)
    key = ApiKey(
        workspace_id=workspace_id,
        name=name,
        key_prefix=prefix,
        key_hash=digest,
        role=role,
        kind="console",
        created_by=operator.ref,
    )
    session.add(key)
    await session.flush()
    record(
        session,
        operator,
        "api_key_issued",
        workspace_id=workspace_id,
        target_type="api_key",
        target_id=key.id,
        data={"role": role, "prefix": prefix},
    )
    return full, key


async def revoke_key(
    session: AsyncSession,
    operator: Operator,
    workspace_id: uuid.UUID,
    key_id: uuid.UUID,
    *,
    reason: str | None,
    now: datetime,
) -> ApiKey:
    key = await session.get(ApiKey, key_id, with_for_update=True)
    if key is None or key.workspace_id != workspace_id:
        raise not_found("API key")
    if key.revoked_at is None:
        key.revoked_at, key.revoked_by = now, operator.ref
        action = "support_access_ended" if key.platform_admin_id is not None else "api_key_revoked"
        record(
            session,
            operator,
            action,
            workspace_id=workspace_id,
            target_type="api_key",
            target_id=key.id,
            reason=reason,
            data={"kind": key.kind, "role": key.role},
        )
    return key


async def open_support_access(
    session: AsyncSession,
    operator: Operator,
    workspace_id: uuid.UUID,
    *,
    reason: str,
    minutes: int,
    now: datetime,
) -> tuple[str, ApiKey]:
    """A short-lived owner key into the workspace, in its name and log. Ends on its own."""
    workspace = await get_workspace(session, workspace_id)
    if not 5 <= minutes <= SUPPORT_MINUTES_MAX:
        raise invalid("minutes_invalid", f"Support access lasts 5 to {SUPPORT_MINUTES_MAX} minutes.")
    full, prefix, digest = new_api_key(API_KEY_PREFIX)
    key = ApiKey(
        workspace_id=workspace_id,
        name=f"Platform support: {operator.name}"[:100],
        key_prefix=prefix,
        key_hash=digest,
        role="owner",
        kind="console",
        purpose=reason[:300],
        expires_at=now + timedelta(minutes=minutes),
        created_by=operator.ref,
        platform_admin_id=operator.id,
    )
    session.add(key)
    await session.flush()
    record(
        session,
        operator,
        "support_access_opened",
        workspace_id=workspace.id,
        target_type="api_key",
        target_id=key.id,
        reason=reason,
        data={"minutes": minutes, "prefix": prefix},
    )
    return full, key


def key_status(key: ApiKey, now: datetime) -> str:
    if key.revoked_at is not None:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= now:
        return "expired"
    return "active"


# --- Logs -------------------------------------------------------------------------------------


async def platform_log(
    session: AsyncSession, *, workspace_id: uuid.UUID | None, before: int | None, limit: int
) -> list[PlatformAuditEvent]:
    query = select(PlatformAuditEvent).order_by(PlatformAuditEvent.id.desc()).limit(limit)
    if workspace_id is not None:
        query = query.where(PlatformAuditEvent.workspace_id == workspace_id)
    if before is not None:
        query = query.where(PlatformAuditEvent.id < before)
    return list((await session.scalars(query)).all())


async def workspace_log(session: AsyncSession, workspace_id: uuid.UUID, limit: int = 50) -> list[AuditEvent]:
    """The workspace's own log; the session must have the workspace set."""
    return list(
        (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.workspace_id == workspace_id)
                .order_by(AuditEvent.id.desc())
                .limit(limit)
            )
        ).all()
    )


async def touch_admin(session: AsyncSession, admin_id: uuid.UUID, now: datetime) -> None:
    await session.execute(update(PlatformAdmin).where(PlatformAdmin.id == admin_id).values(last_used_at=now))
