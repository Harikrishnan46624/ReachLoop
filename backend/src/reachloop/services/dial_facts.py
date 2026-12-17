"""Load what evaluate_dial needs for many contacts at once: consents, opt-outs, the caller ID.

Shared by the eligibility preview, the dialler and the callback tool, so all three apply the
same rules to the same data.

The number a call goes out from is the campaign's first active caller ID when the campaign
attaches any (the workspace's own numbers), and otherwise the platform's number. A campaign that
attaches caller IDs never falls back to the platform's number, even when none of them is active:
switching numbers is the workspace's decision, not something that happens on its own.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from reachloop.config import Settings
from reachloop.db.models import CallAttempt, CallerId, CampaignContact, ConsentRecord, Contact, OptOut
from reachloop.domain.campaigns.publish_checks import CallerIdInfo
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.compliance.eligibility import DialFacts
from reachloop.domain.compliance.rules import ConsentBasis
from reachloop.services.workspaces import caller_series, chunked

UnansweredAttempt = aliased(CallAttempt)


@dataclass(frozen=True, slots=True)
class DialingNumber:
    """The number a call shows: one of the workspace's caller IDs, or the platform's number."""

    number_e164: str
    series: str | None  # "140" or "1600"; None for a number in neither series
    declared: bool
    trunk_ref: str | None = None  # the caller ID's own trunk, tried before the platform's
    caller_id_id: uuid.UUID | None = None  # None for the platform's number
    any_series: bool = False  # the platform's number only, when the settings allow it

    @property
    def source(self) -> Literal["own", "platform"]:
        return "platform" if self.caller_id_id is None else "own"

    @classmethod
    def of(cls, caller: CallerId) -> DialingNumber:
        return cls(
            number_e164=caller.number_e164,
            series=caller.series,
            declared=caller.declaration_ref is not None,
            trunk_ref=caller.trunk_ref,
            caller_id_id=caller.id,
        )

    def info(self) -> CallerIdInfo:
        return CallerIdInfo(
            series=self.series, declared=self.declared, active=True, any_series=self.any_series
        )


def platform_number(settings: Settings) -> DialingNumber | None:
    """The platform's calling number from the settings, or None while it is not set up."""
    number = settings.platform_caller_number
    if not number:
        return None
    return DialingNumber(
        number_e164=number,
        series=caller_series(number),
        declared=bool(settings.platform_caller_declaration_ref),
        any_series=settings.platform_caller_any_series,
    )


async def active_caller(session: AsyncSession, spec: CampaignSpec) -> CallerId | None:
    """The campaign's first active caller ID of the workspace's own, if it attaches any."""
    if not spec.caller_id_ids:
        return None
    return await session.scalar(
        select(CallerId)
        .where(CallerId.id.in_(spec.caller_id_ids), CallerId.status == "active")
        .order_by(CallerId.created_at)
        .limit(1)
    )


async def dialing_number(
    session: AsyncSession, spec: CampaignSpec, platform: DialingNumber | None
) -> DialingNumber | None:
    """The number the campaign's next call goes out from; None when it has none to use."""
    if not spec.caller_id_ids:
        return platform
    caller = await active_caller(session, spec)
    return DialingNumber.of(caller) if caller is not None else None


async def attempt_number(
    session: AsyncSession, attempt: CallAttempt, spec: CampaignSpec, platform: DialingNumber | None
) -> DialingNumber | None:
    """The number a call attempt goes out from, as the dialler chose it when it opened the attempt."""
    if attempt.caller_id_id is not None:
        caller = await session.get(CallerId, attempt.caller_id_id)
        return DialingNumber.of(caller) if caller is not None else None
    return platform if not spec.caller_id_ids else None


