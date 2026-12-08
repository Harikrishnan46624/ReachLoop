"""The WhatsApp Cloud API adapter, inbound reply rules, agent tokens, billing and the agent's client."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from reachloop.agent.client import TOOL_FAILED, ControlPlane
from reachloop.agent.contract import CallResult
from reachloop.channels.whatsapp import ChannelError, TemplateMessage, WhatsAppCredentials
from reachloop.channels.whatsapp_cloud import (
    CloudApiWhatsAppSender,
    InboundMessage,
    StatusEvent,
    parse_webhook,
    valid_signature,
)
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.replies import ReplyAction, classify_reply, next_status
from reachloop.security.agent_tokens import InvalidAgentToken, issue_agent_token, verify_agent_token
from reachloop.services.billing import call_charge
from reachloop.services.whatsapp_accounts import our_language
from tests.factories import NOW, make_transcript

# --- WhatsApp Cloud API ----------------------------------------------------------------------

CREDENTIALS = WhatsAppCredentials("1065550001", "EAAG-test-token")


def _message(**changes) -> TemplateMessage:
    base = {
        "to_e164": "+919810000001",
        "template": "visit_confirmation",
        "language": "en-IN",
        "category": "utility",
        "parameters": {"contact_name": "Ramesh", "visit_time": "Sat 12 Dec, 10:30 AM"},
        "idempotency_key": "job-1:visit_confirmation",
        "credentials": CREDENTIALS,
    }
    return TemplateMessage(**{**base, **changes})


def _sender(handler) -> CloudApiWhatsAppSender:
    return CloudApiWhatsAppSender(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_a_template_send_uses_named_parameters_and_returns_the_message_id():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"messages": [{"id": "wamid.ABC"}]})

    receipt = await _sender(handler).send_template(_message())
    assert receipt.provider_message_id == "wamid.ABC"
    assert seen["url"] == "https://graph.facebook.com/v23.0/1065550001/messages"
    assert seen["auth"] == "Bearer EAAG-test-token"
    body = seen["body"]
    assert body["to"] == "919810000001" and body["template"]["language"] == {"code": "en"}
    assert body["biz_opaque_callback_data"] == "job-1:visit_confirmation"
    parameters = body["template"]["components"][0]["parameters"]
    assert {"type": "text", "parameter_name": "contact_name", "text": "Ramesh"} in parameters


@pytest.mark.parametrize(
    ("response", "code", "retryable"),
    [
        (httpx.Response(429, json={}), "rate_limited", True),
        (httpx.Response(503, text="busy"), "provider_error_503", False),
        (httpx.Response(400, json={"error": {"code": 132001}}), "whatsapp_error_132001", False),
        (httpx.Response(200, json={"unexpected": True}), "delivery_unknown", False),
    ],
)
async def test_only_certainly_unsent_requests_are_retryable(response, code, retryable):
    with pytest.raises(ChannelError) as caught:
        await _sender(lambda _: response).send_template(_message())
    assert (caught.value.code, caught.value.retryable) == (code, retryable)


async def test_connection_refused_is_retryable_but_a_timeout_is_not():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    def time_out(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ChannelError) as caught:
        await _sender(refuse).send_template(_message())
    assert caught.value.retryable
    with pytest.raises(ChannelError) as caught:
        await _sender(time_out).send_template(_message())
    assert (caught.value.code, caught.value.retryable) == ("delivery_unknown", False)
    with pytest.raises(ChannelError, match="whatsapp_account_missing"):
        await _sender(refuse).send_template(_message(credentials=None))


async def test_template_sync_follows_pages_and_reads_named_variables():
    pages = {
        None: {
            "data": [
                {
                    "name": "visit_confirmation",
                    "language": "en",
                    "status": "APPROVED",
                    "category": "UTILITY",
                    "id": "111",
                    "components": [{"type": "BODY", "text": "Hi {{contact_name}}, see you {{visit_time}}."}],
                }
            ],
            "paging": {"next": "https://graph.facebook.com/v23.0/next-page"},
        },
        "next-page": {
            "data": [{"name": "thank_you", "language": "hi", "status": "REJECTED", "category": "MARKETING"}]
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        key = "next-page" if request.url.path.endswith("next-page") else None
        return httpx.Response(200, json=pages[key])

    templates = await _sender(handler).list_templates("2000001", CREDENTIALS)
    assert [(t.name, t.status, t.category) for t in templates] == [
        ("visit_confirmation", "approved", "utility"),
        ("thank_you", "rejected", "marketing"),
    ]
    assert templates[0].body_parameters == ["contact_name", "visit_time"]
    assert our_language("en") == "en-IN" and our_language("en_US") == "en-US"


def test_webhook_signature_is_the_hmac_of_the_raw_body():
    body = b'{"entry": []}'
    good = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
    assert valid_signature(b"app-secret", body, good)
    assert not valid_signature(b"app-secret", body + b" ", good)
    assert not valid_signature(b"app-secret", body, None)
    assert not valid_signature(b"other", body, good)


def webhook(*, statuses=(), messages=()) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "2000001",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "1065550001"},
                            "statuses": list(statuses),
                            "messages": list(messages),
                        },
                    }
                ],
            }
        ],
    }


def test_webhooks_parse_into_status_events_and_messages():
    payload = webhook(
        statuses=[{"id": "wamid.A", "status": "read", "timestamp": "1765170000"}],
        messages=[
            {
                "id": "wamid.B",
                "from": "919810000001",
                "timestamp": "1765170100",
                "type": "text",
                "text": {"body": "STOP"},
            },
            {
                "id": "wamid.C",
                "from": "919810000002",
                "timestamp": "1765170200",
                "type": "button",
                "button": {"text": "Call me back", "payload": "call_me_back"},
                "context": {"id": "wamid.A"},
            },
            {"id": "wamid.D", "from": "919810000003", "timestamp": "1765170300", "type": "sticker"},
        ],
    )
    status, text, button, sticker = parse_webhook(payload)
    assert isinstance(status, StatusEvent) and status.external_id == "status:wamid.A:read"
    assert isinstance(text, InboundMessage) and text.from_e164 == "+919810000001" and text.text == "STOP"
    assert button.payload == "call_me_back" and button.context_message_id == "wamid.A"
    assert sticker.kind == "other"
    assert list(parse_webhook({"entry": [{"changes": [{"field": "account_update"}]}]})) == []


# --- Reply rules -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "text", "payload", "action"),
    [
        ("text", "STOP", None, ReplyAction.OPT_OUT),
        ("text", "  Stop calling!! ", None, ReplyAction.OPT_OUT),
        ("text", "बंद करें", None, ReplyAction.OPT_OUT),
        ("text", "please don't stop sending updates", None, ReplyAction.FREE_TEXT),
        ("button", "Stop promotions", "STOP", ReplyAction.OPT_OUT),
        ("button", "Call me back", "call_me_back", ReplyAction.CALL_ME_BACK),
        ("interactive", "Call me back", None, ReplyAction.CALL_ME_BACK),
        ("text", "What time is the visit?", None, ReplyAction.FREE_TEXT),
        ("text", "   ", None, ReplyAction.IGNORE),
        ("other", "", None, ReplyAction.IGNORE),
    ],
)
def test_replies_are_classified_by_rules(kind, text, payload, action):
    assert classify_reply(kind, text, payload) is action


def test_message_status_only_moves_forward():
    assert next_status("sent", "delivered") == "delivered"
    assert next_status("read", "delivered") == "read"
    assert next_status("delivered", "failed") == "delivered"
    assert next_status("sent", "failed") == "failed"
    assert next_status("failed", "read") == "failed"
    assert next_status("read", "replied") == "replied"


# --- Agent tokens and billing ----------------------------------------------------------------

KEY = b"k" * 32


def test_agent_tokens_bind_one_attempt_and_expire():
    workspace_id, attempt_id = uuid.uuid4(), uuid.uuid4()
    token = issue_agent_token(
        KEY, workspace_id=workspace_id, attempt_id=attempt_id, expires_at=NOW + timedelta(minutes=5)
    )
    claims = verify_agent_token(KEY, token, now=NOW)
    assert (claims.workspace_id, claims.attempt_id) == (workspace_id, attempt_id)
    with pytest.raises(InvalidAgentToken):
        verify_agent_token(KEY, token, now=NOW + timedelta(minutes=6))
    with pytest.raises(InvalidAgentToken):
        verify_agent_token(b"x" * 32, token, now=NOW)
    prefix, body, signature = token.split(".")
    with pytest.raises(InvalidAgentToken):
        verify_agent_token(KEY, f"{prefix}.{body}A.{signature}", now=NOW)
    with pytest.raises(InvalidAgentToken):
        verify_agent_token(KEY, "not-a-token", now=NOW)


@pytest.mark.parametrize(
    ("seconds", "amount"),
    [(0, "0"), (1, "0.09"), (60, "5.00"), (61, "5.09"), (150, "12.50")],
)
def test_connected_time_is_billed_per_second_rounded_up_to_the_paisa(seconds, amount):
    assert call_charge(seconds, Decimal(5)) == Decimal(amount)


# --- The agent's client ----------------------------------------------------------------------

ATTEMPT = uuid.uuid4()


def _plane(handler) -> ControlPlane:
    return ControlPlane(
        "http://api.test",
        "agt.token",
        ATTEMPT,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("reachloop.agent.client.asyncio.sleep", instant)


async def test_a_tool_call_is_retried_only_when_the_connection_failed():
    calls = []

    def flaky(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"ok": True, "result": {"slots": []}})

    response = await _plane(flaky).tool(
        "list_visit_slots", {"from_date": "2026-12-10", "to_date": "2026-12-12"}
    )
    assert response.ok and len(calls) == 2
    assert calls[0] == f"/v1/agent/attempts/{ATTEMPT}/tools/list_visit_slots"

    timeouts = []

    def slow(request):
        timeouts.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    assert await _plane(slow).tool("book_visit", {"slot_id": "s", "visitors": 2}) == TOOL_FAILED
    assert len(timeouts) == 1  # the booking may have happened: not sent again


async def test_a_refused_report_falls_back_to_the_simplest_accepted_result():
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body["system_outcome"])
        if body["system_outcome"] == "call_back_later":
            return httpx.Response(422, json={"error": {"code": "callback_time_invalid"}})
        return httpx.Response(
            200, json={"attempt_id": str(ATTEMPT), "system_outcome": body["system_outcome"]}
        )

    result = CallResult(
        system_outcome=SystemOutcome.CALL_BACK_LATER,
        ended_at=NOW + timedelta(minutes=3),
        answered_at=NOW,
        transcript=make_transcript(ATTEMPT),
        callback_at=NOW + timedelta(days=40),
    )
    assert await _plane(handler).report(result)
    assert bodies == ["call_back_later", "connected"]


async def test_a_report_is_retried_through_outages_and_a_duplicate_counts_as_delivered():
    responses = iter([httpx.Response(503), httpx.Response(502), httpx.Response(409)])
    assert await _plane(lambda _: next(responses)).report(
        CallResult(system_outcome=SystemOutcome.NO_ANSWER, ended_at=NOW, sip_status=480)
    )
