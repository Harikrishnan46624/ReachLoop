"""A campaign's calling window, days, retry bands and limits."""

from __future__ import annotations

from datetime import date, time, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.domain.compliance.rules import LEGAL_WINDOW_END, LEGAL_WINDOW_START


class Weekday(StrEnum):
    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"

    @classmethod
    def of(cls, day: date) -> Weekday:
        return _WEEK[day.weekday()]


_WEEK = list(Weekday)


class TimeBand(BaseModel):
    """Part of the calling day. Each retry goes to a band not yet tried."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")
    start: time
    end: time


def _default_bands() -> tuple[TimeBand, ...]:
    return (
        TimeBand(key="morning", start=time(10), end=time(13)),
        TimeBand(key="afternoon", start=time(13), end=time(16)),
        TimeBand(key="evening", start=time(16), end=time(19)),
    )


class CallingRules(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window_start: time = time(10)
    window_end: time = time(19)
    days: tuple[Weekday, ...] = (
        Weekday.MON,
        Weekday.TUE,
        Weekday.WED,
        Weekday.THU,
        Weekday.FRI,
        Weekday.SAT,
    )
    bands: tuple[TimeBand, ...] = Field(default_factory=_default_bands)
    max_attempts: int = Field(3, ge=1, le=5)
    max_concurrent_calls: int = Field(30, ge=1, le=100)
    soft_wrap_seconds: int = Field(180, ge=60, le=600)
    hard_stop_seconds: int = Field(480, ge=120, le=900)
    # A person called by another of the workspace's campaigns this recently is not called again
    # yet, so two campaigns do not ring the same family on the same day. 0 turns it off.
    cross_campaign_gap_hours: int = Field(24, ge=0, le=168)
    # A number that has not answered this many calls in a row, across every campaign of the
    # workspace, is not dialled again: it is switched off, wrong or never picked up.
    give_up_after_unanswered: int = Field(6, ge=2, le=20)

    @property
    def hard_stop(self) -> timedelta:
        return timedelta(seconds=self.hard_stop_seconds)

    @model_validator(mode="after")
    def _check(self) -> CallingRules:
        if not (LEGAL_WINDOW_START <= self.window_start < self.window_end <= LEGAL_WINDOW_END):
            raise ValueError("the calling window must sit inside the legal window, 09:00 to 21:00 IST")
        if not self.days:
            raise ValueError("at least one calling day is needed")
        if len(set(self.days)) != len(self.days):
            raise ValueError("calling days repeat")
        if self.soft_wrap_seconds >= self.hard_stop_seconds:
            raise ValueError("the soft wrap-up must come before the hard stop")
        self._check_bands()
        return self

    def _check_bands(self) -> None:
        bands = self.bands
        if not bands:
            raise ValueError("at least one time band is needed")
        if len({band.key for band in bands}) != len(bands):
            raise ValueError("time band keys repeat")
        if bands[0].start != self.window_start or bands[-1].end != self.window_end:
            raise ValueError("time bands must start and end with the calling window")
        for band in bands:
            if band.start >= band.end:
                raise ValueError(f"time band {band.key!r} ends before it starts")
        for first, second in zip(bands, bands[1:], strict=False):
            if first.end != second.start:
                raise ValueError("time bands must follow each other without gaps or overlaps")
