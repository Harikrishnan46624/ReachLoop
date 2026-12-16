"""Data keys: what a workspace's own systems use to read its data through /v1/data.

A data key is not a console key. It reads only the data API, only within its scopes, only until it
expires, and, when it has an IP allowlist, only from those addresses. Every key states its purpose.
Scopes are tiered: the base scopes return no full phone number and nothing anyone said, and the two
sensitive scopes each need their base scope, skip people who opted out, and are audited on use.
"""

from __future__ import annotations

import ipaddress
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import ApiKey
from reachloop.security.crypto import DATA_KEY_PREFIX, new_api_key
from reachloop.services.common import Actor, audit, conflict, invalid, not_found

# Scope -> what it lets a key read. The order is the order the console shows them in.
SCOPES: dict[str, str] = {
    "campaigns:read": "Campaign names, types and status.",
    "contacts:read": "Contacts with masked phones, their imported fields, opt-outs and campaign progress.",
    "contacts:phone": "Full phone numbers of contacts who have not opted out. Audited.",
    "calls:read": "Calls, their results and the analysed outcome and summary.",
    "transcripts:read": "What was said on calls with contacts who have not opted out. Audited.",
    "messages:read": "WhatsApp message delivery status. No message text.",
    "visits:read": "Campus visit bookings.",
}
# Personal data beyond the base scopes. A key with either is flagged in the console.
SENSITIVE_SCOPES = frozenset({"contacts:phone", "transcripts:read"})
# A sensitive scope only widens what its base scope returns.
NEEDS: dict[str, str] = {"contacts:phone": "contacts:read", "transcripts:read": "calls:read"}

MAX_CIDRS = 20
# How often last_used_at is written: often enough to show a key is in use, rarely enough that a
# busy sync does not write on every request.
TOUCH_EVERY = timedelta(minutes=1)


@dataclass(frozen=True)
class NewDataKey:
    name: str
    purpose: str
    scopes: list[str]
    expires_in_days: int
    allowed_cidrs: list[str]


def normalize_cidrs(values: list[str]) -> list[str]:
    """Each entry as a network (a bare address becomes /32 or /128). Refuses an allow-all entry."""
    if len(values) > MAX_CIDRS:
        raise invalid("cidrs_invalid", f"At most {MAX_CIDRS} IP ranges.")
    networks: list[str] = []
    errors: list[str] = []
    for raw in values:
        value = raw.strip()
        try:
            network = ipaddress.ip_network(value, strict=False)
        except ValueError:
            errors.append(f"{value[:50]}: not an IP address or range")
            continue
        if network.prefixlen == 0:
            errors.append(f"{value}: allows every address; leave the list empty instead")
            continue
        if str(network) not in networks:
            networks.append(str(network))
    if errors:
        raise invalid("cidrs_invalid", "Some IP ranges are not valid.", errors)
    return networks


def check_scopes(scopes: list[str]) -> list[str]:
    unknown = [s for s in scopes if s not in SCOPES]
    if unknown:
        raise invalid("scopes_invalid", "Unknown scopes.", [f"{s[:40]}: unknown scope" for s in unknown])
    chosen = [s for s in SCOPES if s in scopes]  # catalogue order, no duplicates
    if not chosen:
        raise invalid("scopes_invalid", "Choose at least one scope.")
    missing = [f"{s}: needs {NEEDS[s]}" for s in chosen if s in NEEDS and NEEDS[s] not in chosen]
    if missing:
        raise invalid("scopes_invalid", "A sensitive scope needs its base scope too.", missing)
    return chosen


def ip_allowed(address: str | None, cidrs: list[str]) -> bool:
    """True with no allowlist, else when `address` is inside one of the ranges."""
    if not cidrs:
        return True
    if not address:
        return False
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    for cidr in cidrs:
        try:
            if ip in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


async def issue_data_key(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    request: NewDataKey,
    *,
    now: datetime,
    max_days: int,
    max_keys: int,
) -> tuple[str, ApiKey]:
    """Create a data key. Return the full key, shown once and never stored, and its row."""
    scopes = check_scopes(request.scopes)
    cidrs = normalize_cidrs(request.allowed_cidrs)
    if not 1 <= request.expires_in_days <= max_days:
        raise invalid("expiry_invalid", f"A data key must expire within 1 to {max_days} days.")
    active = await session.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(
            ApiKey.workspace_id == workspace_id,
            ApiKey.kind == "data",
            ApiKey.revoked_at.is_(None),
            ApiKey.expires_at > now,
        )
    )
    if (active or 0) >= max_keys:
        raise conflict(
            "too_many_keys", f"A workspace may hold {max_keys} active data keys. Revoke one first."
        )

    full, prefix, digest = new_api_key(DATA_KEY_PREFIX)
    key = ApiKey(
        workspace_id=workspace_id,
        name=request.name.strip(),
        key_prefix=prefix,
        key_hash=digest,
        # Never consulted for a data key (the console refuses them); the least role, in case.
        role="viewer",
        kind="data",
        scopes=scopes,
        purpose=request.purpose.strip(),
        expires_at=now + timedelta(days=request.expires_in_days),
        allowed_cidrs=cidrs,
        created_by=actor.ref,
    )
    session.add(key)
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "data_key.issued",
        target_type="api_key",
        target_id=key.id,
        reason=key.purpose,
        data={
            "prefix": prefix,
            "scopes": scopes,
            "sensitive": sorted(SENSITIVE_SCOPES.intersection(scopes)),
            "expires_at": key.expires_at.isoformat(),
            "allowed_cidrs": cidrs,
        },
    )
    return full, key


async def list_data_keys(session: AsyncSession) -> list[ApiKey]:
    return list(
        (
            await session.scalars(
                select(ApiKey).where(ApiKey.kind == "data").order_by(ApiKey.created_at.desc())
            )
        ).all()
    )


async def revoke_data_key(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, key_id: uuid.UUID, *, now: datetime
) -> ApiKey:
    key = await session.get(ApiKey, key_id, with_for_update=True)
    if key is None or key.kind != "data":
        raise not_found("Data key")
    if key.revoked_at is None:
        key.revoked_at = now
        key.revoked_by = actor.ref
        audit(session, workspace_id, actor, "data_key.revoked", target_type="api_key", target_id=key.id)
    return key


def key_status(key: ApiKey, now: datetime) -> str:
    if key.revoked_at is not None:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= now:
        return "expired"
    return "active"
