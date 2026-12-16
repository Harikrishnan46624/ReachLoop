"""Reads for the data API: one workspace's objects, in pages, shaped as the public contract.

Lists are ordered by (created_at, id) and paged with an opaque cursor, which makes a full backfill
stable however large. Changes after the backfill come from the event feed (data_events). Row-level
security confines every query to the key's workspace; nothing here filters by workspace itself.

Personal data is tiered by scope. Full phone numbers (contacts:phone) and transcripts
(transcripts:read) are never returned for a contact who opted out, and each read of them is audited.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.api.data_schemas import (
    CallData,
    ContactData,
    OutcomeData,
    TranscriptData,
    TranscriptTurn,
    VisitData,
    VisitSlotData,
)
from reachloop.db.models import (
    CallAttempt,
    CallTranscript,
    Contact,
    Outcome,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.calls.transcript import Transcript
from reachloop.security.crypto import FieldCipher
from reachloop.services.calls import masked_from_last4
from reachloop.services.common import invalid

MAX_LIMIT = 500
DEFAULT_LIMIT = 100
MAX_IDS = 100


@dataclass(frozen=True)
class ListCursor:
    created_at: datetime
    id: uuid.UUID

    def encode(self) -> str:
        raw = json.dumps({"t": self.created_at.isoformat(), "i": str(self.id)}, separators=(",", ":"))
        return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()

    @classmethod
    def decode(cls, value: str) -> ListCursor:
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            data = json.loads(raw)
            cursor = cls(datetime.fromisoformat(data["t"]), uuid.UUID(data["i"]))
        except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise invalid("cursor_invalid", "The cursor is not one this API issued.") from None
        if cursor.created_at.tzinfo is None:
            raise invalid("cursor_invalid", "The cursor is not one this API issued.")
        return cursor


def parse_ids(value: str | None) -> list[uuid.UUID] | None:
    if value is None:
        return None
    parts = [p.strip() for p in value.split(",") if p.strip()]
    if not parts or len(parts) > MAX_IDS:
        raise invalid("ids_invalid", f"Give 1 to {MAX_IDS} comma-separated ids.")
    try:
        return [uuid.UUID(p) for p in parts]
    except ValueError:
        raise invalid("ids_invalid", "Every id must be a UUID.") from None


def page_query(
    query: Select[Any],
    created_col: Any,
    id_col: Any,
    *,
    cursor: str | None,
    created_after: datetime | None,
    limit: int,
) -> Select[Any]:
    if cursor is not None:
        after = ListCursor.decode(cursor)
        query = query.where(
            or_(created_col > after.created_at, and_(created_col == after.created_at, id_col > after.id))
        )
    if created_after is not None:
        query = query.where(created_col > created_after)
    return query.order_by(created_col, id_col).limit(limit + 1)


def finish_page(rows: Sequence[Any], limit: int, key: Any) -> tuple[list[Any], str | None, bool]:
    """Trim the look-ahead row; return (rows, next cursor, has_more)."""
    rows = list(rows)
    more = len(rows) > limit
    rows = rows[:limit]
    if not more or not rows:
        return rows, None, False
    created_at, row_id = key(rows[-1])
    return rows, ListCursor(created_at, row_id).encode(), True


# --- Contacts -----------------------------------------------------------------------------------


def contact_data(contact: Contact, cipher: FieldCipher | None) -> ContactData:
    """`cipher` is given only when the key holds contacts:phone."""
    phone = None
    if cipher is not None and contact.opted_out_at is None:
        phone = cipher.decrypt_text(contact.phone_ciphertext, "contact.phone")
    return ContactData(
        id=contact.id,
        name=contact.name,
        phone_masked=masked_from_last4(contact.phone_last4),
        phone_last4=contact.phone_last4,
        phone=phone,
        language=contact.language,
        subject_is_minor=contact.subject_is_minor,
        enquiry_at=contact.enquiry_at,
        enquiry_source=contact.enquiry_source,
        fields=contact.fields or {},
        opted_out=contact.opted_out_at is not None,
        opted_out_at=contact.opted_out_at,
        invalid_reason=contact.invalid_reason,
        created_at=contact.created_at,
        updated_at=contact.updated_at,
    )


# --- Calls --------------------------------------------------------------------------------------


def outcome_data(outcome: Outcome) -> OutcomeData:
    review = outcome.review
    if review:
        # The reviewer's correction stands in for the model's answer. The reviewer's private note
        # stays in the console.
        return OutcomeData(
            label=review.get("outcome", outcome.label),
            sub_label=review.get("sub_label", outcome.sub_label),
            summary=review.get("summary") or outcome.summary,
            next_action=review.get("next_action", outcome.next_action),
            fields=review.get("fields") or {},
            language=review.get("language") or outcome.language,
            confidence=None,
            status=outcome.validation_status,
            reviewed_at=outcome.reviewed_at,
            analysed_at=outcome.created_at,
        )
    return OutcomeData(
        label=outcome.label,
        sub_label=outcome.sub_label,
        summary=outcome.summary,
        next_action=outcome.next_action,
        fields=outcome.fields or {},
        language=outcome.language,
        confidence=outcome.confidence,
        status=outcome.validation_status,
        reviewed_at=outcome.reviewed_at,
        analysed_at=outcome.created_at,
    )


def calls_query() -> Select[Any]:
    has_transcript = exists().where(CallTranscript.call_attempt_id == CallAttempt.id).label("has_transcript")
    return select(CallAttempt, Outcome, has_transcript).outerjoin(
        Outcome, Outcome.call_attempt_id == CallAttempt.id
    )


def call_data(attempt: CallAttempt, outcome: Outcome | None, has_transcript: bool) -> CallData:
    return CallData(
        id=attempt.id,
        campaign_id=attempt.campaign_id,
        contact_id=attempt.contact_id,
        direction=attempt.direction,
        attempt_no=attempt.attempt_no,
        result=attempt.system_outcome,
        started_at=attempt.started_at,
        answered_at=attempt.answered_at,
        ended_at=attempt.ended_at,
        duration_seconds=attempt.duration_seconds,
        cost_inr=attempt.cost_inr,
        has_transcript=bool(has_transcript),
        outcome=outcome_data(outcome) if outcome is not None else None,
        created_at=attempt.created_at,
    )


def transcript_data(attempt_id: uuid.UUID, transcript: Transcript) -> TranscriptData:
    # The agent's tool log stays out: its arguments and results are internal plumbing.
    return TranscriptData(
        call_id=attempt_id,
        started_at=transcript.started_at,
        ended_at=transcript.ended_at,
        opening_language=transcript.opening_language,
        end_reason=transcript.end_reason,
        turns=[
            TranscriptTurn(
                speaker=str(turn.speaker), text=turn.text, language=turn.language, started_at=turn.started_at
            )
            for turn in transcript.turns
        ],
    )


# --- Visits -------------------------------------------------------------------------------------


def visits_query() -> Select[Any]:
    return select(VisitBooking, VisitSlot).join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)


def visit_data(booking: VisitBooking, slot: VisitSlot) -> VisitData:
    return VisitData(
        id=booking.id,
        contact_id=booking.contact_id,
        campaign_id=booking.campaign_id,
        call_id=booking.call_attempt_id,
        visitors=booking.visitors,
        status=booking.status,
        slot=VisitSlotData(id=slot.id, label=slot.label, starts_at=slot.starts_at, ends_at=slot.ends_at),
        created_at=booking.created_at,
    )


async def contact_opted_out(session: AsyncSession, contact_id: uuid.UUID) -> bool:
    return (await session.scalar(select(Contact.opted_out_at).where(Contact.id == contact_id))) is not None
