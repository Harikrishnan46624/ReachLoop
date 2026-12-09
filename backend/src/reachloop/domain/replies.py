"""Inbound replies are handled by rules, with no model involved (technical design, "Inbound replies").

STOP and its translations block the number on every channel; the "call me back" quick reply
books a callback; a button, list choice, finished Flow or greeting is a request (Ask) that the
conversation answers; any other text becomes a counsellor task.

Interactive replies carry the id we gave the button or row, such as "book_visit" or
"visit_people:<slot id>:2", so they need no state between messages. A template's quick reply may
come back with only its text; `button_payloads` maps the message library's button texts to ids.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ReplyAction(StrEnum):
    OPT_OUT = "opt_out"
    CALL_ME_BACK = "call_me_back"
    ASK = "ask"
    FREE_TEXT = "free_text"
    IGNORE = "ignore"


class Intent(StrEnum):
    """What a tap, choice or finished Flow asks for. The value is the id the button carries."""

    MENU = "menu"
    BOOK_VISIT = "book_visit"
    PICK_SLOT = "visit_slot"  # visit_slot:<slot id>
    PICK_PEOPLE = "visit_people"  # visit_people:<slot id>:<visitors>
    RESCHEDULE = "visit_reschedule"
    MY_VISIT = "my_visit"
    CONFIRM_VISIT = "visit_confirm"
    CANCEL_VISIT = "visit_cancel"
    DIRECTIONS = "directions"
    BROCHURE = "brochure"
    COURSES = "courses"
    NOT_INTERESTED = "not_interested"
    FEEDBACK_GREAT = "feedback_great"
    FEEDBACK_OKAY = "feedback_okay"
    FEEDBACK_POOR = "feedback_poor"
    VISIT_FORM = "flow_visit_booking"  # a finished visit booking Flow
    ENQUIRY_FORM = "flow_course_enquiry"  # a finished course enquiry Flow


# Intents a button may carry with no arguments. The two with arguments are built by the
# conversation; the two Flow intents come only from a finished Flow.
PLAIN_INTENTS = frozenset(Intent) - {
    Intent.PICK_SLOT,
    Intent.PICK_PEOPLE,
    Intent.VISIT_FORM,
    Intent.ENQUIRY_FORM,
}
MAX_VISITORS = 10
FORM_ANSWER_MAX = 300


@dataclass(frozen=True)
class Ask:
    intent: Intent
    slot_id: uuid.UUID | None = None
    visitors: int | None = None
    # A finished Flow's answers, as short strings.
    answers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Reply:
    action: ReplyAction
    ask: Ask | None = None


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
CALL_ME_BACK = frozenset(
    {"call_me_back", "call_back", "callback", "please_call", "call_me", "talk_to_counsellor"}
)
OPT_OUT_PAYLOADS = frozenset({"stop", "unsubscribe", "opt_out"})
# A greeting on its own opens the menu instead of becoming a counsellor task.
GREETINGS = frozenset(
    {"hi", "hii", "hai", "hello", "helo", "hey", "menu", "help", "namaste", "नमस्ते", "हाय", "ഹായ്", "നമസ്കാരം"}
)


def _words(text: str) -> str:
    """Lower case, punctuation and symbols removed, spaces collapsed. Letters, combining marks and
    digits stay: Hindi and Malayalam vowel signs are combining marks, which a word-character regex
    would treat as separators."""
    kept = (ch if unicodedata.category(ch)[0] in "LMN" or ch == "'" else " " for ch in text.casefold())
    return " ".join("".join(kept).split())


def _key(text: str) -> str:
    return _words(text).replace(" ", "_")


def parse_ask(payload: str) -> Ask | None:
    """The request a button or row id names, or None. Arguments are checked, never trusted."""
    head, *args = payload.strip().split(":")
    try:
        intent = Intent(head)
    except ValueError:
        return None
    if intent in PLAIN_INTENTS:
        return Ask(intent) if not args else None
    try:
        if intent is Intent.PICK_SLOT and len(args) == 1:
            return Ask(intent, slot_id=uuid.UUID(args[0]))
        if intent is Intent.PICK_PEOPLE and len(args) == 2:
            visitors = int(args[1])
            if 1 <= visitors <= MAX_VISITORS:
                return Ask(intent, slot_id=uuid.UUID(args[0]), visitors=visitors)
    except ValueError:
        return None
    return None


def _answer(value: Any) -> str:
    return " ".join(str(value).split())[:FORM_ANSWER_MAX] if value is not None else ""


def parse_form(response: Mapping[str, Any]) -> Ask | None:
    """A finished Flow's response, read by the "flow" name its last screen sends."""
    name = response.get("flow")
    if name == "visit_booking":
        try:
            slot_id = uuid.UUID(str(response.get("slot_id")))
            visitors = int(str(response.get("visitors")))
        except ValueError:
            return None
        if not 1 <= visitors <= MAX_VISITORS:
            return None
        return Ask(
            Intent.VISIT_FORM,
            slot_id=slot_id,
            visitors=visitors,
            answers={"student_name": _answer(response.get("student_name"))},
        )
    if name == "course_enquiry":
        keys = ("course", "qualification", "call_time", "question")
        return Ask(Intent.ENQUIRY_FORM, answers={k: _answer(response.get(k)) for k in keys})
    return None


def read_reply(
    kind: str,
    text: str,
    payload: str | None,
    *,
    form: Mapping[str, Any] | None = None,
    button_payloads: Mapping[str, str] | None = None,
) -> Reply:
    """What an inbound message asks for. `button_payloads` maps a button's text to its id."""
    if kind == "flow":
        ask = parse_form(form or {})
        return Reply(ReplyAction.ASK, ask) if ask else Reply(ReplyAction.IGNORE)
    if kind == "other":
        return Reply(ReplyAction.IGNORE)
    if kind in ("button", "interactive") and button_payloads and (not payload or payload == text):
        payload = button_payloads.get(_words(text), payload)
    spoken = _words(text)
    if spoken in STOP_PHRASES or (payload and _key(payload) in OPT_OUT_PAYLOADS):
        return Reply(ReplyAction.OPT_OUT)
    if (payload and _key(payload) in CALL_ME_BACK) or (
        kind in ("button", "interactive") and _key(text) in CALL_ME_BACK
    ):
        return Reply(ReplyAction.CALL_ME_BACK)
    if payload and (ask := parse_ask(payload)) is not None:
        return Reply(ReplyAction.ASK, ask)
    if kind == "text" and spoken in GREETINGS:
        return Reply(ReplyAction.ASK, Ask(Intent.MENU))
    if not text.strip():
        return Reply(ReplyAction.IGNORE)
    return Reply(ReplyAction.FREE_TEXT)


def classify_reply(kind: str, text: str, payload: str | None) -> ReplyAction:
    return read_reply(kind, text, payload).action


def button_key(text: str) -> str:
    """How a button's text is matched: case, punctuation and spacing ignored."""
    return _words(text)


# Message statuses only move forward; a later webhook never undoes "read".
STATUS_ORDER = {"queued": 0, "sent": 1, "delivered": 2, "read": 3, "replied": 4}


def next_status(current: str, incoming: str) -> str:
    if incoming == "failed":
        return "failed" if STATUS_ORDER.get(current, 0) <= STATUS_ORDER["sent"] else current
    if incoming not in STATUS_ORDER or current == "failed":
        return current
    return incoming if STATUS_ORDER[incoming] > STATUS_ORDER.get(current, 0) else current
