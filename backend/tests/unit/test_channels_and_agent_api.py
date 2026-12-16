"""The WhatsApp Cloud API adapter, inbound reply rules, agent tokens and billing."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from reachloop.channels.whatsapp import ChannelError, ReadReceipt, TemplateMessage, WhatsAppCredentials
from reachloop.channels.whatsapp_cloud import (
    CloudApiWhatsAppSender,
    InboundMessage,
    StatusEvent,
    parse_webhook,
    valid_signature,
)
from reachloop.domain.replies import ReplyAction, classify_reply, next_status
from reachloop.security.agent_tokens import InvalidAgentToken, issue_agent_token, verify_agent_token
from reachloop.services.billing import call_charge
from reachloop.services.whatsapp_templates import our_language
from tests.factories import NOW

# --- WhatsApp Cloud API ----------------------------------------------------------------------

# The platform's number: workspaces without a number of their own send from it.
CREDENTIALS = WhatsAppCredentials("1065550001", "EAAG-test-token")


def _message(**changes) -> TemplateMessage:
    base = {
        "to_e164": "+919810000001",
        "template": "visit_confirmation",
        "language": "en-IN",
        "category": "utility",
        "parameters": {"contact_name": "Ramesh", "visit_time": "Sat 12 Dec, 10:30 AM"},
        "idempotency_key": "job-1:visit_confirmation",
    }
    return TemplateMessage(**{**base, **changes})


def _sender(handler) -> CloudApiWhatsAppSender:
    return CloudApiWhatsAppSender(
        CREDENTIALS, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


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


async def test_a_workspaces_own_number_sends_instead_of_the_platforms():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"] = str(request.url), request.headers["authorization"]
        return httpx.Response(200, json={"messages": [{"id": "wamid.OWN"}]})

    own = WhatsAppCredentials("2065550002", "EAAG-own-token")
    await _sender(handler).send_template(_message(credentials=own))
    assert seen == {
        "url": "https://graph.facebook.com/v23.0/2065550002/messages",
        "auth": "Bearer EAAG-own-token",
    }
    assert "EAAG-own-token" not in repr(_message(credentials=own))

    # With no platform number either, there is nothing to send from, and nothing is retried.
    nowhere = CloudApiWhatsAppSender(None, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ChannelError) as caught:
        await nowhere.send_template(_message())
    assert (caught.value.code, caught.value.retryable) == ("whatsapp_number_missing", False)
    assert (await nowhere.send_template(_message(credentials=own))).provider_message_id == "wamid.OWN"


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


async def test_a_read_receipt_turns_the_persons_message_blue_with_typing_when_asked():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"success": True})

    sender = _sender(handler)
    assert await sender.mark_read(ReadReceipt("wamid.IN"))
    own = WhatsAppCredentials("2065550002", "EAAG-own-token")
    assert await sender.mark_read(ReadReceipt("wamid.IN2", typing=True, credentials=own))
    assert seen == [
        (
            "https://graph.facebook.com/v23.0/1065550001/messages",
            "Bearer EAAG-test-token",
            {"messaging_product": "whatsapp", "status": "read", "message_id": "wamid.IN"},
        ),
        (
            "https://graph.facebook.com/v23.0/2065550002/messages",
            "Bearer EAAG-own-token",
            {
                "messaging_product": "whatsapp",
                "status": "read",
                "message_id": "wamid.IN2",
                "typing_indicator": {"type": "text"},
            },
        ),
    ]


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: httpx.Response(400, json={"error": {"code": 100}}),
        lambda request: httpx.Response(503, text="busy"),
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("refused", request=request)),
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=request)),
    ],
)
async def test_a_read_receipt_that_fails_never_raises(handler):
    assert await _sender(handler).mark_read(ReadReceipt("wamid.IN")) is False
    nowhere = CloudApiWhatsAppSender(None, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await nowhere.mark_read(ReadReceipt("wamid.IN")) is False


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

    templates = await _sender(handler).list_templates("2000001")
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
