"""Load what evaluate_dial needs for many contacts at once: consents, opt-outs, the caller ID.

Shared by the eligibility preview, the dialler and the callback tool, so all three apply the
same rules to the same data.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import CallerId, CampaignContact, ConsentRecord, Contact, OptOut
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.compliance.eligibility import DialFacts
from reachloop.domain.compliance.rules import ConsentBasis
from reachloop.services.workspaces import chunked


async def active_caller(session: AsyncSession, spec: CampaignSpec) -> CallerId | None:
    if not spec.caller_id_ids:
        return None
    return await session.scalar(
        select(CallerId)
        .where(CallerId.id.in_(spec.caller_id_ids), CallerId.status == "active")
        .order_by(CallerId.created_at)
        .limit(1)
    )


async def load_dial_facts(
    session: AsyncSession,
    spec: CampaignSpec,
    rows: Sequence[tuple[CampaignContact, Contact]],
    *,
    now: datetime,
    caller: CallerId | None = None,
    requested_callbacks: frozenset[uuid.UUID] = frozenset(),
) -> dict[uuid.UUID, DialFacts]:
    """DialFacts per contact id. `caller` defaults to the campaign's first active caller ID."""
    if caller is None:
        caller = await active_caller(session, spec)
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
            caller_id_series=caller.series if caller else None,
            caller_id_declared=bool(caller and caller.declaration_ref),
            contact_invalid=contact.invalid_reason is not None,
            opted_out=contact.phone_hash in opted_out,
            dnd_categories=frozenset(contact.dnd_categories) if contact.dnd_categories is not None else None,
            dnd_checked_at=contact.dnd_checked_at,
            enquiry_at=contact.enquiry_at,
            consent_bases=frozenset(consents.get(contact.id, ())),
            attempts_made=link.attempts,
            tried_bands=frozenset(link.tried_bands),
            is_requested_callback=contact.id in requested_callbacks,
        )
        for link, contact in rows
    }
