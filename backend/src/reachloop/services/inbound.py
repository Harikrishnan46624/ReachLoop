"""WhatsApp webhooks: verify, route, store, then apply delivery statuses and replies.

A webhook names the number it reached (the provider's phone number id). An event for a number a
workspace connected goes to that workspace, through the SECURITY DEFINER lookup
whatsapp_account_workspace; a number the workspace has since disconnected still routes, so a
STOP sent to it is honoured.

Workspaces without a number of their own share the platform's number, so a webhook for it names
only the provider's message id and the sender's phone. Each send from it is recorded in
whatsapp_sends (record_send), and its events are routed through SECURITY DEFINER lookups there:

- a delivery status goes to the workspace that sent the message;
- a reply that quotes a message (WhatsApp's context) goes to the workspace that sent it;
- any other reply goes to the workspace that messaged the person most recently;
- STOP goes to every workspace that has messaged the person. They see one chat with the
  platform number, so STOP there means no more messages from any of them.

A reply that asks for something (a button, a list choice, a finished Flow, a greeting) is answered
by the rules of the conversation (services/conversations.py), from the number the person wrote to.
Typed text goes to the WhatsApp assistant (services/assistant.py) when it is on: an assistant_turn
job, a few seconds later so a burst of messages gets one answer. With the assistant off, typed text
becomes a counsellor task and the person gets an acknowledgement; when a counsellor has paused the
assistant for the contact, a task alone, since the counsellor is answering. Every message from a known
contact is written to their timeline (services/contact_memory.py), which both the assistant and the
voice agent read.

Events for a number no workspace connected, or that match no send, are dropped and counted.
Each routed event is stored encrypted before it is processed, keyed on the provider's id, so a
redelivered webhook is recognised and changes nothing. Everything after routing runs inside the
workspace under row-level security.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.library import message_library
from reachloop.channels.whatsapp_cloud import InboundMessage, StatusEvent, parse_webhook
from reachloop.db.models import (
    CampaignContact,
    ConsentRecord,
    Contact,
    InboundEvent,
    Message,
    Task,
    WhatsAppSend,
)
from reachloop.db.session import Database
from reachloop.domain.compliance.windows import next_band_start
from reachloop.domain.phone import NormalizedPhone, PhoneError, normalize_phone
from reachloop.domain.replies import Reply, ReplyAction, next_status, read_reply
from reachloop.security.crypto import keyed_hash
from reachloop.services.assistant import enqueue_turn
from reachloop.services.calls import load_spec, masked_from_last4
from reachloop.services.common import Actor, KeyRing, audit
from reachloop.services.contact_memory import note_inbound, record_turn
from reachloop.services.conversations import Conversation
from reachloop.services.opt_outs import block_phone_hash

logger = logging.getLogger("reachloop.whatsapp")

WHATSAPP_ACTOR = Actor("system", "whatsapp-webhook", "owner")
REPLY_TASK_DUE = timedelta(hours=1)
CALLBACK_CONSENT_DAYS = 7


async def record_send(
    session: AsyncSession, workspace_id: uuid.UUID, provider_message_id: str, phone_hash: bytes, at: datetime
) -> None:
    """Remember which workspace sent a message from the platform's number, to route its webhooks."""
    await session.execute(
        insert(WhatsAppSend)
        .values(
            provider_message_id=provider_message_id[:200],
            workspace_id=workspace_id,
            phone_hash=phone_hash,
            sent_at=at,
        )
        .on_conflict_do_nothing(index_elements=["provider_message_id"])
    )


@dataclass
class InboxCounts:
    stored: int = 0  # one per event and workspace: a STOP can reach several workspaces
    duplicates: int = 0
    unknown_number: int = 0  # sent to a number that is neither the platform's nor a workspace's
    unrouted: int = 0  # no workspace sent the message or has messaged the person


@dataclass(frozen=True)
class _Sender:
    phone: NormalizedPhone
    phone_hash: bytes


