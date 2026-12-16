"""When one person's own use of the phone line and the WhatsApp assistant is heavy enough to check.

People start two kinds of costly work with no limit: calling the inbound line (charged per
connected minute) and writing to the WhatsApp assistant (each message is answered by a model).
Most people do a little of each. A few, often students trying the assistant out, do far more,
and the console warns about them so a counsellor can look and, if it is not a real enquiry,
pause the assistant. Calls we make and messages we send do not count: only what the person starts.

A person is a heavy user when, in either window, any one measure reaches its limit.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Window:
    key: str
    hours: int
    calls_in: int  # calls to the inbound line
    call_minutes: int  # connected minutes on those calls
    messages: int  # WhatsApp messages they wrote, taps and forms included


WINDOWS = (
    Window("last_24h", 24, calls_in=3, call_minutes=15, messages=30),
    Window("last_7d", 24 * 7, calls_in=10, call_minutes=45, messages=100),
)


@dataclass(frozen=True, slots=True)
class Activity:
    calls_in: int
    call_seconds: int
    messages: int


def over_limits(window: Window, activity: Activity) -> list[str]:
    """The measures that reached their limit in this window, in a fixed order."""
    over = []
    if activity.calls_in >= window.calls_in:
        over.append("calls_in")
    if activity.call_seconds >= window.call_minutes * 60:
        over.append("call_minutes")
    if activity.messages >= window.messages:
        over.append("messages")
    return over
