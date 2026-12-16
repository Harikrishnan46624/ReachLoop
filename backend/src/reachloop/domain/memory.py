"""A contact's memory: one timeline and one set of notes per person, across WhatsApp and calls.

The timeline (conversation_turns) is what happened, in order: every WhatsApp message in and out,
every analysed call's summary. The notes (contact_memories) are what the WhatsApp assistant keeps
from it: a short summary, the facts the person gave, what they asked about, what is still open and
the next step. The assistant rewrites the notes after every exchange and every call; the voice
agent reads them, with the recent timeline, at the start of a call.

What is on record (a booked visit, a requested call time) comes from the database, never from the
notes. The notes are a model's writing, so they may be wrong, and nothing in them is acted on
without a check.

Everything here is pure: rendering for prompts and the JSON Schema the model's notes must match.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from reachloop.domain.compliance.rules import IST

SPEAKERS = ("person", "assistant", "agent", "counsellor", "system")
CHANNELS = ("whatsapp", "call")

Speaker = Literal["person", "assistant", "agent", "counsellor", "system"]
Channel = Literal["whatsapp", "call"]

SUMMARY_MAX = 800
FACTS_MAX = 12
ASKED_MAX = 10
OPEN_MAX = 8
TURN_TEXT_MAX = 1000  # what one timeline line keeps of a long message or call summary

# A memory carries no contact details: the model is told so, and these are removed if it does not.
# A date written YYYY-MM-DD is not a number: "2026-12-09 18:00", a requested call time, has 12 digits.
_PHONE = re.compile(r"(?<!\d)(?!\d{4}-\d{2}-\d{2}(?!\d))(?:\+?\d[\s-]?){10,13}(?!\d)")
_TAG = re.compile(r"</?\s*(timeline|messages|memory)\s*>", re.IGNORECASE)


# --- The notes -------------------------------------------------------------------------------


class _Note(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fact(_Note):
    name: str = Field(min_length=1, max_length=40)
    value: str = Field(min_length=1, max_length=200)


class OpenItem(_Note):
    item: str = Field(min_length=1, max_length=200)
    owner: Literal["whatsapp", "call", "counsellor"]


class Memory(_Note):
    summary: str = Field("", max_length=SUMMARY_MAX)
    facts: tuple[Fact, ...] = Field((), max_length=FACTS_MAX)
    asked_about: tuple[str, ...] = Field((), max_length=ASKED_MAX)
    open_items: tuple[OpenItem, ...] = Field((), max_length=OPEN_MAX)
    next_step: str = Field("", max_length=300)

    @property
    def empty(self) -> bool:
        return not (self.summary or self.facts or self.asked_about or self.open_items or self.next_step)

    def scrubbed(self) -> Memory:
        """The same notes with anything that looks like a phone number taken out."""

        def clean(text: str) -> str:
            return _PHONE.sub("[number removed]", text)

        return Memory(
            summary=clean(self.summary)[:SUMMARY_MAX],
            facts=tuple(Fact(name=f.name, value=clean(f.value)[:200]) for f in self.facts),
            asked_about=tuple(clean(a)[:80] for a in self.asked_about),
            open_items=tuple(OpenItem(item=clean(o.item)[:200], owner=o.owner) for o in self.open_items),
            next_step=clean(self.next_step)[:300],
        )


def memory_json_schema() -> dict[str, Any]:
    """The notes as a strict structured-output schema: every property required, nothing extra."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["summary", "facts", "asked_about", "open_items", "next_step"],
        "properties": {
            "summary": {"type": "string", "maxLength": SUMMARY_MAX},
            "facts": {
                "type": "array",
                "maxItems": FACTS_MAX,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "value"],
                    "properties": {
                        "name": {"type": "string", "minLength": 1, "maxLength": 40},
                        "value": {"type": "string", "minLength": 1, "maxLength": 200},
                    },
                },
            },
            "asked_about": {
                "type": "array",
                "maxItems": ASKED_MAX,
                "items": {"type": "string", "minLength": 1, "maxLength": 80},
            },
            "open_items": {
                "type": "array",
                "maxItems": OPEN_MAX,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["item", "owner"],
                    "properties": {
                        "item": {"type": "string", "minLength": 1, "maxLength": 200},
                        "owner": {"enum": ["whatsapp", "call", "counsellor"]},
                    },
                },
            },
            "next_step": {"type": "string", "maxLength": 300},
        },
    }


