"""Calling-window arithmetic in IST."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta

from reachloop.domain.compliance.calling_rules import CallingRules, TimeBand, Weekday
from reachloop.domain.compliance.rules import IST, LEGAL_WINDOW_END, LEGAL_WINDOW_START


def to_ist(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("naive datetime; compliance checks need an aware time")
    return moment.astimezone(IST)


def legal_window_allows(start: datetime, max_duration: timedelta) -> bool:
    """True if a call starting now and running its full length stays inside 09:00–21:00 IST."""
    begin = to_ist(start)
    end = begin + max_duration
    return (
        begin.time() >= LEGAL_WINDOW_START
        and end.date() == begin.date()
        and end.time() <= LEGAL_WINDOW_END
    )


def campaign_window_allows(start: datetime, calling: CallingRules) -> bool:
    begin = to_ist(start)
    return Weekday.of(begin.date()) in calling.days and (
        calling.window_start <= begin.time() < calling.window_end
    )


def band_at(moment: datetime, calling: CallingRules) -> TimeBand | None:
    local = to_ist(moment)
    if Weekday.of(local.date()) not in calling.days:
        return None
    for band in calling.bands:
        if band.start <= local.time() < band.end:
            return band
    return None


def next_band_start(
    after: datetime,
    calling: CallingRules,
    exclude: Collection[str] = (),
    horizon_days: int = 14,
) -> datetime | None:
    """Earliest moment at or after `after` that falls in a band not in `exclude`
    and leaves room for a full-length call inside the legal window."""
    begin = to_ist(after)
    for offset in range(horizon_days + 1):
        day = begin.date() + timedelta(days=offset)
        if Weekday.of(day) not in calling.days:
            continue
        for band in calling.bands:
            if band.key in exclude:
                continue
            band_start = datetime.combine(day, band.start, IST)
            band_end = datetime.combine(day, band.end, IST)
            if band_end <= begin:
                continue
            candidate = max(band_start, begin)
            if candidate < band_end and legal_window_allows(candidate, calling.hard_stop):
                return candidate
    return None
