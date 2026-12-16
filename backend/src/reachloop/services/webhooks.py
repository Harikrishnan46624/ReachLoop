"""Outbound webhooks: tell a workspace's systems that its data changed.

What is sent
    A thin, signed notice: the event's id, type and time, and the object's type and id. Never
    personal data. The receiver fetches the object from the data API with its own data key, so a
    leaked webhook URL or a misrouted request reveals nothing, and the key's scopes always apply.

Signing
    `ReachLoop-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">`. After a
    rotation the previous secret also signs (a second v1) until it expires, so receivers can switch
    without dropping events. Receivers should reject a t older than five minutes, and de-duplicate
    on `ReachLoop-Event-Id`: delivery is at least once.

Where it may go (SSRF)
    Only public HTTPS URLs. The host is resolved at every delivery and every address checked; the
    request then goes to the vetted address itself, with the hostname kept for TLS, so a DNS answer
    that changes between the check and the connection cannot reach an internal address. Redirects
    are not followed. Development may allow private and plain-HTTP receivers by setting.

Retries
    Any non-2xx answer, timeout or network error is retried with backoff for about two days, then
    the delivery fails. An endpoint that keeps failing is disabled until someone re-enables it.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop import __version__
from reachloop.db.models import DataEvent, WebhookDelivery, WebhookEndpoint
from reachloop.db.session import Database
from reachloop.observability.logs import log_context
from reachloop.security.crypto import FieldCipher
from reachloop.services.common import Actor, KeyRing, audit, conflict, invalid, not_found
from reachloop.services.data_events import EVENT_TYPES, public_event_id

logger = logging.getLogger("reachloop.webhooks")

SECRET_PREFIX = "whsec"
# After a rotation the old secret also signs for this long.
ROTATION_OVERLAP = timedelta(hours=24)
# Delay before attempt n+1 (index n-1). Nine attempts over about 47 hours, then it fails.
BACKOFF = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=1),
    timedelta(hours=3),
    timedelta(hours=6),
    timedelta(hours=12),
    timedelta(hours=24),
)
MAX_ATTEMPTS = len(BACKOFF) + 1
LEASE_SECONDS = 60
USER_AGENT = f"ReachLoop-Webhooks/{__version__}"
SUBSCRIBE_ALL = "*"


def _secret_context(endpoint_id: uuid.UUID, which: str = "current") -> str:
    return f"webhook_secret:{which}:{endpoint_id}"


def new_secret() -> str:
    return f"{SECRET_PREFIX}_{secrets.token_urlsafe(32)}"


def sign(secret: str, timestamp: int, body: bytes) -> str:
    message = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def signature_header(secrets_: list[str], timestamp: int, body: bytes) -> str:
    return ",".join([f"t={timestamp}", *(f"v1={sign(s, timestamp, body)}" for s in secrets_)])


def verify_signature(secret: str, header: str, body: bytes, *, now: int, tolerance: int = 300) -> bool:
    """The receiver's check, here for tests and as the reference for the docs."""
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    signatures = [p.split("=", 1)[1] for p in header.split(",") if p.startswith("v1=")]
    try:
        timestamp = int(parts["t"])
    except (KeyError, ValueError):
        return False
    if abs(now - timestamp) > tolerance:
        return False
    expected = sign(secret, timestamp, body)
    return any(hmac.compare_digest(expected.encode(), s.encode()) for s in signatures)


# --- Where a webhook may go ---------------------------------------------------------------------


class UnsafeUrl(Exception):
    pass


def _public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global and not (address.is_multicast or address.is_reserved)


def check_url(url: str, *, allow_private: bool) -> str:
    """Return the URL normalised, or raise UnsafeUrl. Checks the shape only; addresses are
    checked again at every delivery, since DNS can change."""
    if len(url) > 500:
        raise UnsafeUrl("The URL is longer than 500 characters.")
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise UnsafeUrl("The URL is not valid.") from None
    if parts.scheme != "https" and not (allow_private and parts.scheme == "http"):
        raise UnsafeUrl("The URL must start with https://.")
    if not parts.hostname:
        raise UnsafeUrl("The URL has no host.")
    if parts.username or parts.password:
        raise UnsafeUrl("Put credentials in your receiver's checks, not in the URL.")
    if parts.fragment:
        raise UnsafeUrl("The URL may not have a #fragment.")
    host = parts.hostname.rstrip(".").lower()
    if not allow_private:
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            literal = None
        if literal is not None and not _public(literal):
            raise UnsafeUrl("The URL points at a private or reserved address.")
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")) or "." not in host:
            raise UnsafeUrl("The URL must name a public host.")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


