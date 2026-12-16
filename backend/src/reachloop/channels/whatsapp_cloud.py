"""The WhatsApp Cloud API: template and interactive sends, read receipts, template and Flow
submission, template status sync and webhook parsing.

Business Solution Providers either are the Cloud API or put it behind their own host, so the
base URL and API version are settings. Sends follow the at-most-once rule of the journey
worker: ChannelError is retryable only when the request certainly did not reach the provider
(a refused connection, or a 429 rate limit). A timeout or a 5xx after sending is not retried,
and the message is left for a person to check.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from reachloop.channels.whatsapp import (
    SESSION_PRICE_INR,
    ButtonsReply,
    ChannelError,
    DocumentReply,
    FlowReply,
    LinkReply,
    ListReply,
    PlaceReply,
    ReadReceipt,
    SendReceipt,
    SessionContent,
    SessionMessage,
    TemplateMessage,
    TextReply,
    WhatsAppCredentials,
    price_inr,
)
from reachloop.domain.phone import mask_e164
from reachloop.domain.text import strip_nul

logger = logging.getLogger("reachloop.whatsapp")

# Cloud API language codes for the languages templates are declared in.
LANGUAGE_CODES = {"en-IN": "en", "hi-IN": "hi", "ml-IN": "ml", "ta-IN": "ta", "te-IN": "te", "kn-IN": "kn"}
TEMPLATE_STATUS = {"APPROVED": "approved", "REJECTED": "rejected", "PAUSED": "paused", "DISABLED": "paused"}
_NAMED_PARAMETER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")


def cloud_language(language: str) -> str:
    return LANGUAGE_CODES.get(language, language.split("-")[0])


def _frame(kind: str, content: ButtonsReply | ListReply | LinkReply | FlowReply, action: dict) -> dict:
    interactive: dict[str, Any] = {"type": kind, "body": {"text": content.body}, "action": action}
    if content.header:
        interactive["header"] = {"type": "text", "text": content.header}
    if content.footer:
        interactive["footer"] = {"text": content.footer}
    return {"type": "interactive", "interactive": interactive}


def session_body(content: SessionContent) -> dict[str, Any]:
    """The Cloud API's message object for a session reply, without the recipient."""
    match content:
        case TextReply():
            return {"type": "text", "text": {"body": content.body, "preview_url": "https://" in content.body}}
        case ButtonsReply():
            buttons = [{"type": "reply", "reply": {"id": b.id, "title": b.title}} for b in content.buttons]
            return _frame("button", content, {"buttons": buttons})
        case ListReply():
            rows = [r.model_dump(exclude_none=True) for r in content.rows]
            return _frame("list", content, {"button": content.button, "sections": [{"rows": rows}]})
        case LinkReply():
            parameters = {"display_text": content.button, "url": content.url}
            return _frame("cta_url", content, {"name": "cta_url", "parameters": parameters})
        case FlowReply():
            parameters = {
                "flow_message_version": "3",
                "flow_token": content.token,
                "flow_name": content.flow,
                "flow_cta": content.button,
                "flow_action": "navigate",
                "flow_action_payload": {"screen": content.screen, "data": content.data},
            }
            return _frame("flow", content, {"name": "flow", "parameters": parameters})
        case PlaceReply():
            return {"type": "location", "location": content.model_dump(exclude={"type"}, exclude_none=True)}
        case DocumentReply():
            document = {"link": content.url, "filename": content.filename}
            if content.caption:
                document["caption"] = content.caption
            return {"type": "document", "document": document}
    raise TypeError(f"no Cloud API form for {type(content).__name__}")


