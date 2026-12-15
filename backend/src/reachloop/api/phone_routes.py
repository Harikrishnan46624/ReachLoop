"""v1 routes for the phone: test calls to the team's phones, and the inbound line people call.

Test calls are for development only (services/test_calls.py): they ring a number on
REACHLOOP_TEST_CALL_NUMBERS, which the console offers by position and shows masked.

The inbound line (services/inbound_calls.py) answers calls to the platform's number with one of
the workspace's campaigns. Sarvam's inbound deployment reaches two webhooks here:

* the on-start API, before the agent speaks. It carries the key in REACHLOOP_SARVAM_INBOUND_KEY
  and gets back the call's agent variables;
* the result, after the call ends. Sarvam does not sign it; it is accepted only with the
  attempt's token, which the on-start API set as an agent variable and Sarvam sends back.
"""

from __future__ import annotations

import hmac
import json
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, ValidationError

from reachloop.api.agent_routes import MAX_RESULT_BYTES, ResultAccepted
from reachloop.api.deps import ALL_ROLES, MANAGE_CAMPAIGNS, Container, RequestContext, container, require
from reachloop.channels.sarvam_voice import (
    ATTEMPT_ID,
    INBOUND_RESULT_PATH,
    INBOUND_START_PATH,
    TOKEN,
    SarvamInboundResult,
    inbound_numbers,
)
from reachloop.db.models import Campaign
from reachloop.domain.phone import normalize_phone
from reachloop.security.agent_tokens import InvalidAgentToken, verify_agent_token
from reachloop.services.common import ServiceError, conflict
from reachloop.services.dialler import DispatchError
from reachloop.services.inbound_calls import InboundCallService, LineStatus
from reachloop.services.test_calls import allowed_numbers

router = APIRouter(prefix="/v1", tags=["phone"])
webhooks = APIRouter(tags=["webhooks"])

Reader = Annotated[RequestContext, Depends(require(*ALL_ROLES))]
Manager = Annotated[RequestContext, Depends(require(*MANAGE_CAMPAIGNS))]

MAX_START_BYTES = 20_000


# --- Test calls ---------------------------------------------------------------------------------


class TestPhone(BaseModel):
    index: int
    masked: str


class TestCallSetup(BaseModel):
    available: bool
    reason: str | None  # why test calls are not available, when they are not
    from_number: str | None
    phones: list[TestPhone]


class TestCallIn(BaseModel):
    phone_index: int = Field(ge=0, le=50)
    name: str | None = Field(default=None, max_length=100)


class TestCallOut(BaseModel):
    attempt_id: UUID
    test_campaign_id: UUID
    version: int
    to_masked: str


def _team_phones(c: Container) -> list[str]:
    try:
        return sorted(allowed_numbers(c.settings))
    except ValueError:
        return []


@router.get("/test-calls", response_model=TestCallSetup)
async def test_call_setup(ctx: Manager) -> TestCallSetup:
    c = ctx.container
    settings = c.settings
    phones = _team_phones(c)
    reason = None
    if settings.env == "prod":
        reason = "Test calls are for development only."
    elif c.test_calls is None:
        reason = "Sarvam calling is not configured (the REACHLOOP_SARVAM_* settings)."
    elif not settings.platform_caller_number:
        reason = "ReachLoop has no calling number yet (REACHLOOP_PLATFORM_CALLER_NUMBER)."
    elif not phones:
        reason = "No team phones are listed in REACHLOOP_TEST_CALL_NUMBERS."
    region = settings.default_phone_region
    return TestCallSetup(
        available=reason is None,
        reason=reason,
        from_number=settings.platform_caller_number,
        phones=[TestPhone(index=i, masked=normalize_phone(p, region).masked) for i, p in enumerate(phones)],
    )


@router.post("/campaigns/{campaign_id}/test-calls", response_model=TestCallOut, status_code=201)
async def place_test_call(campaign_id: UUID, body: TestCallIn, ctx: Manager) -> TestCallOut:
    c = ctx.container
    if c.test_calls is None:
        raise conflict("test_calls_unavailable", "Test calls are not available on this server.")
    phones = _team_phones(c)
    if body.phone_index >= len(phones):
        raise conflict("number_not_allowed", "Choose one of the team phones listed.")
    try:
        call = await c.test_calls.place(
            ctx.workspace_id, campaign_id, phone=phones[body.phone_index], name=body.name, now=ctx.now()
        )
    except DispatchError as exc:
        raise ServiceError("call_not_placed", f"Sarvam did not place the call: {exc}", status=502) from None
    return TestCallOut(
        attempt_id=call.attempt_id,
        test_campaign_id=call.test_campaign_id,
        version=call.version,
        to_masked=call.to_masked,
    )


# --- The inbound line ---------------------------------------------------------------------------


class InboundLineOut(BaseModel):
    number_e164: str | None  # the number people call
    calling_configured: bool
    held_elsewhere: bool  # another workspace answers this number
    enabled: bool
    source_campaign_id: UUID | None = None
    source_campaign_name: str | None = None
    answer_campaign_id: UUID | None = None
    version: int | None = None
    enabled_by: str | None = None
    updated_at: datetime | None = None


