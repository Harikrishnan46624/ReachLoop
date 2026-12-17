"""Calling-window arithmetic in IST."""

from __future__ import annotations

from collections.abc import Collection, Mapping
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
        begin.time() >= LEGAL_WINDOW_START and end.date() == begin.date() and end.time() <= LEGAL_WINDOW_END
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


def best_next_band(
    after: datetime,
    calling: CallingRules,
    *,
    exclude: Collection[str] = (),
    answer_rates: Mapping[str, float] | None = None,
    answered_bands: Collection[str] = (),
    max_extra_wait: timedelta = timedelta(hours=24),
) -> datetime | None:
    """Like next_band_start, but prefers the band people are most likely to pick up in.

    Among the untried bands, those that start within `max_extra_wait` of the earliest are
    compared: a band this person has answered in before wins, then the band with the best answer
    rate across the workspace. Bands with no rate (too few calls to tell) count as average. With no
    rates and no history this is exactly next_band_start.
    """
    earliest = next_band_start(after, calling, exclude=exclude)
    if earliest is None or not (answer_rates or answered_bands):
        return earliest
    rates = dict(answer_rates or {})
    average = sum(rates.values()) / len(rates) if rates else 0.0
    best: tuple[float, datetime] | None = None
    for band in calling.bands:
        if band.key in exclude:
            continue
        others = [b.key for b in calling.bands if b.key != band.key]
        start = next_band_start(after, calling, exclude=[*exclude, *others])
        if start is None or start - earliest > max_extra_wait:
            continue
        score = (1.0 if band.key in answered_bands else 0.0) + rates.get(band.key, average)
        if best is None or score > best[0] or (score == best[0] and start < best[1]):
            best = (score, start)
    return best[1] if best else earliest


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
