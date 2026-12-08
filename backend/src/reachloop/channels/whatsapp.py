"""WhatsApp template messages.

The playbook sends only templates the provider has approved for the workspace, never free text.
CloudApiWhatsAppSender (channels/whatsapp_cloud.py) sends through the WhatsApp Cloud API, directly
or through a Business Solution Provider that exposes it; development and tests use
RecordingWhatsAppSender, which sends nothing.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from reachloop.domain.campaigns.spec import TemplateCategory
from reachloop.domain.phone import mask_e164

logger = logging.getLogger("reachloop.whatsapp")

# Meta's India rates per delivered message, before GST (from 1 Oct 2026), as in the product document.
PRICE_INR: dict[TemplateCategory, Decimal] = {
    TemplateCategory.UTILITY: Decimal("0.115"),
    TemplateCategory.MARKETING: Decimal("0.8631"),
}


@dataclass(frozen=True, slots=True)
class WhatsAppCredentials:
    """The workspace's number at the provider, decrypted only for the length of one send."""

    phone_number_id: str
    access_token: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class TemplateMessage:
    to_e164: str
    template: str
    language: str
    category: TemplateCategory
    # Named values for the template's variables; the adapter maps them to the provider's format.
    parameters: dict[str, str]
    idempotency_key: str
    credentials: WhatsAppCredentials | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class SendReceipt:
    provider_message_id: str
    cost_inr: Decimal


class ChannelError(Exception):
    """`retryable` is True only when the provider certainly did not accept the message."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class WhatsAppSender(Protocol):
    async def send_template(self, message: TemplateMessage) -> SendReceipt: ...


@dataclass
class RecordingWhatsAppSender:
    """Development and test stand-in: records each message and logs it with the number masked."""

    sent: list[TemplateMessage] = field(default_factory=list)
    fail_with: ChannelError | None = None

    async def send_template(self, message: TemplateMessage) -> SendReceipt:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append(message)
        logger.info(
            "whatsapp (not sent, development) to=%s template=%s language=%s",
            mask_e164(message.to_e164),
            message.template,
            message.language,
        )
        return SendReceipt(f"dev-{uuid.uuid4()}", PRICE_INR[message.category])