async def load_dial_facts(
    session: AsyncSession,
    spec: CampaignSpec,
    rows: Sequence[tuple[CampaignContact, Contact]],
    *,
    now: datetime,
    number: DialingNumber | None,
    requested_callbacks: frozenset[uuid.UUID] = frozenset(),
) -> dict[uuid.UUID, DialFacts]:
    """DialFacts per contact id, for calls from `number` (see dialing_number)."""
    contact_ids = [contact.id for _, contact in rows]
    consents: dict[uuid.UUID, set[ConsentBasis]] = defaultdict(set)
    opted_out: set[bytes] = set()
    for batch in chunked(contact_ids):
        records = await session.execute(
            select(ConsentRecord.contact_id, ConsentRecord.basis).where(
                ConsentRecord.contact_id.in_(batch),
                ConsentRecord.channel == "voice",
                # Enquiry proofs stay visible after expiry so the reason reads "period expired".
                or_(
                    ConsentRecord.basis == "enquiry",
                    ConsentRecord.expires_at.is_(None),
                    ConsentRecord.expires_at > now,
                ),
            )
        )
        for contact_id, basis in records.all():
            consents[contact_id].add(ConsentBasis(basis))
    elsewhere, streaks = await _call_history(session, rows)
    for batch in chunked([contact.phone_hash for _, contact in rows]):
        opted_out.update(
            await session.scalars(
                select(OptOut.phone_hash).where(OptOut.phone_hash.in_(batch), OptOut.reversed_at.is_(None))
            )
        )
    return {
        contact.id: DialFacts(
            campaign_type=spec.campaign_type,
            sector=spec.sector,
            calling=spec.calling,
            caller_id_series=number.series if number else None,
            caller_id_declared=bool(number and number.declared),
            caller_id_any_series=bool(number and number.any_series),
            contact_invalid=contact.invalid_reason is not None,
            opted_out=contact.phone_hash in opted_out,
            dnd_categories=frozenset(contact.dnd_categories) if contact.dnd_categories is not None else None,
            dnd_checked_at=contact.dnd_checked_at,
            enquiry_at=contact.enquiry_at,
            consent_bases=frozenset(consents.get(contact.id, ())),
            attempts_made=link.attempts,
            tried_bands=frozenset(link.tried_bands),
            is_requested_callback=contact.id in requested_callbacks,
            is_manual_retry=link.retry_requested_at is not None,
            called_elsewhere_at=max(
                (at for campaign, at in elsewhere.get(contact.id, ()) if campaign != link.campaign_id),
                default=None,
            ),
            unanswered_streak=streaks.get(contact.id, 0),
        )
        for link, contact in rows
    }


UNANSWERED = ("no_answer", "busy", "voicemail")


async def _call_history(
    session: AsyncSession, rows: Sequence[tuple[CampaignContact, Contact]]
) -> tuple[dict[uuid.UUID, list[tuple[uuid.UUID, datetime]]], dict[uuid.UUID, int]]:
    """Per contact: the last outbound dial per campaign, and the unanswered dials since the last
    answered one (any campaign, either direction)."""
    last: dict[uuid.UUID, list[tuple[uuid.UUID, datetime]]] = defaultdict(list)
    streaks: dict[uuid.UUID, int] = {}
    for batch in chunked([contact.id for _, contact in rows]):
        dials = await session.execute(
            select(CallAttempt.contact_id, CallAttempt.campaign_id, func.max(CallAttempt.started_at))
            .where(
                CallAttempt.contact_id.in_(batch),
                CallAttempt.direction == "outbound",
                CallAttempt.started_at.is_not(None),
            )
            .group_by(CallAttempt.contact_id, CallAttempt.campaign_id)
        )
        for contact_id, campaign_id, at in dials.all():
            last[contact_id].append((campaign_id, at))
        answered = (
            select(func.max(CallAttempt.started_at))
            .where(
                CallAttempt.contact_id == UnansweredAttempt.contact_id,
                CallAttempt.answered_at.is_not(None),
                CallAttempt.system_outcome.not_in(UNANSWERED),
            )
            .scalar_subquery()
        )
        counts = await session.execute(
            select(UnansweredAttempt.contact_id, func.count())
            .where(
                UnansweredAttempt.contact_id.in_(batch),
                UnansweredAttempt.system_outcome.in_(UNANSWERED),
                UnansweredAttempt.started_at > func.coalesce(answered, text("'-infinity'::timestamptz")),
            )
            .group_by(UnansweredAttempt.contact_id)
        )
        streaks.update({contact_id: int(n) for contact_id, n in counts.all()})
    return last, streaks
