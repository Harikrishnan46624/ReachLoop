"""The agent API: what a voice agent job may ask for and report about the one call it holds.

Every route takes the per-attempt token the dialler issued, never an API key. The token names
the workspace and the attempt, so a job can read and write only its own call.
"""

from __future__ import annotations

import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from reachloop.agent.contract import AgentContext, CallResult, ToolRequest, ToolResponse
from reachloop.api.deps import AgentRequest, authenticate_agent

router = APIRouter(prefix="/v1/agent", tags=["agent"])

Agent = Annotated[AgentRequest, Depends(authenticate_agent)]

# A tool call's arguments are a few short fields; anything larger is a model gone wrong.
MAX_ARGUMENT_BYTES = 4_096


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
    async with agent.session() as session:
        return await agent.container.agent_calls.run_tool(
            session, attempt_id, name[:40], body.arguments, now=agent.now()
        )


@router.post("/attempts/{attempt_id}/result", response_model=ResultAccepted)
async def report_result(attempt_id: UUID, body: CallResult, agent: Agent) -> ResultAccepted:
    async with agent.session() as session:
        attempt = await agent.container.agent_calls.report(session, attempt_id, body, now=agent.now())
        return ResultAccepted(attempt_id=attempt.id, system_outcome=attempt.system_outcome or "")
