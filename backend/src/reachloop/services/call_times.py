"""When do people pick up? Answer rates by time band, learned from the workspace's own calls.

Retries go to the untried band people are most likely to answer in (windows.best_next_band). A band
needs MIN_DIALS outbound dials in the last LOOKBACK before its rate is trusted; until then it counts
as average, so a new workspace retries exactly as before.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import CallAttempt
from reachloop.domain.calls.results import SystemOutcome

LOOKBACK = timedelta(days=60)
MIN_DIALS = 20
# Dials that reached the person's phone and so say something about the hour: not our failures.
COUNTED = tuple(
    o.value for o in SystemOutcome if o not in (SystemOutcome.TRUNK_FAILURE, SystemOutcome.PLATFORM_FAILURE)
)
PICKED_UP = (
    SystemOutcome.CONNECTED.value,
    SystemOutcome.CALL_BACK_LATER.value,
    SystemOutcome.DO_NOT_CALL.value,
)


async def band_stats(session: AsyncSession, now: datetime) -> dict[str, tuple[int, int]]:
    """band key -> (dials, picked up) over the lookback, outbound calls only."""
    rows = await session.execute(
        select(
            CallAttempt.band,
            func.count(),
            func.count().filter(CallAttempt.system_outcome.in_(PICKED_UP)),
        )
        .where(
            CallAttempt.direction == "outbound",
            CallAttempt.band.is_not(None),
            CallAttempt.started_at >= now - LOOKBACK,
            CallAttempt.system_outcome.in_(COUNTED),
        )
        .group_by(CallAttempt.band)
    )
    return {band: (int(dials), int(picked)) for band, dials, picked in rows.all()}


async def answer_rates(session: AsyncSession, now: datetime) -> dict[str, float]:
    """band key -> share of dials picked up, for bands with enough dials to tell."""
    return {
        band: picked / dials
        for band, (dials, picked) in (await band_stats(session, now)).items()
        if dials >= MIN_DIALS
    }


async def answered_bands(session: AsyncSession, contact_id: uuid.UUID) -> set[str]:
    """The bands this person has picked up in before, in any campaign."""
    return set(
        await session.scalars(
            select(CallAttempt.band)
            .where(
                CallAttempt.contact_id == contact_id,
                CallAttempt.band.is_not(None),
                CallAttempt.system_outcome.in_(PICKED_UP),
            )
            .distinct()
        )
    )
