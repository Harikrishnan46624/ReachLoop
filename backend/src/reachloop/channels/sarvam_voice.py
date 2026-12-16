"""Sarvam Voice Agents: place an outbound call, and read the result Sarvam posts back.

The voice agent runs on Sarvam (apps.sarvam.ai). For each call the dialler sends one Instant
Outbound request with the Sarvam app and its committed version, the telephony connection and the
number to call from, the contact's number, the approved opening line, and the agent variables the
app's prompt and tools read (AGENT_VARIABLES). When the call ends, Sarvam posts the result to the
webhook URL in the request and echoes the metadata we put there.

Instant Outbound webhooks are not signed. The metadata therefore carries this attempt's agent
token, and the webhook accepts a result only with a valid token for the attempt it names.

    POST {base}/api/outbounds/v1/orgs/{org}/workspaces/{workspace}/outbounds   (X-API-Key)

(docs.sarvam.ai/voice-agents/api/instant-outbound/create and .../webhook-payload)

Placing a call is not idempotent: a request is sent again only when the connection was refused,
so the request certainly did not reach Sarvam. Any other failure is reported to the dialler,
which records a platform failure and tries the contact again a few minutes later.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.agent.contract import AgentContext
from reachloop.config import Settings
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.languages import Language
from reachloop.domain.text import strip_nul

logger = logging.getLogger("reachloop.dialler")

WEBHOOK_PATH = "/v1/webhooks/sarvam/calls"
# Incoming calls (services/inbound_calls.py): Sarvam's inbound deployment calls the on-start API
# before the agent speaks and posts each call's result to the inbound webhook.
INBOUND_START_PATH = "/v1/webhooks/sarvam/inbound/start"
INBOUND_RESULT_PATH = "/v1/webhooks/sarvam/inbound"

# The names Sarvam uses for the starting language of a call.
LANGUAGE_NAMES: dict[Language, str] = {
    Language.ENGLISH: "English",
    Language.HINDI: "Hindi",
    Language.MALAYALAM: "Malayalam",
    Language.TAMIL: "Tamil",
    Language.TELUGU: "Telugu",
    Language.KANNADA: "Kannada",
    Language.MARATHI: "Marathi",
    Language.BENGALI: "Bengali",
    Language.GUJARATI: "Gujarati",
    Language.PUNJABI: "Punjabi",
    Language.ODIA: "Odia",
}

# Agent variables the Sarvam app must declare. Its prompt is {{call_instructions}}: the
# instructions ReachLoop builds from the campaign, its knowledge pack and the contact. The tools
# (reachloop.agent.sarvam_tools) read the reachloop_* variables to reach the agent API.
CALL_INSTRUCTIONS = "call_instructions"
CONTACT_NAME = "contact_name"
API_URL = "reachloop_api_url"
ATTEMPT_ID = "reachloop_attempt_id"
TOKEN = "reachloop_token"
# The approved opening line and its language. The app's first message must be {{opening_line}}:
# Sarvam ignored the outbound first-message override on every live call (Dec 2026) and spoke the
# app's own greeting instead, so both outbound calls and the on-start API of an incoming call
# set these variables.
OPENING_LINE = "opening_line"
OPENING_LANGUAGE = "opening_language"
AGENT_VARIABLES = (
    CALL_INSTRUCTIONS,
    CONTACT_NAME,
    API_URL,
    ATTEMPT_ID,
    TOKEN,
    OPENING_LINE,
    OPENING_LANGUAGE,
)

# A failed call whose reason names Sarvam's or the carrier's side, not the number: tried again
# without using one of the contact's attempts.
_PROVIDER_FAILURE = re.compile(
    r"rate.?limit|internal|provider error|server error|timed? ?out|timeout|unavailable|capacity",
    re.IGNORECASE,
)


# How a failed dial's reason reads when the number itself does not exist or is not in service.
_DEAD_NUMBER = re.compile(
    r"invalid (phone )?number|number (does not|doesn'?t) exist|unallocated|not in service|"
    r"no such number|number not found|wrong number format|\b(404|484|604)\b",
    re.IGNORECASE,
)


def number_not_in_service(status: str, failure_reason: str | None) -> bool:
    """True when Sarvam reports a failed dial because the number cannot exist."""
    return status.strip().lower() == "failed" and bool(failure_reason and _DEAD_NUMBER.search(failure_reason))


class SarvamCallError(Exception):
    """Sarvam did not accept the call. The message names the cause, never the phone numbers."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status  # the HTTP status of a refusal, when Sarvam answered

    @property
    def account_refused(self) -> bool:
        """The key or the credit was turned away, so every other call would be refused too."""
        return self.status in (401, 402, 403)