class CloudApiWhatsAppSender:
    """Sends from, and syncs templates of, the platform's number or a workspace's own number.

    `credentials` is the platform's number, used for a message that names no number of its own.
    """

    def __init__(
        self,
        credentials: WhatsAppCredentials | None,
        *,
        graph_url: str = "https://graph.facebook.com",
        version: str = "v23.0",
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._credentials = credentials
        self._base = f"{graph_url.rstrip('/')}/{version}"
        self._client = client or httpx.AsyncClient(timeout=timeout)

    def _number(self, own: WhatsAppCredentials | None) -> WhatsAppCredentials:
        credentials = own or self._credentials
        if credentials is None:
            raise ChannelError("whatsapp_number_missing", retryable=False)
        return credentials

    @staticmethod
    def _auth(credentials: WhatsAppCredentials) -> dict[str, str]:
        return {"authorization": f"Bearer {credentials.access_token}"}

    def _body(self, message: TemplateMessage) -> dict[str, Any]:
        components = []
        if message.parameters:
            components.append(
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "parameter_name": name, "text": value}
                        for name, value in message.parameters.items()
                    ],
                }
            )
        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": message.to_e164.lstrip("+"),
            "type": "template",
            # The idempotency key travels as biz_opaque_callback_data and comes back on status webhooks.
            "biz_opaque_callback_data": message.idempotency_key[:512],
            "template": {
                "name": message.template,
                "language": {"code": cloud_language(message.language)},
                "components": components,
            },
        }

    async def _post_message(self, number: WhatsAppCredentials, body: dict[str, Any]) -> str:
        """Send one message object and return the provider's id for it."""
        url = f"{self._base}/{number.phone_number_id}/messages"
        try:
            response = await self._client.post(url, json=body, headers=self._auth(number))
        except httpx.ConnectError as exc:
            raise ChannelError("provider_unreachable", retryable=True) from exc
        except httpx.TimeoutException as exc:
            raise ChannelError("delivery_unknown", retryable=False) from exc
        except httpx.TransportError as exc:
            raise ChannelError("delivery_unknown", retryable=False) from exc

        if response.status_code == 429:
            raise ChannelError("rate_limited", retryable=True)
        if response.status_code >= 500:
            raise ChannelError(f"provider_error_{response.status_code}", retryable=False)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            error = data.get("error", {}) if isinstance(data, dict) else {}
            code = error.get("code", response.status_code)
            raise ChannelError(f"whatsapp_error_{code}", retryable=False)
        try:
            return str(data["messages"][0]["id"])
        except (KeyError, IndexError, TypeError) as exc:
            raise ChannelError("delivery_unknown", retryable=False) from exc

    async def send_template(self, message: TemplateMessage) -> SendReceipt:
        message_id = await self._post_message(self._number(message.credentials), self._body(message))
        logger.info(
            "whatsapp sent to=%s template=%s id=%s",
            mask_e164(message.to_e164),
            message.template,
            message_id,
            extra={"event": "whatsapp.sent", "template": message.template, "provider_message_id": message_id},
        )
        return SendReceipt(message_id, price_inr(message.category))

    async def send_session(self, message: SessionMessage) -> SendReceipt:
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": message.to_e164.lstrip("+"),
            "biz_opaque_callback_data": message.idempotency_key[:512],
            **session_body(message.content),
        }
        message_id = await self._post_message(self._number(message.credentials), body)
        logger.info(
            "whatsapp reply to=%s type=%s id=%s",
            mask_e164(message.to_e164),
            message.content.type,
            message_id,
            extra={
                "event": "whatsapp.sent",
                "message_type": message.content.type,
                "provider_message_id": message_id,
            },
        )
        return SendReceipt(message_id, SESSION_PRICE_INR)

    async def mark_read(self, receipt: ReadReceipt) -> bool:
        """Blue ticks on the person's message, and "typing..." when asked. Never raises."""
        body: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": receipt.message_id,
        }
        if receipt.typing:
            body["typing_indicator"] = {"type": "text"}
        try:
            number = self._number(receipt.credentials)
            response = await self._client.post(
                f"{self._base}/{number.phone_number_id}/messages", json=body, headers=self._auth(number)
            )
        except (ChannelError, httpx.TransportError) as exc:
            reason = exc.code if isinstance(exc, ChannelError) else type(exc).__name__
            logger.warning(
                "whatsapp read receipt not sent: %s",
                reason,
                extra={"event": "whatsapp.read_receipt_failed", "reason": reason},
            )
            return False
        if response.status_code >= 400:
            logger.warning(
                "whatsapp read receipt refused: HTTP %s",
                response.status_code,
                extra={"event": "whatsapp.read_receipt_failed", "reason": f"http_{response.status_code}"},
            )
            return False
        return True

    async def create_template(self, waba_id: str, payload: dict[str, Any]) -> SubmitResult:
        """Submit a template for approval on the platform's business account."""
        response = await self._client.post(
            f"{self._base}/{waba_id}/message_templates", json=payload, headers=self._auth(self._number(None))
        )
        return _submit_result(response)

    async def create_flow(
        self, waba_id: str, name: str, categories: list[str], flow_json: dict[str, Any]
    ) -> SubmitResult:
        """Create and publish a Flow on the platform's business account."""
        body = {
            "name": name,
            "categories": categories,
            "flow_json": json.dumps(flow_json, ensure_ascii=False),
            "publish": True,
        }
        response = await self._client.post(
            f"{self._base}/{waba_id}/flows", json=body, headers=self._auth(self._number(None))
        )
        return _submit_result(response)

    async def _read(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """One Graph API read with the platform's token. A refusal raises GraphError with Meta's words."""
        credentials = self._number(None)
        try:
            response = await self._client.get(
                f"{self._base}/{path}", params=params, headers=self._auth(credentials)
            )
        except httpx.TransportError as exc:
            raise GraphError(f"Graph API unreachable ({type(exc).__name__})") from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        if response.status_code >= 400:
            error = _object(data.get("error"))
            detail = error.get("error_user_msg") or error.get("message") or f"HTTP {response.status_code}"
            code = error.get("code")
            raise GraphError(f"{detail} (code {code})" if code else str(detail))
        return data

    async def describe_token(self) -> dict[str, Any]:
        """What Meta says about the platform's token: type, expiry, scopes and the accounts it reaches.

        A token may inspect itself, so no app token is needed.
        """
        token = self._number(None).access_token
        return _object((await self._read("debug_token", {"input_token": token})).get("data"))

    async def describe_number(self) -> dict[str, Any]:
        """The platform number's registration, display name review and quality."""
        fields = (
            "display_phone_number,verified_name,name_status,code_verification_status,quality_rating,status"
        )
        return await self._read(self._number(None).phone_number_id, {"fields": fields})

    async def subscribed_apps(self, waba_id: str) -> list[dict[str, Any]]:
        """The apps whose webhooks receive this business account's messages and statuses."""
        return _objects((await self._read(f"{waba_id}/subscribed_apps")).get("data"))

    async def list_flows(self, waba_id: str) -> list[dict[str, Any]]:
        """The Flows on the business account, with their status (DRAFT, PUBLISHED, DEPRECATED...)."""
        return _objects((await self._read(f"{waba_id}/flows", {"fields": "name,status"})).get("data"))

    async def list_templates(
        self, waba_id: str, credentials: WhatsAppCredentials | None = None
    ) -> list[ProviderTemplate]:
        """Every template on the business account with its status and named body variables.

        `credentials` is a workspace's own number; None reads with the platform's token.
        """
        headers = self._auth(self._number(credentials))
        url: str | None = f"{self._base}/{waba_id}/message_templates"
        params: dict[str, Any] | None = {
            "fields": "name,language,status,category,components,rejected_reason",
            "limit": 100,
        }
        found: list[ProviderTemplate] = []
        while url:
            response = await self._client.get(url, params=params, headers=headers)
            if response.status_code >= 400:
                raise ChannelError(f"template_sync_failed_{response.status_code}", retryable=True)
            data = response.json()
            for item in data.get("data", []):
                body = next(
                    (c.get("text", "") for c in item.get("components", []) if c.get("type") == "BODY"), ""
                )
                found.append(
                    ProviderTemplate(
                        name=item["name"],
                        language=item["language"],
                        status=TEMPLATE_STATUS.get(item.get("status", ""), "pending"),
                        category=str(item.get("category", "")).lower(),
                        provider_id=str(item.get("id", "")),
                        body_parameters=list(dict.fromkeys(_NAMED_PARAMETER.findall(body))),
                        rejected_reason=_reason(item.get("rejected_reason")),
                    )
                )
            url, params = data.get("paging", {}).get("next"), None
        return found


@dataclass(frozen=True)
class SubmitResult:
    ok: bool
    provider_id: str | None
    status: str | None  # what the provider says about a template: PENDING, APPROVED, REJECTED
    error: str | None  # the provider's message when it refused


def _submit_result(response: httpx.Response) -> SubmitResult:
    try:
        data = response.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    if response.status_code >= 400:
        error = data.get("error") or {}
        detail = error.get("error_user_msg") or error.get("message") or f"HTTP {response.status_code}"
        return SubmitResult(False, None, None, str(detail)[:300])
    problems = [str(e.get("message", e)) for e in data.get("validation_errors") or []]
    return SubmitResult(
        not problems,
        str(data["id"]) if data.get("id") else None,
        data.get("status"),
        "; ".join(problems)[:300] or None,
    )


@dataclass(frozen=True)
class ProviderTemplate:
    name: str
    language: str
    status: str
    category: str
    provider_id: str
    body_parameters: list[str]
    rejected_reason: str | None = None  # Meta's reason, when it refused the template


class GraphError(Exception):
    """A Graph API read that failed; the message is Meta's, safe to show an operator."""


def _reason(value: Any) -> str | None:
    """Meta sends "NONE" for a template it has not refused."""
    text = str(value or "").strip()
    return None if text in ("", "NONE") else text[:300]


# --- Webhooks --------------------------------------------------------------------------------


def valid_signature(app_secret: bytes, body: bytes, header: str | None) -> bool:
    """X-Hub-Signature-256 is "sha256=" and the HMAC-SHA256 of the raw body with the app secret."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret, body, hashlib.sha256).hexdigest()
    # As bytes: comparing strings raises on non-ASCII, which anyone can put in a header.
    return hmac.compare_digest(expected.encode(), header.removeprefix("sha256=").encode())


@dataclass(frozen=True)
class StatusEvent:
    phone_number_id: str
    message_id: str
    status: str  # sent, delivered, read, failed
    at: datetime
    error_code: str | None
    raw: dict[str, Any]

    @property
    def external_id(self) -> str:
        return f"status:{self.message_id}:{self.status}"


@dataclass(frozen=True)
class InboundMessage:
    phone_number_id: str
    message_id: str
    from_e164: str
    at: datetime
    kind: str  # text, button (a template's quick reply), interactive, flow (a finished Flow), other
    text: str  # the message body, or the button's or row's title
    payload: str | None  # a button's payload, or the id we gave a reply button or list row
    context_message_id: str | None  # the message this one replies to
    raw: dict[str, Any]
    form: dict[str, Any] | None = None  # a finished Flow's answers

    @property
    def external_id(self) -> str:
        return f"message:{self.message_id}"


def _when(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except TypeError, ValueError, OverflowError, OSError:
        return datetime.now(UTC)


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _objects(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def parse_webhook(payload: dict[str, Any]) -> Iterator[StatusEvent | InboundMessage]:
    """The events in one webhook delivery. Anything unrecognised, or of the wrong type, is skipped."""
    for entry in _objects(strip_nul(payload).get("entry")):
        for change in _objects(entry.get("changes")):
            if change.get("field") != "messages":
                continue
            value = _object(change.get("value"))
            phone_number_id = str(_object(value.get("metadata")).get("phone_number_id", ""))
            for status in _objects(value.get("statuses")):
                errors = _objects(status.get("errors"))
                yield StatusEvent(
                    phone_number_id=phone_number_id,
                    message_id=str(status.get("id", "")),
                    status=str(status.get("status", "")),
                    at=_when(status.get("timestamp")),
                    error_code=str(errors[0].get("code")) if errors else None,
                    raw=status,
                )
            for message in _objects(value.get("messages")):
                kind = str(message.get("type", "other"))
                text, payload_value, form = "", None, None
                if kind == "text":
                    text = str(_object(message.get("text")).get("body", ""))
                elif kind == "button":
                    button = _object(message.get("button"))
                    text, payload_value = str(button.get("text", "")), button.get("payload")
                elif kind == "interactive":
                    interactive = _object(message.get("interactive"))
                    if interactive.get("type") == "nfm_reply":
                        flow = _object(interactive.get("nfm_reply"))
                        kind, form = "flow", _form(flow)
                        text = str(flow.get("body", ""))
                    else:
                        reply = _object(interactive.get("button_reply") or interactive.get("list_reply"))
                        text, payload_value = str(reply.get("title", "")), reply.get("id")
                else:
                    kind = "other"
                sender = str(message.get("from", ""))
                yield InboundMessage(
                    phone_number_id=phone_number_id,
                    message_id=str(message.get("id", "")),
                    from_e164=sender if sender.startswith("+") else f"+{sender}",
                    at=_when(message.get("timestamp")),
                    kind=kind,
                    text=text[:4096],
                    payload=str(payload_value)[:200] if payload_value else None,
                    context_message_id=_object(message.get("context")).get("id"),
                    raw=message,
                    form=form,
                )


def _form(reply: dict[str, Any]) -> dict[str, Any]:
    """A finished Flow's answers: response_json is a JSON string, and anything else is ignored."""
    try:
        answers = json.loads(str(reply.get("response_json") or "{}"))
    except ValueError:
        return {}
    return strip_nul(answers) if isinstance(answers, dict) else {}
