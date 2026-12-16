"""The change feed: events the database writes when shared data changes, read with a cursor.

Events are written by a trigger (migration 0014), so they commit with the change or not at all.
Each names one object: a reader fetches it from the data API, where its key's scopes apply.

Ordering and completeness: identity ids are handed out before transactions commit, so ids alone
cannot be a cursor: a transaction that commits late would land behind a reader that has moved on.
The feed therefore orders by (txid, id) and returns only events whose transaction is older than the
oldest one still running (the snapshot's xmin). Anything committed later has a larger txid, so it
lands after every cursor already handed out.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import DataEvent
from reachloop.services.common import invalid

# Event type -> the scope needed to see it. Kept in step with migration 0014.
EVENT_TYPES: dict[str, str] = {
    "contact.created": "contacts:read",
    "contact.updated": "contacts:read",
    "contact.opted_out": "contacts:read",
    "contact.erased": "contacts:read",
    "enrolment.updated": "contacts:read",
    "call.completed": "calls:read",
    "call.updated": "calls:read",
    "call.analysed": "calls:read",
    "call.reviewed": "calls:read",
    "visit.booked": "visits:read",
    "visit.cancelled": "visits:read",
}

EVENT_DESCRIPTIONS: dict[str, str] = {
    "contact.created": "A contact was added (by upload, typing in, or an inbound call or message).",
    "contact.updated": "A contact's shared details changed.",
    "contact.opted_out": "A contact asked not to be contacted again. Stop contacting them elsewhere too.",
    "contact.erased": "A contact was erased. Delete your copy.",
    "enrolment.updated": "A contact's progress in a campaign changed (status, final outcome, callback).",
    "call.completed": "A call ended and its result is known.",
    "call.updated": "A call's result changed after it was reported (a late result arrived).",
    "call.analysed": "A call's outcome and summary are ready.",
    "call.reviewed": "A person reviewed or corrected a call's outcome.",
    "visit.booked": "A campus visit was booked.",
    "visit.cancelled": "A campus visit booking was cancelled.",
}

# Object type -> the data API path a reader fetches it from.
OBJECT_PATHS = {
    "contact": "/v1/data/contacts/{id}",
    "enrolment": "/v1/data/enrolments/{id}",
    "call": "/v1/data/calls/{id}",
    "visit": "/v1/data/visits/{id}",
}


def event_types_for(scopes: list[str] | frozenset[str]) -> list[str]:
    return [t for t, scope in EVENT_TYPES.items() if scope in scopes]


def public_event_id(event_id: int) -> str:
    return f"evt_{event_id}"


@dataclass(frozen=True)
class FeedCursor:
    txid: int
    id: int

    def encode(self) -> str:
        raw = json.dumps({"x": self.txid, "i": self.id}, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    @classmethod
    def decode(cls, value: str) -> FeedCursor:
        try:
            raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
            data = json.loads(raw)
            cursor = cls(txid=int(data["x"]), id=int(data["i"]))
        except (binascii.Error, ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise invalid("cursor_invalid", "The cursor is not one this API issued.") from None
        if cursor.txid < 0 or cursor.id < 0:
            raise invalid("cursor_invalid", "The cursor is not one this API issued.")
        return cursor


async def read_feed(
    session: AsyncSession,
    *,
    types: list[str],
    after: FeedCursor | None,
    created_after: datetime | None,
    limit: int,
) -> tuple[list[DataEvent], FeedCursor | None, bool]:
    """Return (events, the cursor to resume from, whether more are ready now).

    The cursor is returned even when no events were found, so a reader that polls an empty feed
    keeps its place. Row-level security confines the read to the session's workspace."""
    if not types:
        return [], after, False
    horizon = await session.scalar(text("SELECT pg_snapshot_xmin(pg_current_snapshot())::text::bigint"))
    query = select(DataEvent).where(DataEvent.type.in_(types), DataEvent.txid < horizon)
    if after is not None:
        query = query.where(
            or_(
                DataEvent.txid > after.txid,
                and_(DataEvent.txid == after.txid, DataEvent.id > after.id),
            )
        )
    if created_after is not None:
        query = query.where(DataEvent.created_at > created_after)
    rows = list((await session.scalars(query.order_by(DataEvent.txid, DataEvent.id).limit(limit + 1))).all())
    more = len(rows) > limit
    rows = rows[:limit]
    cursor = FeedCursor(rows[-1].txid, rows[-1].id) if rows else after
    return rows, cursor, more


async def feed_start(session: AsyncSession) -> FeedCursor:
    """A cursor at the current end of the feed: take it before a backfill, then follow from it."""
    horizon = await session.scalar(text("SELECT pg_snapshot_xmin(pg_current_snapshot())::text::bigint"))
    return FeedCursor(txid=max(int(horizon) - 1, 0), id=2**62)
