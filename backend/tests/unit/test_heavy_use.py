"""The limits that mark a person's own calls and WhatsApp messages as heavy use."""

from reachloop.domain.heavy_use import WINDOWS, Activity, over_limits

DAY, WEEK = WINDOWS


def test_light_use_is_not_flagged():
    assert over_limits(DAY, Activity(calls_in=2, call_seconds=14 * 60, messages=29)) == []
    assert over_limits(WEEK, Activity(calls_in=9, call_seconds=44 * 60, messages=99)) == []


def test_each_limit_flags_on_its_own_when_reached():
    assert over_limits(DAY, Activity(calls_in=3, call_seconds=0, messages=0)) == ["calls_in"]
    assert over_limits(DAY, Activity(calls_in=1, call_seconds=15 * 60, messages=0)) == ["call_minutes"]
    assert over_limits(DAY, Activity(calls_in=0, call_seconds=0, messages=30)) == ["messages"]
    assert over_limits(WEEK, Activity(calls_in=10, call_seconds=45 * 60, messages=100)) == [
        "calls_in",
        "call_minutes",
        "messages",
    ]


def test_the_week_has_wider_limits_than_the_day():
    assert DAY.hours < WEEK.hours
    for field in ("calls_in", "call_minutes", "messages"):
        assert getattr(DAY, field) < getattr(WEEK, field)