class InboundLineIn(BaseModel):
    campaign_id: UUID


async def _line_out(ctx: RequestContext, line_status: LineStatus) -> InboundLineOut:
    out = InboundLineOut(
        number_e164=line_status.number_e164,
        calling_configured=line_status.calling_configured,
        held_elsewhere=line_status.held_elsewhere,
        enabled=line_status.line is not None,
    )
    line = line_status.line
    if line is None:
        return out
    async with ctx.session() as session:
        source = await session.get(Campaign, line.source_campaign_id)
        copy = await session.get(Campaign, line.answer_campaign_id)
    return out.model_copy(
        update={
            "source_campaign_id": line.source_campaign_id,
            "source_campaign_name": source.name if source else None,
            "answer_campaign_id": line.answer_campaign_id,
            "version": copy.current_version if copy else None,
            "enabled_by": line.enabled_by,
            "updated_at": line.updated_at,
        }
    )


def _inbound(ctx: RequestContext) -> InboundCallService:
    if ctx.container.inbound_calls is None:
        raise conflict("inbound_unavailable", "Incoming calls are not available on this server.")
    return ctx.container.inbound_calls


@router.get("/inbound-line", response_model=InboundLineOut)
async def get_inbound_line(ctx: Reader) -> InboundLineOut:
    service = _inbound(ctx)
    async with ctx.session() as session:
        line_status = await service.status(session, ctx.workspace_id)
    return await _line_out(ctx, line_status)


@router.put("/inbound-line", response_model=InboundLineOut)
async def answer_inbound_line(body: InboundLineIn, ctx: Manager) -> InboundLineOut:
    service = _inbound(ctx)
    async with ctx.session() as session:
        await service.answer_with(session, ctx.actor, ctx.workspace_id, body.campaign_id, now=ctx.now())
    async with ctx.session() as session:
        line_status = await service.status(session, ctx.workspace_id)
    return await _line_out(ctx, line_status)


@router.delete("/inbound-line", response_model=InboundLineOut)
async def switch_off_inbound_line(ctx: Manager) -> InboundLineOut:
    service = _inbound(ctx)
    async with ctx.session() as session:
        await service.switch_off(session, ctx.actor, ctx.workspace_id)
    async with ctx.session() as session:
        line_status = await service.status(session, ctx.workspace_id)
    return await _line_out(ctx, line_status)


# --- Sarvam's inbound webhooks ------------------------------------------------------------------


def _check_inbound_key(c: Container, header: str | None, query: str | None) -> None:
    expected = (
        c.settings.sarvam_inbound_key.get_secret_value().strip() if c.settings.sarvam_inbound_key else ""
    )
    given = (header or query or "").strip()
    if not expected:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Incoming calls are not set up.")
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "A valid inbound key is required.")


@webhooks.post(INBOUND_START_PATH)
async def start_inbound_call(
    request: Request,
    c: Annotated[Container, Depends(container)],
    x_reachloop_key: Annotated[str | None, Header()] = None,
    key: Annotated[str | None, Query(max_length=200)] = None,
) -> dict[str, str]:
    """Sarvam's on-start API for a call to an inbound line: the agent variables for the call."""
    _check_inbound_key(c, x_reachloop_key, key)
    raw = await request.body()
    if len(raw) > MAX_START_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The request is too large.")
    body: Any = {}
    if raw.strip():
        try:
            body = json.loads(raw)
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The body is not JSON.") from None
    query = {k: v for k, v in request.query_params.items() if k != "key"}
    caller, dialled = inbound_numbers(body, query)
    if c.inbound_calls is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Incoming calls are not set up.")
    return await c.inbound_calls.start_call(caller, dialled, now=c.clock())


class InboundIgnored(BaseModel):
    ignored: bool = True
    reason: str


@webhooks.post(INBOUND_RESULT_PATH, response_model=ResultAccepted | InboundIgnored)
async def receive_inbound_call_result(
    request: Request, c: Annotated[Container, Depends(container)]
) -> ResultAccepted | InboundIgnored:
    """Sarvam's result for a call to an inbound line. Accepted once per attempt."""
    body = await request.body()
    if len(body) > MAX_RESULT_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The result is too large.")
    try:
        payload = SarvamInboundResult.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Not a Sarvam inbound result.") from None
    variables = payload.final_agent_variables or {}
    if not variables.get(ATTEMPT_ID) and not variables.get(TOKEN):
        # A call the on-start API closed (no line, no credit): there is nothing to record.
        return InboundIgnored(reason="no_attempt")
    ref = payload.reachloop_ref()
    if ref is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The result carries no valid call token.")
    attempt_id, token = ref
    try:
        claims = verify_agent_token(c.settings.agent_token_key_bytes, token, now=c.clock())
    except InvalidAgentToken:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The call token is not valid.") from None
    if claims.attempt_id != attempt_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This token is for another call attempt.")
    async with c.db.tenant(claims.workspace_id) as session:
        attempt = await c.agent_calls.sarvam_result(
            session, attempt_id, payload.as_call_result(), now=c.clock()
        )
        return ResultAccepted(attempt_id=attempt.id, system_outcome=attempt.system_outcome or "")
