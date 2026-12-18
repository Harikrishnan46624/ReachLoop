"""What the agent promised on a call that no tool call backs up.

On the first live calls (16-18 December 2026) the agent's tools never reached ReachLoop, yet it
told families "the visit has been booked for Monday at 10 AM" and "a counsellor will call you in
10 minutes". Nothing was booked and nobody called. A promise in the transcript that no
successful tool call stands behind has to reach a person quickly, whatever the analyser decides.

Sarvam's transcript is in English whatever language was spoken, so the patterns are English.
"""

from __future__ import annotations

import re
from enum import StrEnum

from reachloop.domain.calls.transcript import Speaker, Transcript
from reachloop.domain.campaigns.spec import ToolName


class Promise(StrEnum):
    VISIT = "visit"  # a campus visit booked or about to be
    CALLBACK = "callback"  # the agent will call again at a time (schedule_callback)
    # A person will call: no tool books a counsellor, so this one always needs a task.
    COUNSELLOR = "counsellor"

    @property
    def phrase(self) -> str:
        return {
            Promise.VISIT: "a booked visit",
            Promise.CALLBACK: "a call back",
            Promise.COUNSELLOR: "a counsellor's call",
        }[self]


_PATTERNS: dict[Promise, re.Pattern[str]] = {
    Promise.VISIT: re.compile(
        r"\b(?:(?:visit|slot|it|that)\s+(?:has been|is|was)\s+(?:booked|confirmed|scheduled)"
        r"|(?:i(?:'ve| have)|we(?:'ve| have))\s+(?:booked|confirmed)"
        r"|i(?:'ll| will)\s+book|booked (?:you|it|that|the visit)|you(?:'re| are) booked"
        r"|see you (?:at the|on))\b",
        re.IGNORECASE,
    ),
    Promise.CALLBACK: re.compile(
        r"\b(?:i|we)\s*(?:will|'ll)\s+(?:call|ring)\s+you"
        r"|\b(?:call|ring)\s+you\s+back\s+(?:on|at|tomorrow|today|later|in)\b"
        r"|\b(?:i(?:'ve| have)|we(?:'ve| have))\s+scheduled\b",
        re.IGNORECASE,
    ),
    Promise.COUNSELLOR: re.compile(
        r"\bcounsel+ors?\b[^.?!]{0,40}\b(?:will|'ll|shall|to|should)\s+(?:call|contact|reach|ring|speak)"
        r"|\b(?:inform|tell|ask|have|get)\s+(?:a|the|our|one of our)\s+counsel+ors?\b"
        r"|\bsomeone from the (?:admission|admissions) (?:office|team) will (?:call|contact)",
        re.IGNORECASE,
    ),
}

# The tool call that makes each promise true. Nothing makes a counsellor's call true.
_BACKED_BY: dict[Promise, tuple[ToolName, ...]] = {
    Promise.VISIT: (ToolName.BOOK_VISIT,),
    Promise.CALLBACK: (ToolName.SCHEDULE_CALLBACK,),
    Promise.COUNSELLOR: (),
}


# A sentence ends at . ! or ?; a question offers, it does not promise.
_SENTENCES = re.compile(r"[^.!?]+[.!?]*")


def _statements(transcript: Transcript) -> list[str]:
    return [
        sentence.strip()
        for turn in transcript.turns
        if turn.speaker is Speaker.AGENT
        for sentence in _SENTENCES.findall(turn.text)
        if sentence.strip() and not sentence.strip().endswith("?")
    ]


def promises_made(transcript: Transcript) -> list[Promise]:
    """Every kind of promise the agent stated (not asked), in a fixed order."""
    statements = _statements(transcript)
    return [
        promise
        for promise, pattern in _PATTERNS.items()
        if any(pattern.search(sentence) for sentence in statements)
    ]


def unbacked_promises(transcript: Transcript) -> list[Promise]:
    """Promises the agent spoke that no successful tool call made true."""
    return [
        promise
        for promise in promises_made(transcript)
        if not any(transcript.successful(tool) for tool in _BACKED_BY[promise])
    ]
