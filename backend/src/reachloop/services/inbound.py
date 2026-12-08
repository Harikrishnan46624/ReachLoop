"""WhatsApp webhooks: verify, store, then apply delivery statuses and replies.

Each event is stored encrypted before it is processed, keyed on the provider's id, so a
redelivered webhook is recognised and changes nothing. The workspace comes from the provider's
phone number id, through a SECURITY DEFINER lookup; everything after that runs inside that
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

from reachloop.channels.whatsapp_cloud import InboundMessage, StatusEvent, parse_webhook
from reachloop.db.models import (
    CampaignContact,
    ConsentRecord,
    Contact,
    InboundEvent,
    Message,
    Task,
)
from reachloop.db.session import Database
from reachloop.domain.compliance.windows import next_band_start
from reachloop.domain.phone import PhoneError, normalize_phone
from reachloop.domain.replies import ReplyAction, classify_reply, next_status
from reachloop.security.crypto import keyed_hash
from reachloop.services.calls import load_spec, masked_from_last4
from reachloop.services.common import Actor, KeyRing, audit
from reachloop.services.opt_outs import block_phone_hash

logger = logging.getLogger("reachloop.whatsapp")

WHATSAPP_ACTOR = Actor("system", "whatsapp-webhook", "owner")
REPLY_TASK_DUE = timedelta(hours=1)
CALLBACK_CONSENT_DAYS = 7


@dataclass
class InboxCounts:
    stored: int = 0
    duplicates: int = 0
    unknown_number: int = 0


class WhatsAppInbox:
    def __init__(
        self, db: Database, keyring: KeyRing, *, phone_hash_key: bytes, default_region: str = "IN"
    ) -> None:
        self._db = db
        self._keyring = keyring
        self._hash_key = phone_hash_key
        self._region = default_region

    async def handle(self, payload: dict, *, now: datetime) -> InboxCounts:
        counts = InboxCounts()
        workspaces: dict[str, uuid.UUID | None] = {}
        for event in parse_webhook(payload):
            if event.phone_number_id not in workspaces:
                async with self._db.unscoped() as session:
                    workspaces[event.phone_number_id] = await session.scalar(
                        text("SELECT whatsapp_account_workspace(:p)"), {"p": event.phone_number_id}
                    )
            workspace_id = workspaces[event.phone_number_id]
            if workspace_id is None:
                counts.unknown_number += 1
                logger.warning("webhook for an unknown WhatsApp number id; event dropped")
                continue
            async with self._db.tenant(workspace_id) as session:
                stored = await self._store(session, workspace_id, event)
                if stored is None:
                    counts.duplicates += 1
                    continue
                counts.stored += 1
                if isinstance(event, StatusEvent):
                    result = await self._status(session, event)
                else:
                    result = await self._message(session, workspace_id, event, now)
                await session.execute(
                    InboundEvent.__table__.update()
                    .where(InboundEvent.id == stored)
                    .values(processed_at=now, result=result)
                )
        return counts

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
        self, session: AsyncSession, workspace_id: uuid.UUID, event: InboundMessage, now: datetime
    ) -> dict:
        try:
            phone = normalize_phone(event.from_e164, self._region)
        except PhoneError:
            return {"action": "ignored", "reason": "bad_sender"}
        phone_hash = keyed_hash(phone.e164, self._hash_key)
        contact = await session.scalar(select(Contact).where(Contact.phone_hash == phone_hash))
        if event.context_message_id:
            replied = await session.scalar(
                select(Message)
                .where(Message.provider_message_id == event.context_message_id)
                .with_for_update()
            )
            if replied is not None:
                replied.status = next_status(replied.status, "replied")
                replied.replied_at = replied.replied_at or event.at

        action = classify_reply(event.kind, event.text, event.payload)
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
        if action is ReplyAction.CALL_ME_BACK:
            return await self._call_me_back(session, workspace_id, contact, event, now)
        if action is ReplyAction.FREE_TEXT:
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
            return {"action": action.value, "task": True}
        return {"action": action.value}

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
