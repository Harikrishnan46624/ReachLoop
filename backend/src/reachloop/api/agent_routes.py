"""The agent API: what the voice agent may ask for and report about the one call it holds, and
the webhook Sarvam posts each call's result to.

Every route takes the per-attempt token the dialler issued, never an API key. The token names
the workspace and the attempt, so the agent can read and write only its own call. Sarvam's
result webhook is not signed: it carries the same token, echoed from the call's request.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ValidationError

from reachloop.agent.contract import AgentContext, CallResult, ToolRequest, ToolResponse
from reachloop.api.deps import AgentRequest, Container, authenticate_agent, container
from reachloop.channels.sarvam_voice import WEBHOOK_PATH, SarvamCallResult
from reachloop.domain.text import strip_nul
from reachloop.observability.logs import bind
from reachloop.security.agent_tokens import InvalidAgentToken, verify_agent_token

logger = logging.getLogger("reachloop.agent")
router = APIRouter(prefix="/v1/agent", tags=["agent"])
webhooks = APIRouter(tags=["webhooks"])

Agent = Annotated[AgentRequest, Depends(authenticate_agent)]

# A tool call's arguments are a few short fields; anything larger is a model gone wrong.
MAX_ARGUMENT_BYTES = 4_096
# A call's result with its transcript: a long call is well under this.
MAX_RESULT_BYTES = 2_000_000


class ResultAccepted(BaseModel):
    attempt_id: UUID
    system_outcome: str


@router.get("/attempts/{attempt_id}/context", response_model=AgentContext)
async def get_context(attempt_id: UUID, agent: Agent) -> AgentContext:
    async with agent.session() as session:
        return await agent.container.agent_calls.context(session, attempt_id, now=agent.now())


@router.post("/attempts/{attempt_id}/tools/{name}", response_model=ToolResponse)
async def call_tool(attempt_id: UUID, name: str, body: ToolRequest, agent: Agent) -> ToolResponse:
    if len(json.dumps(body.arguments, ensure_ascii=False).encode()) > MAX_ARGUMENT_BYTES:
        return ToolResponse(ok=False, error="The arguments are too long.")
    tool = strip_nul(name)[:40]
    async with agent.session() as session:
        response = await agent.container.agent_calls.run_tool(
            session, attempt_id, tool, body.arguments, now=agent.now()
        )
    # The tool's name and whether it worked; its arguments hold what the caller said, so they stay
    # in tool_invocations, not in the logs.
    logger.info(
        "agent tool %s: %s",
        tool,
        "ok" if response.ok else response.error,
        extra={"event": "agent.tool", "tool": tool, "ok": response.ok, "reason": response.error},
    )
    return response


@router.post("/attempts/{attempt_id}/result", response_model=ResultAccepted)
async def report_result(attempt_id: UUID, body: CallResult, agent: Agent) -> ResultAccepted:
    async with agent.session() as session:
        attempt = await agent.container.agent_calls.report(session, attempt_id, body, now=agent.now())
        return ResultAccepted(attempt_id=attempt.id, system_outcome=attempt.system_outcome or "")


@webhooks.post(WEBHOOK_PATH, response_model=ResultAccepted)
async def receive_sarvam_call_result(
    request: Request, c: Annotated[Container, Depends(container)]
) -> ResultAccepted:
    """Sarvam's result for a call it placed. Accepted once per attempt; a repeat changes nothing."""
    body = await request.body()
    if len(body) > MAX_RESULT_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The result is too large.")
    try:
        payload = SarvamCallResult.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Not a Sarvam call result.") from None
    ref = payload.reachloop_ref()
    if ref is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The result carries no call token.")
    attempt_id, token = ref
    try:
        claims = verify_agent_token(c.settings.agent_token_key_bytes, token, now=c.clock())
    except InvalidAgentToken:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "The call token is not valid.") from None
    if claims.attempt_id != attempt_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This token is for another call attempt.")
    bind(workspace_id=claims.workspace_id, attempt_id=attempt_id, actor="sarvam")
    async with c.db.tenant(claims.workspace_id) as session:
        attempt = await c.agent_calls.sarvam_result(session, attempt_id, payload, now=c.clock())
        bind(campaign_id=attempt.campaign_id, contact_id=attempt.contact_id)
        logger.info(
            "call result for attempt %s: %s",
            attempt.id,
            attempt.system_outcome or "pending",
            extra={
                "event": "call.result",
                "system_outcome": attempt.system_outcome,
                "duration_s": payload.duration,
            },
        )
        return ResultAccepted(attempt_id=attempt.id, system_outcome=attempt.system_outcome or "")