def outbound_request(
    context: AgentContext, token: str, *, app_id: str, app_version: int, api_url: str
) -> dict[str, Any]:
    """The Instant Outbound request body for one call attempt."""
    if not context.caller_number or not context.connection_id:
        raise SarvamCallError("no calling number on a Sarvam connection for this call")
    language = LANGUAGE_NAMES.get(Language(context.opening_language), "English")
    return {
        "app_config": {
            "app_id": app_id,
            "app_version": app_version,
            "app_type": "agent",
            "connection_config": {
                "connection_id": context.connection_id,
                "agent_phone_number": context.caller_number,
            },
            "agent_variables": {
                CALL_INSTRUCTIONS: context.instructions,
                CONTACT_NAME: context.contact_name or "",
                API_URL: api_url,
                ATTEMPT_ID: str(context.attempt_id),
                TOKEN: token,
                OPENING_LINE: context.opening_text,
                OPENING_LANGUAGE: language,
            },
            # The disclosure line is spoken first and verbatim, in the contact's language. The
            # override is kept as well, for when Sarvam starts honouring it.
            "app_overrides": {"initial_bot_message": context.opening_text, "initial_language_name": language},
        },
        "user_config": {"user_phone_number": context.call_to},
        "webhook_config": {
            "url": f"{api_url}{WEBHOOK_PATH}",
            "metadata": {ATTEMPT_ID: str(context.attempt_id), TOKEN: token},
        },
    }


class SarvamVoiceClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        org_id: str,
        workspace_id: str,
        app_id: str,
        app_version: int,
        public_api_url: str,
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = (
            f"{base_url.rstrip('/')}/api/outbounds/v1/orgs/{org_id}/workspaces/{workspace_id}/outbounds"
        )
        self._headers = {"X-API-Key": api_key}
        self._app_id = app_id
        self._app_version = app_version
        self._api_url = public_api_url.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0))

    @classmethod
    def from_settings(
        cls, settings: Settings, *, client: httpx.AsyncClient | None = None
    ) -> SarvamVoiceClient:
        if not settings.sarvam_calling_configured:
            raise ValueError("Sarvam calling is not configured: see the sarvam_* settings")
        assert settings.sarvam_agents_api_key is not None
        return cls(
            base_url=settings.sarvam_agents_url,
            api_key=settings.sarvam_agents_api_key.get_secret_value().strip(),
            org_id=settings.sarvam_org_id or "",
            workspace_id=settings.sarvam_workspace_id or "",
            app_id=settings.sarvam_app_id or "",
            app_version=settings.sarvam_app_version or 1,
            public_api_url=settings.public_api_url,
            timeout=settings.sarvam_call_timeout_seconds,
            client=client,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def place_call(self, context: AgentContext, token: str) -> str:
        """Ask Sarvam to place the call; returns Sarvam's attempt id. Raises SarvamCallError."""
        body = outbound_request(
            context, token, app_id=self._app_id, app_version=self._app_version, api_url=self._api_url
        )
        response: httpx.Response | None = None
        for _ in range(2):
            try:
                response = await self._client.post(self._url, json=body, headers=self._headers)
                break
            except httpx.ConnectError:  # refused before sending: safe to send again
                continue
            except httpx.HTTPError as exc:  # it may have reached Sarvam: never sent twice
                raise SarvamCallError(f"no answer from Sarvam: {type(exc).__name__}") from exc
        if response is None:
            raise SarvamCallError("Sarvam unreachable: the connection was refused")
        if response.status_code != 200:
            raise SarvamCallError(
                f"Sarvam refused the call: HTTP {response.status_code}{_problems(response)}",
                status=response.status_code,
            )
        try:
            provider_attempt = str(response.json()["attempt_id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise SarvamCallError("Sarvam accepted the call but returned no attempt_id") from exc
        logger.info(
            "Sarvam placing attempt %s as %s",
            context.attempt_id,
            provider_attempt,
            extra={"event": "call.provider_accepted", "provider_attempt_id": provider_attempt},
        )
        return provider_attempt


_DIGIT_RUN = re.compile(r"\d[\d\s-]{4,}\d")


def _problems(response: httpx.Response) -> str:
    """Why a request was refused, never a phone number.

    A field-list refusal names the fields only (their values may hold a number). Sarvam's own
    refusals ({"error": {"message", "data": {"details"}}}) are kept as text, with every run of
    digits that could be a number masked: "agent variables ... not found" is only readable there.
    """
    try:
        body = response.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    detail = body.get("detail")
    if isinstance(detail, list):
        fields = [".".join(str(p) for p in d.get("loc", [])) for d in detail if isinstance(d, dict)]
        return f" ({', '.join(f for f in fields if f)[:300]})" if fields else ""
    error = body.get("error")
    parts: list[str] = []
    if isinstance(error, dict):
        data = error.get("data")
        parts = [
            str(text)
            for text in (error.get("message"), data.get("details") if isinstance(data, dict) else None)
            if text
        ]
    elif isinstance(detail, str):
        parts = [detail]
    if not parts:
        return ""
    return f" ({_DIGIT_RUN.sub('<number>', ': '.join(parts))[:300]})"


# --- The result webhook ----------------------------------------------------------------------


class _Vendor(BaseModel):
    # Sarvam may add fields; only the ones read here are checked.
    model_config = ConfigDict(extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _storable(cls, data: Any) -> Any:
        return strip_nul(data)


class SarvamTurn(_Vendor):
    role: str = Field(max_length=20)
    en_text: str = Field(default="", max_length=8000)  # Sarvam's English rendering of the turn


class SarvamWebhookConfig(_Vendor):
    url: str | None = None
    metadata: dict[str, Any] | None = None


class SarvamCallResult(_Vendor):
    """What Sarvam posts when an Instant Outbound call ends, answered or not."""

    attempt_id: str = Field(max_length=200)
    status: str = Field(max_length=40)  # connected, no_answer, busy or failed
    app_id: str | None = Field(default=None, max_length=200)
    app_version: int | None = None
    duration: float | None = Field(default=None, ge=0, le=86_400)  # seconds; None when not connected
    interaction_id: str | None = Field(default=None, max_length=200)
    failure_reason: str | None = Field(default=None, max_length=2000)
    final_agent_variables: dict[str, Any] | None = None
    webhook_config: SarvamWebhookConfig | None = None
    interaction_transcript: list[SarvamTurn] | None = Field(default=None, max_length=1000)

    def reachloop_ref(self) -> tuple[UUID, str] | None:
        """The attempt id and token we sent in the webhook metadata, if Sarvam echoed them."""
        metadata = (self.webhook_config.metadata if self.webhook_config else None) or {}
        attempt, token = metadata.get(ATTEMPT_ID), metadata.get(TOKEN)
        if not isinstance(attempt, str) or not isinstance(token, str):
            return None
        try:
            return UUID(attempt), token
        except ValueError:
            return None


def system_outcome_for_status(status: str, failure_reason: str | None) -> SystemOutcome:
    """The system outcome of a call Sarvam reports. A connected call's final outcome also
    depends on its tool calls (see conversation_outcome); this returns CONNECTED for it."""
    match status.strip().lower():
        case "connected":
            return SystemOutcome.CONNECTED
        case "no_answer":
            return SystemOutcome.NO_ANSWER
        case "busy":
            return SystemOutcome.BUSY
        case "failed":
            # A number that cannot be reached (invalid, NDNC, switched off) uses an attempt, so it
            # stops being dialled; a failure on Sarvam's or the carrier's side does not.
            if failure_reason and _PROVIDER_FAILURE.search(failure_reason):
                return SystemOutcome.TRUNK_FAILURE
            return SystemOutcome.NO_ANSWER
    return SystemOutcome.PLATFORM_FAILURE


# --- Incoming calls ----------------------------------------------------------------------------

# Sarvam does not document the on-start request, so the numbers are read from the field names its
# webhooks and telephony use, at the top level or one object down, and from the query string.
_CALLER_KEYS = (
    "user_phone_number",
    "caller_number",
    "caller",
    "from_number",
    "from",
    "customer_phone_number",
)
_DIALLED_KEYS = ("agent_phone_number", "called_number", "dialled_number", "to_number", "to")


def _find(data: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    layers = [data, *(v for v in data.values() if isinstance(v, dict))]
    for layer in layers:
        for key in keys:
            value = strip_nul(layer.get(key))
            if isinstance(value, str | int) and str(value).strip():
                return str(value).strip()[:40]
    return None


def inbound_numbers(body: Any, query: dict[str, str]) -> tuple[str | None, str | None]:
    """The caller's number and the number they dialled, from an on-start request."""
    data = {**query, **body} if isinstance(body, dict) else dict(query)
    return _find(data, _CALLER_KEYS), _find(data, _DIALLED_KEYS)


class SarvamInboundResult(_Vendor):
    """What Sarvam posts when a call to an inbound deployment ends. It names no status: a call
    the agent answered for any time at all is connected."""

    interaction_id: str = Field(max_length=200)
    app_id: str | None = Field(default=None, max_length=200)
    app_version: int | None = None
    deployment_id: str | None = Field(default=None, max_length=200)
    duration: float | None = Field(default=None, ge=0, le=86_400)
    final_agent_variables: dict[str, Any] | None = None
    interaction_transcript: list[SarvamTurn] | None = Field(default=None, max_length=1000)

    def reachloop_ref(self) -> tuple[UUID, str] | None:
        """The attempt id and token the on-start API set as agent variables, if they are there."""
        variables = self.final_agent_variables or {}
        attempt, token = variables.get(ATTEMPT_ID), variables.get(TOKEN)
        if not isinstance(attempt, str) or not isinstance(token, str) or not token:
            return None
        try:
            return UUID(attempt), token
        except ValueError:
            return None

    def as_call_result(self) -> SarvamCallResult:
        return SarvamCallResult(
            attempt_id=self.interaction_id,
            status="connected" if (self.duration or 0) > 0 else "no_answer",
            app_id=self.app_id,
            app_version=self.app_version,
            duration=self.duration,
            interaction_id=self.interaction_id,
            final_agent_variables=self.final_agent_variables,
            interaction_transcript=self.interaction_transcript,
        )