class WhatsAppInbox:
    def __init__(
        self,
        db: Database,
        keyring: KeyRing,
        *,
        phone_hash_key: bytes,
        default_region: str = "IN",
        conversation: Conversation | None = None,
        assistant: bool = False,
        assistant_delay: timedelta = timedelta(seconds=4),
    ) -> None:
        self._db = db
        self._keyring = keyring
        self._hash_key = phone_hash_key
        self._region = default_region
        self._conversation = conversation or Conversation()
        self.assistant = assistant
        self._assistant_delay = assistant_delay

    async def handle(self, payload: dict, *, platform_number: str | None, now: datetime) -> InboxCounts:
        """Route and apply one webhook delivery. `platform_number` is the platform's phone number id."""
        counts = InboxCounts()
        owners: dict[str, uuid.UUID | None] = {}
        for event in parse_webhook(payload):
            shared = bool(platform_number) and event.phone_number_id == platform_number
            if not shared and event.phone_number_id not in owners:
                owners[event.phone_number_id] = await self._owner(event.phone_number_id)
            if not shared and owners[event.phone_number_id] is None:
                counts.unknown_number += 1
                logger.warning(
                    "webhook for a WhatsApp number no workspace uses; event dropped",
                    extra={"event": "whatsapp.inbound_dropped", "reason": "unknown_number"},
                )
                continue
            sender, reply = None, None
            if isinstance(event, InboundMessage):
                sender = self._sender(event)
                reply = read_reply(
                    event.kind,
                    event.text,
                    event.payload,
                    form=event.form,
                    button_payloads=message_library().button_payloads,
                )
            action = reply.action if reply is not None else None
            if shared:
                workspace_ids = await self._route(event, sender, action)
            else:
                owner = owners[event.phone_number_id]
                workspace_ids = [owner] if owner is not None else []
            if not workspace_ids:
                counts.unrouted += 1
                logger.info(
                    "WhatsApp event matches no workspace's message; event dropped",
                    extra={"event": "whatsapp.inbound_dropped", "reason": "unrouted"},
                )
                continue
            for workspace_id in workspace_ids:
                async with self._db.tenant(workspace_id) as session:
                    stored = await self._store(session, workspace_id, event)
                    if stored is None:
                        counts.duplicates += 1
                        continue
                    counts.stored += 1
                    if isinstance(event, StatusEvent):
                        result = await self._status(session, event)
                    else:
                        assert reply is not None
                        own_number = None if shared else event.phone_number_id
                        result = await self._message(
                            session, workspace_id, event, sender, reply, own_number, now
                        )
                    await session.execute(
                        InboundEvent.__table__.update()
                        .where(InboundEvent.id == stored)
                        .values(processed_at=now, result=result)
                    )
                # The action taken, never the text: what the person wrote stays in the database.
                logger.info(
                    "whatsapp %s handled: %s",
                    "status" if isinstance(event, StatusEvent) else "message",
                    result.get("action"),
                    extra={
                        "event": "whatsapp.inbound",
                        "workspace_id": workspace_id,
                        "inbound_event_id": stored,
                        "kind": "status" if isinstance(event, StatusEvent) else "message",
                        "action": result.get("action"),
                        "reason": result.get("reason"),
                        "status_to": result.get("to"),
                    },
                )
        return counts

    async def _owner(self, phone_number_id: str) -> uuid.UUID | None:
        """The workspace that connected this number, or None."""
        async with self._db.unscoped() as session:
            return await session.scalar(
                text("SELECT whatsapp_account_workspace(:p)"), {"p": phone_number_id[:40]}
            )

    def _sender(self, event: InboundMessage) -> _Sender | None:
        try:
            phone = normalize_phone(event.from_e164, self._region)
        except PhoneError:
            return None
        return _Sender(phone, keyed_hash(phone.e164, self._hash_key))

    async def _route(
        self, event: StatusEvent | InboundMessage, sender: _Sender | None, action: ReplyAction | None
    ) -> list[uuid.UUID]:
        """The workspaces an event on the platform's number belongs to, from the sends recorded on it."""
        async with self._db.unscoped() as session:
            if isinstance(event, StatusEvent):
                sent_by = await _message_workspace(session, event.message_id)
                return [sent_by] if sent_by is not None else []
            quoted = (
                await _message_workspace(session, event.context_message_id)
                if event.context_message_id
                else None
            )
            recipients: list[uuid.UUID] = []
            if sender is not None:
                recipients = list(
                    await session.scalars(
                        text("SELECT recipient_workspace_id FROM whatsapp_recipient_workspaces(:h)"),
                        {"h": sender.phone_hash},
                    )
                )
        if action is ReplyAction.OPT_OUT:
            return list(dict.fromkeys([*recipients, *([quoted] if quoted is not None else [])]))
        if quoted is not None:
            return [quoted]
        return recipients[:1]

    async def _store(
        self, session: AsyncSession, workspace_id: uuid.UUID, event: StatusEvent | InboundMessage
    ) -> uuid.UUID | None:
        cipher = await self._keyring.cipher(session, workspace_id)
        payload = cipher.encrypt(
            json.dumps(event.raw, ensure_ascii=False).encode(), f"inbound:{event.external_id}"
        )
        return await session.scalar(
            insert(InboundEvent)
            .values(
                workspace_id=workspace_id,
                provider="whatsapp",
                kind="status" if isinstance(event, StatusEvent) else "message",
                external_id=event.external_id[:200],
                payload_ciphertext=payload,
            )
            .on_conflict_do_nothing(index_elements=["workspace_id", "provider", "external_id"])
            .returning(InboundEvent.id)
        )

    async def _status(self, session: AsyncSession, event: StatusEvent) -> dict:
        message = await session.scalar(
            select(Message).where(Message.provider_message_id == event.message_id).with_for_update()
        )
        if message is None:
            return {"action": "status", "matched": False}
        before = message.status
        message.status = next_status(message.status, event.status)
        if event.status == "delivered" and message.delivered_at is None:
            message.delivered_at = event.at
        if event.status == "read" and message.read_at is None:
            message.read_at = event.at
        if event.status == "failed" and message.status == "failed":
            message.error = f"whatsapp_error_{event.error_code}"[:200] if event.error_code else "failed"
        return {"action": "status", "matched": True, "from": before, "to": message.status}

    async def _message(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        event: InboundMessage,
        sender: _Sender | None,
        reply: Reply,
        own_number: str | None,
        now: datetime,
    ) -> dict:
        if sender is None:
            return {"action": "ignored", "reason": "bad_sender"}
        action = reply.action
        phone, phone_hash = sender.phone, sender.phone_hash
        contact = await session.scalar(select(Contact).where(Contact.phone_hash == phone_hash))
        replied = None
        if event.context_message_id:
            replied = await session.scalar(
                select(Message)
                .where(Message.provider_message_id == event.context_message_id)
                .with_for_update()
            )
            if replied is not None:
                replied.status = next_status(replied.status, "replied")
                replied.replied_at = replied.replied_at or event.at

        cipher = await self._keyring.cipher(session, workspace_id)
        memory = None
        if contact is not None:
            memory = await note_inbound(
                session, workspace_id=workspace_id, contact_id=contact.id, at=event.at, own_number=own_number
            )
            kind, said = _turn(event, reply)
            await record_turn(
                session,
                cipher,
                workspace_id=workspace_id,
                contact_id=contact.id,
                campaign_id=replied.campaign_id if replied is not None else None,
                channel="whatsapp",
                speaker="person",
                kind=kind,
                text=said,
                at=event.at,
                source_ref=f"wa-in:{event.message_id}",
            )

        if action is ReplyAction.OPT_OUT:
            _, created = await block_phone_hash(
                session,
                WHATSAPP_ACTOR,
                workspace_id,
                phone_hash=phone_hash,
                masked=phone.masked,
                source="whatsapp",
                reason="Sent STOP on WhatsApp",
                now=now,
            )
            return {"action": action.value, "created": created}
        if contact is None:
            return {"action": "ignored", "reason": "unknown_contact"}
        if action is ReplyAction.IGNORE:
            return {"action": action.value}
        result: dict = {"action": action.value}
        callback_at = None
        if action is ReplyAction.CALL_ME_BACK:
            result = await self._call_me_back(session, workspace_id, contact, event, now)
            callback_at = datetime.fromisoformat(result["at"]) if result.get("scheduled") else None
        elif action is ReplyAction.ASK:
            assert reply.ask is not None
            result["intent"] = reply.ask.intent.value
        elif action is ReplyAction.FREE_TEXT:
            paused = memory is not None and memory.assistant_paused_at is not None
            if self.assistant and not paused:
                campaign_id = replied.campaign_id if replied is not None else None
                if await self._to_assistant(
                    session, workspace_id, contact, event, own_number, campaign_id, now
                ):
                    return {**result, "assistant": True}
            session.add(
                Task(
                    workspace_id=workspace_id,
                    contact_id=contact.id,
                    kind="reply",
                    reason=f"WhatsApp reply from {masked_from_last4(contact.phone_last4)}: {event.text}"[
                        :200
                    ],
                    due_at=now + REPLY_TASK_DUE,
                    created_at=now,
                )
            )
            result["task"] = True
            if paused:
                # A counsellor has taken this conversation over: they answer, not an automatic reply.
                return {**result, "paused": True}
        answered = await self._conversation.answer(
            session,
            workspace_id,
            contact,
            event,
            reply,
            own_number=own_number,
            campaign_id=replied.campaign_id if replied is not None else None,
            now=now,
            callback_at=callback_at,
            cipher=cipher,
        )
        return {**result, **answered}

    async def _to_assistant(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        contact: Contact,
        event: InboundMessage,
        own_number: str | None,
        campaign_id: uuid.UUID | None,
        now: datetime,
    ) -> bool:
        """Queue the assistant's turn for a typed message. False when the person is in no campaign,
        so the rules answer instead."""
        talk = await self._conversation.talk_for(
            session,
            workspace_id,
            contact,
            ref=event.message_id,
            received_at=event.at,
            own_number=own_number,
            campaign_id=campaign_id,
            now=now,
        )
        if talk is None:
            return False
        await enqueue_turn(
            session,
            workspace_id=workspace_id,
            contact_id=contact.id,
            campaign_id=talk.campaign_id,
            campaign_version_id=talk.campaign_version_id,
            step={
                "trigger": "message",
                "message_id": event.message_id,
                "received_at": event.at.isoformat(),
                "own_number": own_number,
            },
            key=f"assistant:{event.message_id}",
            run_at=now + self._assistant_delay,
        )
        return True

    async def _call_me_back(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        contact: Contact,
        event: InboundMessage,
        now: datetime,
    ) -> dict:
        link = await session.scalar(
            select(CampaignContact)
            .where(CampaignContact.contact_id == contact.id, CampaignContact.status != "stopped")
            .order_by(CampaignContact.updated_at.desc())
            .limit(1)
            .with_for_update()
        )
        if link is None or contact.opted_out_at is not None:
            return {"action": "call_me_back", "scheduled": False}
        version = await session.scalar(
            text(
                "SELECT v.id FROM campaign_versions v JOIN campaigns c ON c.id = v.campaign_id "
                "WHERE c.id = :c AND v.version = c.current_version"
            ),
            {"c": link.campaign_id},
        )
        if version is None:
            return {"action": "call_me_back", "scheduled": False}
        _, spec = await load_spec(session, version)
        when = next_band_start(now, spec.calling)
        if when is None:
            return {"action": "call_me_back", "scheduled": False}
        link.status, link.final_outcome = "pending", None
        link.callback_at = link.next_eligible_at = when
        # Pressing "call me back" is the person's own request to be called. Recorded as consent
        # for one week, with the message as proof; confirmed in the legal review.
        session.add(
            ConsentRecord(
                workspace_id=workspace_id,
                contact_id=contact.id,
                channel="voice",
                basis="explicit_consent",
                source="WhatsApp call-me-back reply",
                captured_at=event.at,
                proof_ref=f"whatsapp_message:{event.message_id}"[:300],
                expires_at=event.at + timedelta(days=CALLBACK_CONSENT_DAYS),
            )
        )
        audit(
            session,
            workspace_id,
            WHATSAPP_ACTOR,
            "callback.requested",
            target_type="contact",
            target_id=contact.id,
            data={"campaign_id": str(link.campaign_id), "at": when.isoformat()},
        )
        return {"action": "call_me_back", "scheduled": True, "at": when.isoformat()}


def _turn(event: InboundMessage, reply: Reply) -> tuple[str, str]:
    """How a message from the person reads in their timeline: its kind and its text."""
    if event.kind == "flow":
        answers = reply.ask.answers if reply.ask is not None else {}
        filled = "; ".join(f"{k}: {v}" for k, v in answers.items() if v)
        return "form", f"[filled in a form] {filled}".strip()
    if event.kind in ("button", "interactive"):
        return "tap", f"[tapped] {event.text}"
    if event.kind == "other" or not event.text.strip():
        return "other", "[sent a message we cannot read, such as a photo or voice note]"
    return "text", event.text


async def _message_workspace(session: AsyncSession, provider_message_id: str) -> uuid.UUID | None:
    return await session.scalar(
        text("SELECT whatsapp_message_workspace(:m)"), {"m": provider_message_id[:200]}
    )
