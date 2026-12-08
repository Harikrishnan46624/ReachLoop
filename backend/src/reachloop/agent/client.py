"""The agent job's client for the agent API.

Every tool is safe to call twice (bookings and opt-outs are idempotent on the attempt), so a
tool request is retried once if the connection failed. The final report is retried for about a
minute: losing it would leave the contact waiting until the dialler's stale-attempt sweep.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import httpx

from reachloop.agent.contract import AgentContext, CallResult, ToolResponse
from reachloop.domain.calls.results import SystemOutcome

logger = logging.getLogger("reachloop.agent")

TOOL_FAILED = ToolResponse(
    ok=False, error="The system did not answer. Say a counsellor will follow up on this."
)
REPORT_DELAYS = (0.5, 1, 2, 4, 8, 15, 30)


class ControlPlaneError(Exception):
    pass


class ControlPlane:
    def __init__(
        self,
        api_url: str,
        token: str,
        attempt_id: UUID,
        *,
        client: httpx.AsyncClient | None = None,
        tool_timeout: float = 3.0,
    ) -> None:
        self._base = f"{api_url.rstrip('/')}/v1/agent/attempts/{attempt_id}"
        self._headers = {"authorization": f"Bearer {token}"}
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._tool_timeout = tool_timeout
        self.attempt_id = attempt_id

    async def aclose(self) -> None:
        await self._client.aclose()

    async def context(self) -> AgentContext:
        last: Exception | None = None
        for delay in (0, 0.5, 1.5):
            await asyncio.sleep(delay)
            try:
                response = await self._client.get(f"{self._base}/context", headers=self._headers)
            except httpx.TransportError as exc:
                last = exc
                continue
            if response.status_code >= 500:
                last = ControlPlaneError(f"HTTP {response.status_code}")
                continue
            if response.status_code != 200:
                raise ControlPlaneError(f"context refused: HTTP {response.status_code}")
            return AgentContext.model_validate(response.json())
        raise ControlPlaneError(f"context unavailable: {last}")

    async def tool(self, name: str, arguments: dict[str, Any]) -> ToolResponse:
        for attempt in range(2):
            try:
                response = await self._client.post(
                    f"{self._base}/tools/{name}",
                    json={"arguments": arguments},
                    headers=self._headers,
                    timeout=self._tool_timeout,
                )
            except httpx.ConnectError:
                if attempt == 0:
                    continue
                return TOOL_FAILED
            except httpx.TransportError:
                return TOOL_FAILED  # it may have run: do not repeat a request that timed out
            if response.status_code == 200:
                return ToolResponse.model_validate(response.json())
            logger.warning("tool %s refused: HTTP %s", name, response.status_code)
            return TOOL_FAILED
        return TOOL_FAILED

    async def report(self, result: CallResult) -> bool:
        """Send the result. A refused report is sent once more in the simplest form the API takes."""
        fallbacks = [_fallback(result), _platform_failure(result)]
        body = result.model_dump(mode="json")
        for delay in (0, *REPORT_DELAYS):
            await asyncio.sleep(delay)
            try:
                response = await self._client.post(f"{self._base}/result", json=body, headers=self._headers)
            except httpx.TransportError as exc:
                logger.warning("result report failed (%s); retrying", type(exc).__name__)
                continue
            if response.status_code == 200:
                return True
            if response.status_code == 409:
                return True  # already recorded
            if response.status_code == 422 and fallbacks:
                logger.error("result refused: %s", response.text[:500])
                body = fallbacks.pop(0).model_dump(mode="json")
                continue
            if response.status_code < 500:
                logger.error("result refused: HTTP %s %s", response.status_code, response.text[:500])
                return False
        logger.error("result for attempt %s was not delivered", self.attempt_id)
        return False


def _fallback(result: CallResult) -> CallResult:
    """A conversation whose details the API refused still goes to the analyser with its transcript."""
    if result.transcript is not None and result.answered_at is not None:
        outcome = SystemOutcome.CONNECTED
    else:
        outcome = SystemOutcome.PLATFORM_FAILURE
    return result.model_copy(update={"system_outcome": outcome, "callback_at": None})


def _platform_failure(result: CallResult) -> CallResult:
    return CallResult(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=result.ended_at)
