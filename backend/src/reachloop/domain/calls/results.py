"""What each system outcome of a dial means: does it use an attempt, and what happens next.

From the "System outcomes" table of the technical design.
"""

from __future__ import annotations

from enum import StrEnum


class SystemOutcome(StrEnum):
    CONNECTED = "connected"
    NO_ANSWER = "no_answer"
    BUSY = "busy"
    VOICEMAIL = "voicemail"
    CALL_BACK_LATER = "call_back_later"
    DO_NOT_CALL = "do_not_call"
    TRUNK_FAILURE = "trunk_failure"
    PLATFORM_FAILURE = "platform_failure"


# A trunk or platform failure is ours, not the contact's: it is retried at once, without using an attempt.
USES_ATTEMPT = frozenset(set(SystemOutcome) - {SystemOutcome.TRUNK_FAILURE, SystemOutcome.PLATFORM_FAILURE})

# Nobody spoke with the agent; the next try goes to an unused time band.
UNREACHED = frozenset({SystemOutcome.NO_ANSWER, SystemOutcome.BUSY, SystemOutcome.VOICEMAIL})


def system_outcome_for_sip(status: int) -> SystemOutcome:
    """Map the SIP status of a failed dial to a system outcome."""
    # 404, 484 and 604 (number does not exist) use an attempt too, so a dead number stops being dialled.
    if status in (404, 408, 480, 484, 487, 604):
        return SystemOutcome.NO_ANSWER
    if status in (486, 600, 603):
        return SystemOutcome.BUSY
    if 500 <= status <= 599:
        return SystemOutcome.TRUNK_FAILURE
    return SystemOutcome.PLATFORM_FAILURE
