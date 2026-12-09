"""The WhatsApp assistant's answer: the contract the model must meet and the rules that check it.

The model reads and writes; rules decide. Its answer is one JSON object, checked here in three
layers before anything is sent or changed:

1. the JSON Schema (strict structured output, so a well-behaved model always passes it);
2. business rules: an action's arguments make sense for the event, a requested call time is in the
   next 14 days, a hand-off says why;
3. grounding: each sentence of the reply that states a figure no source gives is replaced with
   "a counsellor will confirm" (domain/grounding.py, the same check the voice agent's replies get).

An answer that fails layer 1 or 2 goes back to the model once with the problems listed. The
action is only a choice from a fixed list; the service carries it out with the same code the
buttons use, after its own checks.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from reachloop.domain.compliance.rules import IST
from reachloop.domain.grounding import GroundedText, allowed_figures, ground
from reachloop.domain.languages import Language
from reachloop.domain.memory import Memory, memory_json_schema

REPLY_MAX = 1000
CALL_AHEAD = timedelta(days=14)
# Below this the reply is not sent: the person gets the rule-based answer and a counsellor a task.
MIN_CONFIDENCE = 0.4

Trigger = Literal["message", "call"]


class Action(StrEnum):
    NONE = "none"
    SCHEDULE_CALL = "schedule_call"
    OFFER_VISIT_TIMES = "offer_visit_times"
    SHOW_MY_VISIT = "show_my_visit"
    SEND_BROCHURE = "send_brochure"
    SEND_DIRECTIONS = "send_directions"
    HANDOFF = "handoff"
    CONFIRM_NOT_INTERESTED = "confirm_not_interested"
    CONFIRM_STOP = "confirm_stop"


# Actions that only make sense as an answer to the person's own message. After a call the voice
# agent has already handled these, through its tools and the call's outcome.
MESSAGE_ONLY = frozenset(
    {Action.SCHEDULE_CALL, Action.CONFIRM_NOT_INTERESTED, Action.CONFIRM_STOP, Action.SHOW_MY_VISIT}
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CallTime(_Strict):
    date: dt.date
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")

    def moment(self) -> datetime:
        hour, minute = map(int, self.time.split(":"))
        return datetime.combine(self.date, dt.time(hour, minute), IST)


class Answer(_Strict):
    reply: str = Field(max_length=REPLY_MAX)
    language: str
    action: Action
    call_at: CallTime | None
    handoff_reason: str | None = Field(max_length=200)
    memory: Memory
    confidence: float = Field(ge=0, le=1)


def answer_json_schema(languages: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["reply", "language", "action", "call_at", "handoff_reason", "memory", "confidence"],
        "properties": {
            "reply": {"type": "string", "maxLength": REPLY_MAX},
            "language": {"enum": list(languages)},
            "action": {"enum": [a.value for a in Action]},
            "call_at": {
                "anyOf": [
                    {"type": "null"},
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["date", "time"],
                        "properties": {
                            "date": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
                            "time": {"type": "string", "pattern": r"^([01]\d|2[0-3]):[0-5]\d$"},
                        },
                    },
                ]
            },
            "handoff_reason": {"type": ["string", "null"], "maxLength": 200},
            "memory": memory_json_schema(),
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
    }


@dataclass(frozen=True)
class Checked:
    """A parsed answer, or the problems that stop it."""

    answer: Answer | None
    errors: tuple[str, ...]


def check_answer(
    payload: Mapping[str, Any], languages: Sequence[str], *, trigger: Trigger, now: datetime
) -> Checked:
    """Layers 1 and 2. Empty errors mean the answer may be used."""
    validator = Draft202012Validator(answer_json_schema(languages))
    schema_errors = [
        f"{'.'.join(map(str, e.absolute_path)) or 'answer'}: {e.message}"
        for e in sorted(validator.iter_errors(dict(payload)), key=lambda e: list(e.absolute_path))
    ]
    if schema_errors:
        return Checked(None, tuple(schema_errors[:10]))
    try:
        answer = Answer.model_validate(payload)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(map(str, e['loc'])) or 'answer'}: {e['msg']}" for e in exc.errors(include_url=False)
        ]
        return Checked(None, tuple(problems[:10]))

    errors: list[str] = []
    if trigger == "message" and not answer.reply.strip():
        errors.append("reply: empty, but the person wrote to us; answer them.")
    if answer.call_at is not None and answer.action is not Action.SCHEDULE_CALL:
        errors.append("call_at: set, but the action is not schedule_call; use null.")
    if answer.call_at is not None:
        moment = answer.call_at.moment()
        if moment <= now:
            asked = f"{answer.call_at.date} {answer.call_at.time}"
            errors.append(f"call_at: {asked} is in the past (now is {now.astimezone(IST):%Y-%m-%d %H:%M}).")
        elif moment > now + CALL_AHEAD:
            errors.append("call_at: more than 14 days ahead; ask the person for an earlier time.")
    if answer.action is Action.HANDOFF and not (answer.handoff_reason or "").strip():
        errors.append("handoff_reason: say why a counsellor is needed.")
    if trigger == "call" and answer.action in MESSAGE_ONLY:
        errors.append(f"action: {answer.action.value} is only for answering a message; use none.")
    return Checked(answer, tuple(errors))


def grounded_reply(answer: Answer, sources: Iterable[str]) -> GroundedText:
    """Layer 3: the reply with each sentence that states an unsourced figure replaced."""
    try:
        language = Language(answer.language)
    except ValueError:
        language = Language.ENGLISH
    allowed: frozenset[Decimal] = allowed_figures(sources)
    return ground(answer.reply, allowed, language)


def calling_hours(days: Sequence[str], start: dt.time, end: dt.time) -> str:
    """ "Mon to Sat, 10:00 to 19:00 India time", for the prompt and the confirmation."""
    order = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    picked = [d for d in order if d in days]
    if not picked:
        return "on no day"
    names = {d: d.capitalize() for d in order}
    contiguous = picked == order[order.index(picked[0]) : order.index(picked[0]) + len(picked)]
    span = (
        f"{names[picked[0]]} to {names[picked[-1]]}"
        if contiguous and len(picked) > 2
        else ", ".join(names[d] for d in picked)
    )
    return f"{span}, {start:%H:%M} to {end:%H:%M} India time"
