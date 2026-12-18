"""Was it a machine that answered? Voicemail and network messages, from the transcript.

Sarvam's Instant Outbound calls carry no answering-machine result, so a voicemail greeting or a
network message ("the number you have dialled is switched off") is reported as a connected call.
Those calls are recorded as voicemail instead: they are retried in another band like any
unanswered call, they are not analysed, and the workspace is not charged for them.

Two signals, either enough: the agent ended the call with the reason "voicemail" (its campaign
asks it to, from admissions 1.7.0), or the far side said one of the phrases below and nothing that
reads like a person taking part. Sarvam's transcript is in English whatever the language spoken, so
the phrases are English. A person saying "I am not available" does not match: only the wording of
recorded messages does.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from reachloop.domain.calls.transcript import Speaker, ToolCall, Turn
from reachloop.domain.campaigns.spec import ToolName

MACHINE_PHRASES = (
    "leave a message",
    "leave your message",
    "after the tone",
    "after the beep",
    "voicemail",
    "voice mail",
    "the number you have dialled",
    "the number you have dialed",
    "the number you are calling",
    "the number you are trying to reach",
    "is currently switched off",
    "is switched off",
    "is not reachable",
    "is currently not reachable",
    "out of coverage area",
    "out of network coverage",
    "the subscriber you have",
    "the subscriber you are",
    "please try after some time",
    "please try again later",
    "is busy on another call",
    "your call is being forwarded",
    "does not exist",
    "is not in service",
)
# More than this many words from the far side is a person, whatever they said.
MAX_MACHINE_WORDS = 60

_SPACE = re.compile(r"\s+")


def _said(turns: Sequence[Turn]) -> list[str]:
    return [
        _SPACE.sub(" ", t.text.casefold()) for t in turns if t.speaker is Speaker.CALLER and t.text.strip()
    ]


def nobody_spoke(turns: Sequence[Turn], tool_calls: Sequence[ToolCall]) -> bool:
    """True when the line was picked up but the far side said nothing at all, and no tool call
    shows a person took part. Recorded as unanswered: retried in another band, not analysed (an
    analyser given only the agent's opening invents an outcome) and not charged. Seen live on
    17 December 2026: a 19-second silent pickup was labelled "mark invalid"."""
    if any(call.ok and call.name not in _AGENT_ONLY_TOOLS for call in tool_calls):
        return False
    return not _said(turns)


# Tools the agent uses on its own, without anything said by a person.
_AGENT_ONLY_TOOLS = (ToolName.END_CALL, ToolName.LOOKUP_KNOWLEDGE, ToolName.SWITCH_LANGUAGE)


def machine_answered(turns: Sequence[Turn], tool_calls: Sequence[ToolCall]) -> bool:
    """True when a voicemail or network message answered the call, not a person."""
    if any(
        call.name is ToolName.END_CALL and call.arguments.get("reason") == "voicemail" for call in tool_calls
    ):
        return True
    # A person who booked, asked for a callback or opted out was there, whatever else was said.
    if any(call.ok and call.name not in _AGENT_ONLY_TOOLS for call in tool_calls):
        return False
    said = _said(turns)
    if not said:
        return False
    words = sum(len(text.split()) for text in said)
    if words > MAX_MACHINE_WORDS:
        return False
    return any(phrase in text for text in said for phrase in MACHINE_PHRASES)
