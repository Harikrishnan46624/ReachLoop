"""Inbound replies are handled by rules, with no model involved (technical design, "Inbound replies").

STOP and its translations block the number on every channel; the "call me back" quick reply
books a callback; any other text becomes a counsellor task.
"""

from __future__ import annotations

import unicodedata
from enum import StrEnum


class ReplyAction(StrEnum):
    OPT_OUT = "opt_out"
    CALL_ME_BACK = "call_me_back"
    FREE_TEXT = "free_text"
    IGNORE = "ignore"


# Matched on the whole message, so "please don't stop calling" is not an opt-out. The Hindi and
# Malayalam words need review by native speakers before the pilot.
STOP_PHRASES = frozenset(
    {
        "stop",
        "stop all",
        "stop calls",
        "stop calling",
        "stop messages",
        "unsubscribe",
        "opt out",
        "optout",
        "do not call",
        "dont call",
        "don't call",
        "no more calls",
        "remove me",
        "रोकें",
        "बंद करें",
        "बंद करो",
        "स्टॉप",
        "നിർത്തുക",
        "നിർത്തൂ",
        "സ്റ്റോപ്പ്",
    }
)
CALL_ME_BACK = frozenset({"call_me_back", "call_back", "callback", "please_call", "call_me"})


def _words(text: str) -> str:
    """Lower case, punctuation and symbols removed, spaces collapsed. Letters, combining marks and
    digits stay: Hindi and Malayalam vowel signs are combining marks, which a word-character regex
    would treat as separators."""
    kept = (ch if unicodedata.category(ch)[0] in "LMN" or ch == "'" else " " for ch in text.casefold())
    return " ".join("".join(kept).split())


def _key(text: str) -> str:
    return _words(text).replace(" ", "_")


def classify_reply(kind: str, text: str, payload: str | None) -> ReplyAction:
    if kind == "other":
        return ReplyAction.IGNORE
    spoken = _words(text)
    if spoken in STOP_PHRASES or (payload and _key(payload) in {"stop", "unsubscribe", "opt_out"}):
        return ReplyAction.OPT_OUT
    if (payload and _key(payload) in CALL_ME_BACK) or (
        kind in ("button", "interactive") and _key(text) in CALL_ME_BACK
    ):
        return ReplyAction.CALL_ME_BACK
    if not text.strip():
        return ReplyAction.IGNORE
    return ReplyAction.FREE_TEXT


# Message statuses only move forward; a later webhook never undoes "read".
STATUS_ORDER = {"queued": 0, "sent": 1, "delivered": 2, "read": 3, "replied": 4}


def next_status(current: str, incoming: str) -> str:
    if incoming == "failed":
        return "failed" if STATUS_ORDER.get(current, 0) <= STATUS_ORDER["sent"] else current
    if incoming not in STATUS_ORDER or current == "failed":
        return current
    return incoming if STATUS_ORDER[incoming] > STATUS_ORDER.get(current, 0) else current