Resolver = Callable[[str, int], Awaitable[list[str]]]


async def resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def vetted_address(url: str, *, allow_private: bool, resolver: Resolver = resolve) -> str:
    """Resolve the URL's host and return an address to connect to, every one of them public."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        addresses = [host] if _is_ip(host) else await resolver(host, port)
    except OSError:
        raise UnsafeUrl("The host name does not resolve.") from None
    if not addresses:
        raise UnsafeUrl("The host name does not resolve.")
    if not allow_private:
        for address in addresses:
            if not _public(ipaddress.ip_address(address.split("%", 1)[0])):
                raise UnsafeUrl("The host resolves to a private or reserved address.")
    return addresses[0]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# --- Sending ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Attempt:
    ok: bool
    status_code: int | None
    error: str | None
    duration_ms: int


class WebhookSender:
    """Posts one signed body to one URL, safely. `transport` replaces the network in tests."""

    def __init__(
        self,
        *,
        timeout: float,
        allow_private: bool,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout = timeout
        self._allow_private = allow_private
        self._resolver = resolver
        self._transport = transport

    async def send(
        self, url: str, body: bytes, headers: dict[str, str], signing_secrets: list[str]
    ) -> Attempt:
        started = time.monotonic()

        def took() -> int:
            return int((time.monotonic() - started) * 1000)

        try:
            address = await vetted_address(url, allow_private=self._allow_private, resolver=self._resolver)
        except UnsafeUrl as exc:
            return Attempt(False, None, str(exc), took())
        parts = urlsplit(url)
        host = parts.hostname or ""
        pinned_host = f"[{address}]" if ":" in address else address
        netloc = f"{pinned_host}:{parts.port}" if parts.port else pinned_host
        pinned = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
        timestamp = int(time.time())
        request_headers = {
            **headers,
            "Host": parts.netloc.rsplit("@", 1)[-1],
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "ReachLoop-Signature": signature_header(signing_secrets, timestamp, body),
        }
        try:
            # A fresh client per delivery: pooled connections are keyed by address, and two
            # receivers behind one address must never share a TLS session made for the other.
            async with httpx.AsyncClient(
                timeout=self._timeout, follow_redirects=False, transport=self._transport, trust_env=False
            ) as client:
                response = await client.post(
                    pinned, content=body, headers=request_headers, extensions={"sni_hostname": host}
                )
        except httpx.TimeoutException:
            return Attempt(False, None, "Timed out.", took())
        except httpx.HTTPError as exc:
            return Attempt(False, None, f"{type(exc).__name__}"[:300], took())
        ok = 200 <= response.status_code < 300
        return Attempt(ok, response.status_code, None if ok else f"HTTP {response.status_code}", took())


def event_body(event: DataEvent) -> bytes:
    payload: dict[str, Any] = {
        "id": public_event_id(event.id),
        "type": event.type,
        "created_at": event.created_at.isoformat(),
        "workspace_id": str(event.workspace_id),
        "data": {"object": event.object_type, "id": str(event.object_id)},
    }
    return json.dumps(payload, separators=(",", ":")).encode()


def ping_body(workspace_id: uuid.UUID, endpoint_id: uuid.UUID, now: datetime) -> bytes:
    payload = {
        "id": f"evt_ping_{uuid.uuid4().hex[:16]}",
        "type": "ping",
        "created_at": now.isoformat(),
        "workspace_id": str(workspace_id),
        "data": {"object": "webhook_endpoint", "id": str(endpoint_id)},
    }
    return json.dumps(payload, separators=(",", ":")).encode()


# --- Endpoints ----------------------------------------------------------------------------------


def check_event_types(values: list[str]) -> list[str]:
    if SUBSCRIBE_ALL in values:
        return [SUBSCRIBE_ALL]
    unknown = [v for v in values if v not in EVENT_TYPES]
    if unknown:
        raise invalid("event_types_invalid", "Unknown event types.", [f"{v[:40]}: unknown" for v in unknown])
    chosen = [t for t in EVENT_TYPES if t in values]
    if not chosen:
        raise invalid("event_types_invalid", "Choose at least one event type.")
    return chosen


def signing_secrets(cipher: FieldCipher, endpoint: WebhookEndpoint, now: datetime) -> list[str]:
    current = cipher.decrypt_text(endpoint.secret_ciphertext, _secret_context(endpoint.id))
    result = [current]
    if (
        endpoint.previous_secret_ciphertext is not None
        and endpoint.previous_secret_expires_at is not None
        and endpoint.previous_secret_expires_at > now
    ):
        result.append(
            cipher.decrypt_text(endpoint.previous_secret_ciphertext, _secret_context(endpoint.id, "previous"))
        )
    return result


async def create_endpoint(
    session: AsyncSession,
    cipher: FieldCipher,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    url: str,
    description: str | None,
    event_types: list[str],
    allow_private: bool,
    max_endpoints: int,
) -> tuple[WebhookEndpoint, str]:
    try:
        clean = check_url(url, allow_private=allow_private)
    except UnsafeUrl as exc:
        raise invalid("url_invalid", str(exc)) from None
    types = check_event_types(event_types)
    count = await session.scalar(select(func.count()).select_from(WebhookEndpoint))
    if (count or 0) >= max_endpoints:
        raise conflict("too_many_endpoints", f"A workspace may have {max_endpoints} webhook endpoints.")
    endpoint_id = uuid.uuid4()
    secret = new_secret()
    endpoint = WebhookEndpoint(
        id=endpoint_id,
        workspace_id=workspace_id,
        url=clean,
        description=(description or "").strip() or None,
        event_types=types,
        secret_ciphertext=cipher.encrypt_text(secret, _secret_context(endpoint_id)),
        created_by=actor.ref,
    )
    session.add(endpoint)
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "webhook_endpoint.created",
        target_type="webhook_endpoint",
        target_id=endpoint_id,
        data={"host": urlsplit(clean).hostname, "event_types": types},
    )
    return endpoint, secret


async def get_endpoint(
    session: AsyncSession, endpoint_id: uuid.UUID, *, lock: bool = False
) -> WebhookEndpoint:
    endpoint = await session.get(WebhookEndpoint, endpoint_id, with_for_update=lock)
    if endpoint is None:
        raise not_found("Webhook endpoint")
    return endpoint


async def update_endpoint(
    session: AsyncSession,
    actor: Actor,
    endpoint_id: uuid.UUID,
    *,
    url: str | None,
    description: str | None,
    event_types: list[str] | None,
    enabled: bool | None,
    allow_private: bool,
) -> WebhookEndpoint:
    endpoint = await get_endpoint(session, endpoint_id, lock=True)
    changed: dict[str, Any] = {}
    if url is not None:
        try:
            endpoint.url = check_url(url, allow_private=allow_private)
        except UnsafeUrl as exc:
            raise invalid("url_invalid", str(exc)) from None
        changed["host"] = urlsplit(endpoint.url).hostname
    if description is not None:
        endpoint.description = description.strip() or None
    if event_types is not None:
        endpoint.event_types = check_event_types(event_types)
        changed["event_types"] = endpoint.event_types
    if enabled is not None:
        endpoint.status = "active" if enabled else "disabled"
        endpoint.disabled_reason = None if enabled else f"Disabled by {actor.ref}"
        if enabled:
            endpoint.consecutive_failures = 0
        changed["status"] = endpoint.status
    audit(
        session,
        endpoint.workspace_id,
        actor,
        "webhook_endpoint.updated",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
        data=changed,
    )
    return endpoint


async def rotate_secret(
    session: AsyncSession, cipher: FieldCipher, actor: Actor, endpoint_id: uuid.UUID, *, now: datetime
) -> tuple[WebhookEndpoint, str]:
    endpoint = await get_endpoint(session, endpoint_id, lock=True)
    old = cipher.decrypt_text(endpoint.secret_ciphertext, _secret_context(endpoint.id))
    secret = new_secret()
    endpoint.previous_secret_ciphertext = cipher.encrypt_text(old, _secret_context(endpoint.id, "previous"))
    endpoint.previous_secret_expires_at = now + ROTATION_OVERLAP
    endpoint.secret_ciphertext = cipher.encrypt_text(secret, _secret_context(endpoint.id))
    audit(
        session,
        endpoint.workspace_id,
        actor,
        "webhook_endpoint.secret_rotated",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
    )
    return endpoint, secret


async def delete_endpoint(session: AsyncSession, actor: Actor, endpoint_id: uuid.UUID) -> None:
    endpoint = await get_endpoint(session, endpoint_id, lock=True)
    audit(
        session,
        endpoint.workspace_id,
        actor,
        "webhook_endpoint.deleted",
        target_type="webhook_endpoint",
        target_id=endpoint.id,
        data={"host": urlsplit(endpoint.url).hostname},
    )
    await session.delete(endpoint)


# --- Delivery -----------------------------------------------------------------------------------


@dataclass
class DeliveryRunner:
    """Leases due deliveries across workspaces and sends each inside its own workspace."""

    db: Database
    keyring: KeyRing
    sender: WebhookSender
    clock: Callable[[], datetime]
    disable_after: int
    retention: timedelta
    concurrency: int = 10

    async def run_due(self, limit: int = 50) -> int:
        async with self.db.unscoped() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT delivery_id, delivery_workspace_id "
                        "FROM claim_webhook_deliveries(:now, :limit, :lease)"
                    ),
                    {"now": self.clock(), "limit": limit, "lease": LEASE_SECONDS},
                )
            ).all()
        semaphore = asyncio.Semaphore(self.concurrency)

        async def run(delivery_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
            async with semaphore:
                with log_context(delivery_id=delivery_id, workspace_id=workspace_id):
                    try:
                        await self._deliver(delivery_id, workspace_id)
                    except Exception:  # noqa: BLE001  the lease runs out and the delivery is retried
                        logger.exception(
                            "webhook delivery %s failed unexpectedly",
                            delivery_id,
                            extra={"event": "webhook.delivery_error"},
                        )

        await asyncio.gather(*(run(d, w) for d, w in rows))
        return len(rows)

    async def run_until_idle(self, max_rounds: int = 50) -> int:
        total = 0
        for _ in range(max_rounds):
            ran = await self.run_due()
            total += ran
            if ran == 0:
                break
        return total

    async def prune(self, limit: int = 10_000) -> int:
        async with self.db.unscoped() as session:
            removed = await session.scalar(
                text("SELECT prune_data_events(:before, :limit)"),
                {"before": self.clock() - self.retention, "limit": limit},
            )
        return int(removed or 0)

    async def _deliver(self, delivery_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
        async with self.db.tenant(workspace_id) as session:
            delivery = await session.get(WebhookDelivery, delivery_id)
            if delivery is None or delivery.status != "delivering":
                return
            endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id)
            event = await session.get(DataEvent, delivery.event_id)
            if endpoint is None or event is None or endpoint.status != "active":
                delivery.status = "cancelled"
                delivery.last_error = "The endpoint was disabled or removed."
                return
            cipher = await self.keyring.cipher(session, workspace_id)
            secrets_ = signing_secrets(cipher, endpoint, self.clock())
            url, attempt_no = endpoint.url, delivery.attempts
            body = event_body(event)
            headers = {
                "ReachLoop-Event-Id": public_event_id(event.id),
                "ReachLoop-Event-Type": event.type,
                "ReachLoop-Delivery-Attempt": str(attempt_no),
            }

        # Outside the transaction: a slow receiver must not hold a database connection.
        result = await self.sender.send(url, body, headers, secrets_)
        now = self.clock()

        async with self.db.tenant(workspace_id) as session:
            delivery = await session.get(WebhookDelivery, delivery_id, with_for_update=True)
            if delivery is None or delivery.status != "delivering":
                return
            delivery.last_status_code = result.status_code
            delivery.last_error = result.error
            delivery.locked_until = None
            if result.ok:
                delivery.status = "delivered"
                delivery.delivered_at = now
                await session.execute(
                    update(WebhookEndpoint)
                    .where(WebhookEndpoint.id == delivery.endpoint_id)
                    .values(consecutive_failures=0, last_success_at=now)
                )
                return
            if delivery.attempts >= MAX_ATTEMPTS:
                delivery.status = "failed"
            else:
                delivery.status = "pending"
                delivery.next_attempt_at = now + BACKOFF[delivery.attempts - 1]
            endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id, with_for_update=True)
            if endpoint is None:
                return
            endpoint.consecutive_failures += 1
            endpoint.last_failure_at = now
            if endpoint.status == "active" and endpoint.consecutive_failures >= self.disable_after:
                endpoint.status = "disabled"
                endpoint.disabled_reason = (
                    f"Disabled after {endpoint.consecutive_failures} failed deliveries in a row."
                )
                await session.execute(
                    update(WebhookDelivery)
                    .where(
                        WebhookDelivery.endpoint_id == endpoint.id,
                        WebhookDelivery.status == "pending",
                    )
                    .values(status="cancelled", last_error="The endpoint was disabled.")
                )
                audit(
                    session,
                    workspace_id,
                    Actor("system", "webhooks", "owner"),
                    "webhook_endpoint.disabled",
                    target_type="webhook_endpoint",
                    target_id=endpoint.id,
                    reason=endpoint.disabled_reason,
                )
            logger.info(
                "webhook delivery %s attempt %d failed: %s",
                delivery_id,
                attempt_no,
                result.error,
                extra={"event": "webhook.delivery_failed", "attempt_no": attempt_no, "reason": result.error},
            )
