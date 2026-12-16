"""WhatsApp messages: approved templates, and interactive replies inside the service window.

The playbook starts a conversation only with a template the provider has approved, never free
text. When a person writes back or taps a button, WhatsApp opens a 24-hour service window in
which we may answer with session messages: text, reply buttons, a list, a link button, a map pin,
a document or a Flow. Those answers are free; only templates are charged.

A workspace sends from the WhatsApp Business number it connected, or, without one, from the
platform's number; a reply goes out from the number the person wrote to. CloudApiWhatsAppSender
(channels/whatsapp_cloud.py) sends through the WhatsApp Cloud API, directly or through a Business
Solution Provider that exposes it; development and tests use RecordingWhatsAppSender, which sends
nothing.

Read receipts: when we answer a person's message, we tell WhatsApp we have read it, so their
message shows blue ticks on their phone; while the assistant writes, they also see "typing...".
A receipt is a courtesy, never a reason to hold a reply back: mark_read does not raise.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from reachloop.costs.rates import rate_card
from reachloop.domain.campaigns.spec import TemplateCategory
from reachloop.domain.phone import mask_e164

logger = logging.getLogger("reachloop.whatsapp")


# Messages that are not templates, sent inside the service window a person opened, are free.
SESSION_PRICE_INR = Decimal("0")


def price_inr(category: TemplateCategory) -> Decimal:
    """Meta's rate for one message of this category, before GST, from the rate card."""
    return rate_card().whatsapp(category)


@dataclass(frozen=True, slots=True)
class WhatsAppCredentials:
    """A number at the provider and the token that sends from it: the platform's or a workspace's.

    A workspace's token is decrypted only for the length of one send.
    """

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
    # The workspace's own number; None sends from the platform's number.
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


# --- Session messages -------------------------------------------------------------------------
# WhatsApp's limits are enforced here, so content that the provider would refuse fails when it is
# built. Text that comes from a workspace (an institution or slot name) is cut to fit with fit().

HTTPS_URL = r"^https://\S{3,1990}$"


def fit(text: str, limit: int) -> str:
    """`text` on one line, cut with an ellipsis to at most `limit` characters."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def clip(text: str, limit: int) -> str:
    """`text` with its line breaks kept, cut with an ellipsis to at most `limit` characters."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class _Content(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


Header = Annotated[str | None, Field(min_length=1, max_length=60)]
Footer = Annotated[str | None, Field(min_length=1, max_length=60)]


class ReplyButton(_Content):
    id: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=20)


class ListRow(_Content):
    id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=24)
    description: str | None = Field(None, min_length=1, max_length=72)


class TextReply(_Content):
    type: Literal["text"] = "text"
    body: str = Field(min_length=1, max_length=4096)


class ButtonsReply(_Content):
    """Up to three reply buttons under a message."""

    type: Literal["buttons"] = "buttons"
    header: Header = None
    body: str = Field(min_length=1, max_length=1024)
    footer: Footer = None
    buttons: tuple[ReplyButton, ...] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def _check(self) -> ButtonsReply:
        if len({b.id for b in self.buttons}) != len(self.buttons):
            raise ValueError("reply button ids repeat")
        if len({b.title for b in self.buttons}) != len(self.buttons):
            raise ValueError("reply button titles repeat")
        return self


class ListReply(_Content):
    """A button that opens a list of up to ten choices."""

    type: Literal["list"] = "list"
    header: Header = None
    body: str = Field(min_length=1, max_length=4096)
    footer: Footer = None
    button: str = Field(min_length=1, max_length=20)
    rows: tuple[ListRow, ...] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def _check(self) -> ListReply:
        if len({r.id for r in self.rows}) != len(self.rows):
            raise ValueError("list row ids repeat")
        return self


class LinkReply(_Content):
    """A message with one button that opens a web page."""

    type: Literal["link"] = "link"
    header: Header = None
    body: str = Field(min_length=1, max_length=1024)
    footer: Footer = None
    button: str = Field(min_length=1, max_length=20)
    url: str = Field(pattern=HTTPS_URL)


class PlaceReply(_Content):
    """A map pin."""

    type: Literal["place"] = "place"
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    name: str | None = Field(None, min_length=1, max_length=100)
    address: str | None = Field(None, min_length=1, max_length=300)


class DocumentReply(_Content):
    type: Literal["document"] = "document"
    url: str = Field(pattern=HTTPS_URL)
    filename: str = Field(min_length=1, max_length=240)
    caption: str | None = Field(None, min_length=1, max_length=1024)


class FlowReply(_Content):
    """A button that opens a published Flow on `screen`, with `data` for that screen."""

    type: Literal["flow"] = "flow"
    header: Header = None
    body: str = Field(min_length=1, max_length=1024)
    footer: Footer = None
    button: str = Field(min_length=1, max_length=20)
    flow: str = Field(pattern=r"^[a-z][a-z0-9_]{0,99}$")
    screen: str = Field(pattern=r"^[A-Z][A-Z_]*$")
    data: dict[str, Any] = Field(default_factory=dict)
    token: str = Field(min_length=1, max_length=200)


SessionContent = Annotated[
    TextReply | ButtonsReply | ListReply | LinkReply | PlaceReply | DocumentReply | FlowReply,
    Field(discriminator="type"),
]
SESSION_CONTENT: TypeAdapter[SessionContent] = TypeAdapter(SessionContent)


@dataclass(frozen=True, slots=True)
class SessionMessage:
    """A reply inside the service window that a person's own message opened."""

    to_e164: str
    content: SessionContent
    idempotency_key: str
    # The workspace's own number when the person wrote to it; None replies from the platform's.
    credentials: WhatsAppCredentials | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ReadReceipt:
    """Tell WhatsApp we have read a person's message: blue ticks on it and every earlier one."""

    message_id: str  # the provider's id of the person's message
    typing: bool = False  # also show "typing..." until we reply, for at most 25 seconds
    # The workspace's own number when the person wrote to it; None: the platform's.
    credentials: WhatsAppCredentials | None = field(default=None, repr=False)


class WhatsAppSender(Protocol):
    async def send_template(self, message: TemplateMessage) -> SendReceipt: ...

    async def send_session(self, message: SessionMessage) -> SendReceipt: ...

    async def mark_read(self, receipt: ReadReceipt) -> bool:
        """True when the provider took the receipt. Never raises: a receipt is best effort."""
        ...


@dataclass
class RecordingWhatsAppSender:
    """Development and test stand-in: records each message and logs it with the number masked."""

    sent: list[TemplateMessage] = field(default_factory=list)
    replies: list[SessionMessage] = field(default_factory=list)
    reads: list[ReadReceipt] = field(default_factory=list)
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
            extra={"event": "whatsapp.recorded", "template": message.template, "language": message.language},
        )
        return SendReceipt(f"dev-{uuid.uuid4()}", price_inr(message.category))

    async def send_session(self, message: SessionMessage) -> SendReceipt:
        if self.fail_with is not None:
            raise self.fail_with
        self.replies.append(message)
        logger.info(
            "whatsapp reply (not sent, development) to=%s type=%s",
            mask_e164(message.to_e164),
            message.content.type,
            extra={"event": "whatsapp.recorded", "message_type": message.content.type},
        )
        return SendReceipt(f"dev-{uuid.uuid4()}", SESSION_PRICE_INR)

    async def mark_read(self, receipt: ReadReceipt) -> bool:
        self.reads.append(receipt)
        logger.info(
            "whatsapp read receipt (not sent, development) typing=%s",
            receipt.typing,
            extra={"event": "whatsapp.recorded", "message_type": "read_receipt"},
        )
        return True