def render_memory(memory: Memory) -> str:
    if memory.empty:
        return "(nothing yet: this is the first conversation)"
    lines = [f"Summary: {memory.summary or '-'}"]
    if memory.facts:
        lines.append("Facts the person gave:")
        lines += [f"- {f.name}: {f.value}" for f in memory.facts]
    if memory.asked_about:
        lines.append(f"Asked about: {', '.join(memory.asked_about)}")
    if memory.open_items:
        lines.append("Still open:")
        lines += [f"- [{o.owner}] {o.item}" for o in memory.open_items]
    if memory.next_step:
        lines.append(f"Next step: {memory.next_step}")
    return "\n".join(lines)


# --- The timeline ----------------------------------------------------------------------------


@dataclass(frozen=True)
class TimelineEntry:
    at: datetime
    channel: Channel
    speaker: Speaker
    kind: str
    text: str
    ref: str = ""  # the source_ref of the row it was read from


_WHO = {
    ("whatsapp", "person"): "WhatsApp, person",
    ("whatsapp", "assistant"): "WhatsApp, us",
    ("whatsapp", "counsellor"): "WhatsApp, counsellor",
    ("whatsapp", "system"): "WhatsApp, us (template)",
    ("call", "agent"): "Phone call",
    ("call", "system"): "Phone call",
}


def short_moment(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%a %d %b %H:%M").replace(" 0", " ")


def _line(entry: TimelineEntry) -> str:
    who = _WHO.get((entry.channel, entry.speaker), f"{entry.channel}, {entry.speaker}")
    text = _TAG.sub("[tag removed]", " ".join(entry.text.split()))[:TURN_TEXT_MAX]
    return f"[{short_moment(entry.at)}] {who}: {text}"


def render_timeline(entries: Sequence[TimelineEntry], *, max_chars: int) -> str:
    """The most recent entries that fit in `max_chars`, oldest first."""
    kept: list[str] = []
    used = 0
    for entry in reversed(entries):
        line = _line(entry)
        if used + len(line) + 1 > max_chars:
            break
        kept.append(line)
        used += len(line) + 1
    if not kept:
        return "(no earlier messages or calls)"
    dropped = len(entries) - len(kept)
    head = [f"({dropped} earlier entries are covered by the memory summary)"] if dropped else []
    return "\n".join([*head, *reversed(kept)])


# --- What is on record -----------------------------------------------------------------------


@dataclass(frozen=True)
class SentDocument:
    """A document the person was sent on WhatsApp, by the assistant or by a counsellor."""

    at: datetime
    name: str
    by: Literal["assistant", "counsellor"]


@dataclass(frozen=True)
class OnRecord:
    """Facts from the database, true whatever the notes say."""

    visit_at: datetime | None = None
    visitors: int | None = None
    call_at: datetime | None = None  # a call the person asked for, still to happen
    calls_stopped: bool = False
    whatsapp_window_open: bool = False
    documents_sent: tuple[SentDocument, ...] = ()  # oldest first


def long_moment(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%A %d %B, %I:%M %p").replace(" 0", " ")


def render_on_record(record: OnRecord) -> str:
    lines = []
    if record.visit_at is not None:
        people = f", {record.visitors} people" if record.visitors else ""
        lines.append(f"- Campus visit booked for {long_moment(record.visit_at)}{people}.")
    else:
        lines.append("- No campus visit booked.")
    if record.call_at is not None:
        lines.append(f"- A call to this person is scheduled for {long_moment(record.call_at)}.")
    if record.calls_stopped:
        lines.append("- Calls to this person have stopped.")
    if record.documents_sent:
        sent = "; ".join(
            f"{d.name} ({short_moment(d.at)}, by {'a counsellor' if d.by == 'counsellor' else 'us'})"
            for d in record.documents_sent
        )
        lines.append(f"- Already sent to them on WhatsApp: {sent}. Send one again only if they ask for it.")
    lines.append(
        "- The person messaged us on WhatsApp in the last 24 hours."
        if record.whatsapp_window_open
        else "- The person has not messaged us on WhatsApp in the last 24 hours."
    )
    return "\n".join(lines)


def call_memory(memory: Memory, entries: Iterable[TimelineEntry], record: OnRecord, *, max_chars: int) -> str:
    """The block a call's context ends with: what happened before this call, for the voice agent."""
    entries = list(entries)
    if memory.empty and not entries:
        return ""
    return "\n".join(
        [
            "Earlier conversations with this person (our notes; the facts on record are always correct):",
            render_memory(memory),
            "On record:",
            render_on_record(record),
            "Recent messages and calls, oldest first:",
            render_timeline(entries, max_chars=max_chars),
        ]
    )
