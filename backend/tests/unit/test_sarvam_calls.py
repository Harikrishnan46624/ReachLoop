"""Calls through Sarvam Voice Agents: the request that places a call, the result webhook's
payload and the outcome of each status. The agent's tools are in test_sarvam_tools.py."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import httpx
import pytest

from reachloop.agent.contract import AgentContext, CallLimits
from reachloop.channels.sarvam_voice import (
    AGENT_VARIABLES,
    WEBHOOK_PATH,
    SarvamCallError,
    SarvamCallResult,
    SarvamVoiceClient,
    outbound_request,
    system_outcome_for_status,
)
from reachloop.domain.calls.results import SystemOutcome
from tests.factories import NOW

ATTEMPT = uuid.uuid4()
TOKEN = "agt.body.signature"


def context(**changes) -> AgentContext:
    base = {
        "attempt_id": ATTEMPT,
        "call_to": "+919810000001",
        "contact_name": "Ramesh Nair",
        "caller_number": "+918064271393",
        "connection_id": "conn_platform",
        "opening_language": "hi-IN",
        "opening_text": "Namaste, main Asha bol rahi hoon, Greenfield Academy ki virtual assistant.",
        "languages": ["hi-IN", "en-IN"],
        "instructions": "You are Asha...",
        "prompt_ref": "voice_agent@1.1.0",
        "prompt_sha256": "0" * 64,
        "tools": [],
        "limits": CallLimits(),
        "grounding_sources": [],
        "farewell": {},
        "subject_is_minor": False,
        "expires_at": NOW + timedelta(minutes=30),
    }
    return AgentContext(**{**base, **changes})


def client(handler) -> SarvamVoiceClient:
    return SarvamVoiceClient(
        base_url="https://apps.sarvam.test/",
        api_key="sk-agents",
        org_id="org1",
        workspace_id="ws1",
        app_id="reachloop-agent",
        app_version=3,
        public_api_url="https://api.reachloop.test/",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


# --- Placing a call --------------------------------------------------------------------------


def test_the_request_carries_the_opening_line_the_number_and_the_attempts_token():
    body = outbound_request(context(), TOKEN, app_id="app", app_version=3, api_url="https://api.test")
    app = body["app_config"]
    assert (app["app_id"], app["app_version"]) == ("app", 3)
    assert app["connection_config"] == {
        "connection_id": "conn_platform",
        "agent_phone_number": "+918064271393",
    }
    assert app["app_overrides"]["initial_bot_message"].startswith("Namaste, main Asha")
    assert app["app_overrides"]["initial_language_name"] == "Hindi"
    assert set(app["agent_variables"]) == set(AGENT_VARIABLES)
    assert app["agent_variables"]["call_instructions"] == "You are Asha..."
    assert app["agent_variables"]["contact_name"] == "Ramesh Nair"
    assert app["agent_variables"]["reachloop_token"] == TOKEN
    # The app's first message is {{opening_line}}: the same line as the override, never Sarvam's own.
    assert app["agent_variables"]["opening_line"] == app["app_overrides"]["initial_bot_message"]
    assert app["agent_variables"]["opening_language"] == "Hindi"
    assert body["user_config"] == {"user_phone_number": "+919810000001"}
    assert body["webhook_config"]["url"] == f"https://api.test{WEBHOOK_PATH}"
    assert body["webhook_config"]["metadata"] == {
        "reachloop_attempt_id": str(ATTEMPT),
        "reachloop_token": TOKEN,
    }

    nameless = outbound_request(context(contact_name=None), TOKEN, app_id="a", app_version=1, api_url="u")
    assert nameless["app_config"]["agent_variables"]["contact_name"] == ""
    with pytest.raises(SarvamCallError, match="no calling number"):
        outbound_request(context(connection_id=None), TOKEN, app_id="a", app_version=1, api_url="u")


async def test_a_call_is_placed_with_the_api_key_and_returns_sarvams_attempt_id():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"attempt_id": "sarvam-1"})

    assert await client(handler).place_call(context(), TOKEN) == "sarvam-1"
    [request] = seen
    assert str(request.url) == "https://apps.sarvam.test/api/outbounds/v1/orgs/org1/workspaces/ws1/outbounds"
    assert request.headers["X-API-Key"] == "sk-agents"
    sent = json.loads(request.content)
    assert sent["webhook_config"]["url"] == f"https://api.reachloop.test{WEBHOOK_PATH}"


async def test_a_call_is_sent_again_only_when_the_connection_was_refused():
    calls: list[int] = []

    def refused_once(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"attempt_id": "sarvam-2"})

    assert await client(refused_once).place_call(context(), TOKEN) == "sarvam-2"
    assert len(calls) == 2

    timeouts: list[int] = []

    def slow(request: httpx.Request) -> httpx.Response:
        timeouts.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(SarvamCallError, match="no answer"):
        await client(slow).place_call(context(), TOKEN)
    assert len(timeouts) == 1  # the call may have been placed: never dialled twice


async def test_a_refused_call_names_the_fields_but_not_their_values():
    def invalid(request: httpx.Request) -> httpx.Response:
        detail = [
            {"loc": ["body", "user_config", "user_phone_number"], "msg": "bad +919810000001", "type": "x"}
        ]
        return httpx.Response(422, json={"detail": detail})

    with pytest.raises(SarvamCallError) as refused:
        await client(invalid).place_call(context(), TOKEN)
    assert "HTTP 422" in str(refused.value) and "body.user_config.user_phone_number" in str(refused.value)
    assert "9810000001" not in str(refused.value)

    def undeclared(request: httpx.Request) -> httpx.Response:
        details = (
            "Agent variables '{'opening_line'}' not found in app 'REACHLOOP-9810000001' for +91 98100 00001"
        )
        error = {"message": "(422) Invalid Parameter", "code": 422, "data": {"details": details}}
        return httpx.Response(422, json={"error": error})

    with pytest.raises(SarvamCallError) as refused:
        await client(undeclared).place_call(context(), TOKEN)
    reason = str(refused.value)
    assert "Invalid Parameter" in reason and "'opening_line'" in reason and "not found" in reason
    assert "9810000001" not in reason and "98100" not in reason and "<number>" in reason

    for status, account in ((401, True), (402, True), (403, True), (422, False), (500, False)):
        with pytest.raises(SarvamCallError) as refused:
            await client(lambda _, code=status: httpx.Response(code, json={})).place_call(context(), TOKEN)
        assert refused.value.account_refused is account

    with pytest.raises(SarvamCallError, match="no attempt_id"):
        await client(lambda _: httpx.Response(200, json={})).place_call(context(), TOKEN)


# --- The result webhook ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "reason", "outcome"),
    [
        ("connected", None, SystemOutcome.CONNECTED),
        ("no_answer", None, SystemOutcome.NO_ANSWER),
        ("busy", None, SystemOutcome.BUSY),
        ("failed", "exotel: Phone number is registered under TRAI NDNC", SystemOutcome.NO_ANSWER),
        ("failed", "TelephonyProvider: Rate Limit Exceeded", SystemOutcome.TRUNK_FAILURE),
        ("failed", None, SystemOutcome.NO_ANSWER),
        ("something_new", None, SystemOutcome.PLATFORM_FAILURE),
    ],
)
def test_each_sarvam_status_has_a_system_outcome(status, reason, outcome):
    assert system_outcome_for_status(status, reason) is outcome


def test_the_webhook_payload_gives_back_the_attempt_and_token_we_sent():
    payload = SarvamCallResult.model_validate(
        {
            "attempt_id": "sarvam-1",
            "status": "connected",
            "duration": 42.5,
            "interaction_id": "20261208/abc",
            "new_field_sarvam_added": {"ignored": True},
            "webhook_config": {
                "url": "https://api.test/v1/webhooks/sarvam/calls",
                "metadata": {"reachloop_attempt_id": str(ATTEMPT), "reachloop_token": TOKEN},
            },
            "interaction_transcript": [
                {"role": "agent", "en_text": "Hello"},
                {"role": "user", "en_text": "Hi"},
            ],
        }
    )
    assert payload.reachloop_ref() == (ATTEMPT, TOKEN)
    assert [t.role for t in payload.interaction_transcript or []] == ["agent", "user"]
    assert SarvamCallResult(attempt_id="x", status="busy").reachloop_ref() is None
    bad = SarvamCallResult(
        attempt_id="x",
        status="busy",
        webhook_config={"metadata": {"reachloop_attempt_id": "not-a-uuid", "reachloop_token": TOKEN}},
    )
    assert bad.reachloop_ref() is None
