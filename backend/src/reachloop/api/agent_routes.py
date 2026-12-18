"""The agent API: what the voice agent may ask for and report about the one call it holds, and
the webhook Sarvam posts each call's result to.

Every route takes the per-attempt token the dialler issued, never an API key. The token names
the workspace and the attempt, so the agent can read and write only its own call. Sarvam's
result webhook is not signed: it carries the same token, echoed from the call's request.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ValidationError

from reachloop.agent.contract import AgentContext, CallResult, ToolRequest, ToolResponse
from reachloop.api.deps import (
    AgentRequest,
    Container,
    agent_request,
    agent_token_from_headers,
    authenticate_agent,
    container,
)
from reachloop.channels.sarvam_voice import ATTEMPT_ID, TOKEN, WEBHOOK_PATH, SarvamCallResult
from reachloop.domain.campaigns.spec import ToolName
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
# A dashboard tool may carry the call token in its body, under the agent variable's own name.
TOKEN_FIELD = TOKEN
BODY_CREDENTIALS = frozenset({TOKEN, ATTEMPT_ID})


class ResultAccepted(BaseModel):
    attempt_id: UUID
    system_outcome: str


@router.get("/attempts/{attempt_id}/context", response_model=AgentContext)
async def get_context(attempt_id: UUID, agent: Agent) -> AgentContext:
    async with agent.session() as session:
        return await agent.container.agent_calls.context(session, attempt_id, now=agent.now())


class ToolAnswer(ToolResponse):
    """A tool's answer, with `message`: what the model should read, as one JSON string. A Sarvam
    dashboard tool can hand the model this one field through its response template."""

    message: str


def _tool_arguments(body: Any) -> dict[str, Any] | None:
    """The arguments of a tool call: `{"arguments": {...}}` as the code tools send them, or the
    arguments themselves at the top level as a dashboard API tool may send them. The token and
    attempt id a dashboard tool may add to the body are not arguments. None if not an object."""
    if body is None:
        return {}
    if not isinstance(body, dict):
        return None
    rest = {key: value for key, value in body.items() if key not in BODY_CREDENTIALS}
    if set(rest) == {"arguments"} and isinstance(rest["arguments"], dict):
        return rest["arguments"]
    return rest


def _looks_unfilled(value: str) -> bool:
    """A variable the tool editor sent as text instead of its value, such as {{reachloop_token}}.
    A real token always starts with "agt.", so none of these can be one."""
    return "{{" in value or value.startswith(("@", "{", "$"))


async def _run_tool(
    c: Container,
    request: Request,
    name: str,
    path_attempt: str | None,
    authorization: str | None,
    x_reachloop_token: str | None,
) -> ToolAnswer:
    raw = await request.body()
    if len(raw) > MAX_ARGUMENT_BYTES + 1_024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The arguments are too long.")
    body: Any = None
    malformed = False
    try:
        body = json.loads(raw) if raw.strip() else None
    except ValueError:
        malformed = True  # refused below, once the caller is known
    token = agent_token_from_headers(authorization, x_reachloop_token)
    if token is None and isinstance(body, dict) and isinstance(body.get(TOKEN_FIELD), str):
        token = body[TOKEN_FIELD].strip()
    if token and _looks_unfilled(token):
        logger.warning(
            "agent tool %s sent its token as an unfilled variable; check the tool's headers",
            name[:40],
            extra={"event": "agent.tool_misconfigured", "tool": name[:40], "problem": "token_placeholder"},
        )
    agent = agent_request(c, token)
    attempt_id = agent.claims.attempt_id
    if path_attempt is not None:
        try:
            if UUID(path_attempt) != attempt_id:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "This token is for another call attempt.")
        except ValueError:
            # The tool's URL kept a variable unfilled, as Sarvam's dashboard tools do in a URL path:
            # the token names the attempt, so the call still runs, but the app should be fixed.
            logger.warning(
                "agent tool %s called with %r in place of the attempt id; use %s/tools/{name} instead",
                name[:40],
                path_attempt[:60],
                router.prefix,
                extra={"event": "agent.tool_misconfigured", "tool": name[:40], "problem": "url_placeholder"},
            )
    arguments = None if malformed else _tool_arguments(body)
    if arguments is None:
        response = ToolResponse(ok=False, error="Send the tool's arguments as one JSON object.")
    elif len(json.dumps(arguments, ensure_ascii=False).encode()) > MAX_ARGUMENT_BYTES:
        response = ToolResponse(ok=False, error="The arguments are too long.")
    else:
        tool = strip_nul(name)[:40]
        if tool not in ToolName._value2member_map_:
            logger.warning(
                "agent called %s, which is not a ReachLoop tool; the Sarvam app's tools do not match",
                tool,
                extra={"event": "agent.tool_misconfigured", "tool": tool, "problem": "unknown_tool"},
            )
        async with agent.session() as session:
            response = await c.agent_calls.run_tool(
                session, attempt_id, tool, ToolRequest(arguments=arguments).arguments, now=agent.now()
            )
        # The tool's name and whether it worked; its arguments hold what the caller said, so they
        # stay in tool_invocations, not in the logs.
        logger.info(
            "agent tool %s: %s",
            tool,
            "ok" if response.ok else response.error,
            extra={"event": "agent.tool", "tool": tool, "ok": response.ok, "reason": response.error},
        )
    return ToolAnswer(**response.model_dump(), message=json.dumps(response.for_model(), ensure_ascii=False))


@router.post("/tools/{name}", response_model=ToolAnswer)
async def call_tool_by_token(
    name: str,
    request: Request,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
    x_reachloop_token: Annotated[str | None, Header()] = None,
) -> ToolAnswer:
    """A tool call for the attempt its token names. For Sarvam's dashboard API tools, which can
    put an agent variable in a header or the body but not in the URL path."""
    return await _run_tool(c, request, name, None, authorization, x_reachloop_token)


@router.post("/attempts/{attempt_ref}/tools/{name}", response_model=ToolAnswer)
async def call_tool(
    attempt_ref: str,
    name: str,
    request: Request,
    c: Annotated[Container, Depends(container)],
    authorization: Annotated[str | None, Header()] = None,
    x_reachloop_token: Annotated[str | None, Header()] = None,
) -> ToolAnswer:
    """A tool call from the code tools (reachloop.agent.sarvam_tools), which fill in the attempt."""
    return await _run_tool(c, request, name, attempt_ref, authorization, x_reachloop_token)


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
