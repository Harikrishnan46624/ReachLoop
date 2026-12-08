"""The WhatsApp Cloud API: template sends, template status sync and webhook parsing.

Business Solution Providers either are the Cloud API or put it behind their own host, so the
base URL and API version are settings. Sends follow the at-most-once rule of the journey
worker: ChannelError is retryable only when the request certainly did not reach the provider
(a refused connection, or a 429 rate limit). A timeout or a 5xx after sending is not retried,
and the message is left for a person to check.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from reachloop.channels.whatsapp import (
    PRICE_INR,
    ChannelError,
    SendReceipt,
    TemplateMessage,
    WhatsAppCredentials,
)
from reachloop.domain.phone import mask_e164

logger = logging.getLogger("reachloop.whatsapp")

# Cloud API language codes for the languages templates are declared in.
LANGUAGE_CODES = {"en-IN": "en", "hi-IN": "hi", "ml-IN": "ml", "ta-IN": "ta", "te-IN": "te", "kn-IN": "kn"}
TEMPLATE_STATUS = {"APPROVED": "approved", "REJECTED": "rejected", "PAUSED": "paused", "DISABLED": "paused"}
_NAMED_PARAMETER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*\}\}")


def cloud_language(language: str) -> str:
    return LANGUAGE_CODES.get(language, language.split("-")[0])


class CloudApiWhatsAppSender:
    def __init__(
        self,
        *,
        graph_url: str = "https://graph.facebook.com",
        version: str = "v23.0",
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base = f"{graph_url.rstrip('/')}/{version}"
        self._client = client or httpx.AsyncClient(timeout=timeout)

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

    async def send_template(self, message: TemplateMessage) -> SendReceipt:
        credentials = message.credentials
        if credentials is None:
            raise ChannelError("whatsapp_account_missing", retryable=False)
        url = f"{self._base}/{credentials.phone_number_id}/messages"
        try:
            response = await self._client.post(
                url, json=self._body(message), headers={"authorization": f"Bearer {credentials.access_token}"}
            )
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
            message_id = data["messages"][0]["id"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ChannelError("delivery_unknown", retryable=False) from exc
        logger.info(
            "whatsapp sent to=%s template=%s id=%s", mask_e164(message.to_e164), message.template, message_id
        )
        return SendReceipt(str(message_id), PRICE_INR[message.category])

    async def list_templates(self, waba_id: str, credentials: WhatsAppCredentials) -> list[ProviderTemplate]:
        """Every template on the business account with its status and named body variables."""
        url: str | None = f"{self._base}/{waba_id}/message_templates"
        params: dict[str, Any] | None = {"fields": "name,language,status,category,components", "limit": 100}
        found: list[ProviderTemplate] = []
        while url:
            response = await self._client.get(
                url, params=params, headers={"authorization": f"Bearer {credentials.access_token}"}
            )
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
                    )
                )
            url, params = data.get("paging", {}).get("next"), None
        return found


@dataclass(frozen=True)
class ProviderTemplate:
    name: str
    language: str
    status: str
    category: str
    provider_id: str
    body_parameters: list[str]


# --- Webhooks --------------------------------------------------------------------------------


def valid_signature(app_secret: bytes, body: bytes, header: str | None) -> bool:
    """X-Hub-Signature-256 is "sha256=" and the HMAC-SHA256 of the raw body with the app secret."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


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
    kind: str  # text, button, interactive, other
    text: str  # the message body, or the button's text
    payload: str | None  # a quick-reply button's payload
    context_message_id: str | None  # the message this one replies to
    raw: dict[str, Any]

    @property
    def external_id(self) -> str:
        return f"message:{self.message_id}"


def _when(value: Any) -> datetime:
    try:
        return datetime.fromtimestamp(int(value), UTC)
    except (TypeError, ValueError):
        return datetime.now(UTC)


def parse_webhook(payload: dict[str, Any]) -> Iterator[StatusEvent | InboundMessage]:
    """The events in one webhook delivery. Anything unrecognised is skipped."""
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            if change.get("field") != "messages":
                continue
            value = change.get("value", {}) or {}
            phone_number_id = str((value.get("metadata") or {}).get("phone_number_id", ""))
            for status in value.get("statuses", []) or []:
                errors = status.get("errors") or []
                yield StatusEvent(
                    phone_number_id=phone_number_id,
                    message_id=str(status.get("id", "")),
                    status=str(status.get("status", "")),
                    at=_when(status.get("timestamp")),
                    error_code=str(errors[0].get("code")) if errors else None,
                    raw=status,
                )
            for message in value.get("messages", []) or []:
                kind = str(message.get("type", "other"))
                text, payload_value = "", None
                if kind == "text":
                    text = str((message.get("text") or {}).get("body", ""))
                elif kind == "button":
                    button = message.get("button") or {}
                    text, payload_value = str(button.get("text", "")), button.get("payload")
                elif kind == "interactive":
                    reply = (message.get("interactive") or {}).get("button_reply") or {}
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
                    context_message_id=(message.get("context") or {}).get("id"),
                    raw=message,
                )
