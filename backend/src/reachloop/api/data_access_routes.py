"""Console routes for sharing data: data keys and webhook endpoints. Owners and admins only.

A data key is shown once, when it is created; afterwards only its prefix. A webhook's signing secret
is shown when the endpoint is created and when it is rotated. Every change is audited.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from reachloop.api.deps import ADMIN, RequestContext, require
from reachloop.db.models import ApiKey, DataEvent, WebhookDelivery, WebhookEndpoint
from reachloop.services import data_keys, webhooks
from reachloop.services.common import ServiceError
from reachloop.services.data_events import EVENT_DESCRIPTIONS, EVENT_TYPES, public_event_id

router = APIRouter(prefix="/v1", tags=["data sharing"])

Admin = Annotated[RequestContext, Depends(require(*ADMIN))]


# --- Catalogue ----------------------------------------------------------------------------------


class ScopeInfo(BaseModel):
    scope: str
    description: str
    sensitive: bool
    needs: str | None


class EventTypeOut(BaseModel):
    type: str
    scope: str
    description: str


class Catalogue(BaseModel):
    scopes: list[ScopeInfo]
    event_types: list[EventTypeOut]
    max_key_days: int
    data_api_url: str


@router.get(
    "/data-access/catalogue", response_model=Catalogue, summary="Scopes and event types to choose from"
)
async def catalogue(ctx: Admin) -> Catalogue:
    settings = ctx.container.settings
    return Catalogue(
        scopes=[
            ScopeInfo(
                scope=s,
                description=d,
                sensitive=s in data_keys.SENSITIVE_SCOPES,
                needs=data_keys.NEEDS.get(s),
            )
            for s, d in data_keys.SCOPES.items()
        ],
        event_types=[
            EventTypeOut(type=t, scope=s, description=EVENT_DESCRIPTIONS[t]) for t, s in EVENT_TYPES.items()
        ],
        max_key_days=settings.data_key_max_days,
        data_api_url=f"{settings.public_api_url.rstrip('/')}/v1/data",
    )


# --- Data keys ----------------------------------------------------------------------------------


class DataKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    purpose: str = Field(
        min_length=10,
        max_length=300,
        description="What the data is for and which system reads it, e.g. 'Nightly sync into our CRM'.",
    )
    scopes: list[str] = Field(min_length=1, max_length=20)
    expires_in_days: int = Field(90, ge=1, le=730)
    allowed_cidrs: list[str] = Field(default_factory=list, max_length=data_keys.MAX_CIDRS)


class DataKeyOut(BaseModel):
    id: UUID
    name: str
    purpose: str
    prefix: str = Field(description="The visible start of the key, to recognise it.")
    scopes: list[str]
    sensitive: bool
    allowed_cidrs: list[str]
    status: str = Field(description="active, expired or revoked")
    expires_at: datetime
    last_used_at: datetime | None
    created_by: str | None
    created_at: datetime
    revoked_at: datetime | None


class DataKeyCreated(DataKeyOut):
    key: str = Field(description="The full key. Shown once: store it in your secret manager now.")


def _key_out(key: ApiKey, now: datetime) -> DataKeyOut:
    return DataKeyOut(
        id=key.id,
        name=key.name,
        purpose=key.purpose or "",
        prefix=f"rld_{key.key_prefix}",
        scopes=list(key.scopes),
        sensitive=bool(data_keys.SENSITIVE_SCOPES.intersection(key.scopes)),
        allowed_cidrs=list(key.allowed_cidrs),
        status=data_keys.key_status(key, now),
        expires_at=key.expires_at or now,
        last_used_at=key.last_used_at,
        created_by=key.created_by,
        created_at=key.created_at,
        revoked_at=key.revoked_at,
    )


@router.get("/data-keys", response_model=list[DataKeyOut], summary="Data keys, newest first")
async def list_keys(ctx: Admin) -> list[DataKeyOut]:
    async with ctx.session() as session:
        keys = await data_keys.list_data_keys(session)
    now = ctx.now()
    return [_key_out(k, now) for k in keys]


@router.post(
    "/data-keys",
    response_model=DataKeyCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Create a data key; the full key is in this response only",
)
async def create_key(body: DataKeyIn, ctx: Admin, response: Response) -> DataKeyCreated:
    settings = ctx.container.settings
    async with ctx.session() as session:
        full, key = await data_keys.issue_data_key(
            session,
            ctx.actor,
            ctx.workspace_id,
            data_keys.NewDataKey(
                name=body.name,
                purpose=body.purpose,
                scopes=body.scopes,
                expires_in_days=body.expires_in_days,
                allowed_cidrs=body.allowed_cidrs,
            ),
            now=ctx.now(),
            max_days=settings.data_key_max_days,
            max_keys=settings.max_data_keys,
        )
    response.headers["Cache-Control"] = "no-store"
    return DataKeyCreated(**_key_out(key, ctx.now()).model_dump(), key=full)


@router.delete("/data-keys/{key_id}", response_model=DataKeyOut, summary="Revoke a data key at once")
async def revoke_key(key_id: UUID, ctx: Admin) -> DataKeyOut:
    async with ctx.session() as session:
        key = await data_keys.revoke_data_key(session, ctx.actor, ctx.workspace_id, key_id, now=ctx.now())
    return _key_out(key, ctx.now())


# --- Webhook endpoints --------------------------------------------------------------------------


class EndpointIn(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    description: str | None = Field(None, max_length=200)
    event_types: list[str] = Field(min_length=1, max_length=len(EVENT_TYPES) + 1)


class EndpointPatch(BaseModel):
    url: str | None = Field(None, min_length=8, max_length=500)
    description: str | None = Field(None, max_length=200)
    event_types: list[str] | None = Field(None, min_length=1, max_length=len(EVENT_TYPES) + 1)
    enabled: bool | None = None


class EndpointOut(BaseModel):
    id: UUID
    url: str
    description: str | None
    event_types: list[str]
    status: str
    disabled_reason: str | None
    consecutive_failures: int
    last_success_at: datetime | None
    last_failure_at: datetime | None
    secret_rotating_until: datetime | None
    created_by: str
    created_at: datetime


class EndpointWithSecret(EndpointOut):
    secret: str = Field(description="The signing secret. Shown now only: store it with your receiver.")


class DeliveryOut(BaseModel):
    id: UUID
    event_id: str
    event_type: str
    status: str
    attempts: int
    last_status_code: int | None
    last_error: str | None
    next_attempt_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime


class TestResult(BaseModel):
    ok: bool
    status_code: int | None
    error: str | None
    duration_ms: int


def _endpoint_out(endpoint: WebhookEndpoint, now: datetime) -> EndpointOut:
    rotating = endpoint.previous_secret_expires_at
    return EndpointOut(
        id=endpoint.id,
        url=endpoint.url,
        description=endpoint.description,
        event_types=list(endpoint.event_types),
        status=endpoint.status,
        disabled_reason=endpoint.disabled_reason,
        consecutive_failures=endpoint.consecutive_failures,
        last_success_at=endpoint.last_success_at,
        last_failure_at=endpoint.last_failure_at,
        secret_rotating_until=rotating if rotating is not None and rotating > now else None,
        created_by=endpoint.created_by,
        created_at=endpoint.created_at,
    )


@router.get("/webhook-endpoints", response_model=list[EndpointOut], summary="Webhook endpoints")
async def list_endpoints(ctx: Admin) -> list[EndpointOut]:
    async with ctx.session() as session:
        rows = (await session.scalars(select(WebhookEndpoint).order_by(WebhookEndpoint.created_at))).all()
    now = ctx.now()
    return [_endpoint_out(e, now) for e in rows]


@router.post(
    "/webhook-endpoints",
    response_model=EndpointWithSecret,
    status_code=status.HTTP_201_CREATED,
    summary="Add a webhook endpoint; the signing secret is in this response only",
)
async def create_endpoint(body: EndpointIn, ctx: Admin, response: Response) -> EndpointWithSecret:
    settings = ctx.container.settings
    async with ctx.session() as session:
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        endpoint, secret = await webhooks.create_endpoint(
            session,
            cipher,
            ctx.actor,
            ctx.workspace_id,
            url=body.url,
            description=body.description,
            event_types=body.event_types,
            allow_private=settings.webhook_allow_private_urls,
            max_endpoints=settings.max_webhook_endpoints,
        )
    response.headers["Cache-Control"] = "no-store"
    return EndpointWithSecret(**_endpoint_out(endpoint, ctx.now()).model_dump(), secret=secret)


@router.patch(
    "/webhook-endpoints/{endpoint_id}", response_model=EndpointOut, summary="Change or pause an endpoint"
)
async def update_endpoint(endpoint_id: UUID, body: EndpointPatch, ctx: Admin) -> EndpointOut:
    async with ctx.session() as session:
        endpoint = await webhooks.update_endpoint(
            session,
            ctx.actor,
            endpoint_id,
            url=body.url,
            description=body.description,
            event_types=body.event_types,
            enabled=body.enabled,
            allow_private=ctx.container.settings.webhook_allow_private_urls,
        )
    return _endpoint_out(endpoint, ctx.now())


@router.post(
    "/webhook-endpoints/{endpoint_id}/rotate-secret",
    response_model=EndpointWithSecret,
    summary="New signing secret; the old one also signs for 24 hours",
)
async def rotate_secret(endpoint_id: UUID, ctx: Admin, response: Response) -> EndpointWithSecret:
    async with ctx.session() as session:
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        endpoint, secret = await webhooks.rotate_secret(
            session, cipher, ctx.actor, endpoint_id, now=ctx.now()
        )
    response.headers["Cache-Control"] = "no-store"
    return EndpointWithSecret(**_endpoint_out(endpoint, ctx.now()).model_dump(), secret=secret)


@router.delete(
    "/webhook-endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove an endpoint"
)
async def delete_endpoint(endpoint_id: UUID, ctx: Admin) -> Response:
    async with ctx.session() as session:
        await webhooks.delete_endpoint(session, ctx.actor, endpoint_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/webhook-endpoints/{endpoint_id}/test",
    response_model=TestResult,
    summary="Send a signed ping now and report the receiver's answer",
)
async def test_endpoint(endpoint_id: UUID, ctx: Admin) -> TestResult:
    sender = ctx.container.webhook_sender
    if sender is None:
        raise ServiceError("webhooks_off", "Webhook sending is not configured.", status=503)
    async with ctx.session() as session:
        endpoint = await webhooks.get_endpoint(session, endpoint_id)
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        secrets_ = webhooks.signing_secrets(cipher, endpoint, ctx.now())
        url = endpoint.url
    body = webhooks.ping_body(ctx.workspace_id, endpoint_id, ctx.now())
    result = await sender.send(url, body, {"ReachLoop-Event-Type": "ping"}, secrets_)
    return TestResult(
        ok=result.ok, status_code=result.status_code, error=result.error, duration_ms=result.duration_ms
    )


@router.get(
    "/webhook-endpoints/{endpoint_id}/deliveries",
    response_model=list[DeliveryOut],
    summary="Recent deliveries to an endpoint, newest first",
)
async def list_deliveries(
    endpoint_id: UUID,
    ctx: Admin,
    status_filter: Annotated[
        str | None, Query(alias="status", pattern="^(pending|delivering|delivered|failed|cancelled)$")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[DeliveryOut]:
    query = (
        select(WebhookDelivery, DataEvent.type)
        .join(DataEvent, DataEvent.id == WebhookDelivery.event_id)
        .where(WebhookDelivery.endpoint_id == endpoint_id)
    )
    if status_filter is not None:
        query = query.where(WebhookDelivery.status == status_filter)
    async with ctx.session() as session:
        await webhooks.get_endpoint(session, endpoint_id)
        rows = (await session.execute(query.order_by(WebhookDelivery.created_at.desc()).limit(limit))).all()
    return [
        DeliveryOut(
            id=d.id,
            event_id=public_event_id(d.event_id),
            event_type=event_type,
            status=d.status,
            attempts=d.attempts,
            last_status_code=d.last_status_code,
            last_error=d.last_error,
            next_attempt_at=d.next_attempt_at if d.status == "pending" else None,
            delivered_at=d.delivered_at,
            created_at=d.created_at,
        )
        for d, event_type in rows
    ]
