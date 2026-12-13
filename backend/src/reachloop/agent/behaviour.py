"""The agent's behaviour: voices, the opening line, the instructions, the grounding filter on
streamed replies, the transcript and the call's system outcome.

Everything here is pure, so it is unit-tested. The agent itself runs on Sarvam Voice Agents: the
dialler sends it the opening line and the instructions built here, and Sarvam's result is turned
into a transcript and an outcome with the recorder and conversation_outcome below.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from typing import Any
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict

from reachloop.agent.contract import VoiceSettings
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.calls.transcript import Speaker, ToolCall, Transcript, Turn
from reachloop.domain.campaigns.spec import CampaignSpec, ToolName
from reachloop.domain.compliance.rules import IST
from reachloop.domain.grounding import COUNSELLOR_WILL_CONFIRM, source_figures, unsupported
from reachloop.domain.languages import Language
from reachloop.prompts import Prompt

# --- Voices ----------------------------------------------------------------------------------


class _Voices(BaseModel):
    model_config = ConfigDict(extra="forbid")
    voices: dict[str, VoiceSettings]


@lru_cache
def voice_catalogue() -> dict[str, VoiceSettings]:
    text = resources.files("reachloop.agent").joinpath("voices.yaml").read_text(encoding="utf-8")
    return _Voices.model_validate(yaml.safe_load(text)).voices


def voices_for(spec: CampaignSpec) -> dict[str, VoiceSettings]:
    catalogue = voice_catalogue()
    result = {}
    for language, logical in spec.persona.voices.items():
        if logical not in catalogue:
            raise LookupError(f"voice {logical!r} is not in the voice catalogue")
        result[language.value] = catalogue[logical]
    return result


# --- Opening line ----------------------------------------------------------------------------


def subject_name(spec: CampaignSpec, contact_name: str | None, fields: Mapping[str, Any]) -> str:
    key = spec.audience.subject_name_field or ("student_name" if spec.field("student_name") else None)
    value = fields.get(key) if key else None
    return str(value).strip() if value else (contact_name or "")


def render_opening(
    spec: CampaignSpec, language: Language, contact_name: str | None, fields: Mapping[str, Any]
) -> str:
    """The approved disclosure line with its placeholders filled in. Spoken verbatim.

    Without a contact name the line written for that case is spoken; the spec guarantees one for
    every language whenever the name is optional.
    """
    contact_name = (contact_name or "").strip() or None
    line = None
    if contact_name is None:
        line = spec.disclosure.opening_without_contact_name.get(language)
    if line is None:
        line = spec.disclosure.opening[language]
    values = {
        "persona_name": spec.persona.name,
        "institution_name": spec.institution_name,
        "contact_name": contact_name or "",
        "subject_name": subject_name(spec, contact_name, fields),
    }
    return re.sub(r"\{([a-z_]+)\}", lambda m: values[m.group(1)], " ".join(line.split()))


# The fixed line that answers a call to an inbound line: who is speaking, in one short sentence
# that it is an AI assistant and that the call is recorded, then an offer to help. Worded the way
# a person would say it. Hindi and Malayalam await native-speaker review; other languages answer
# in English, and the agent switches when the caller speaks another.
INBOUND_OPENING: dict[Language, str] = {
    Language.ENGLISH: (
        "Thanks for calling {institution_name}, this is {persona_name}. I'm an AI assistant, "
        "and this call is recorded. How can I help?"
    ),
    Language.HINDI: (
        "{institution_name} में कॉल करने के लिए धन्यवाद, मैं {persona_name} बोल रही हूँ। बता दूँ, मैं एक "
        "एआई असिस्टेंट हूँ और यह कॉल रिकॉर्ड हो रही है। बताइए, क्या मदद करूँ?"
    ),
    Language.MALAYALAM: (
        "{institution_name}-ലേക്ക് വിളിച്ചതിന് നന്ദി, ഞാൻ {persona_name} ആണ്. ഞാനൊരു എഐ അസിസ്റ്റന്റ് ആണ്, "
        "ഈ കോൾ റെക്കോർഡ് ചെയ്യുന്നുണ്ട്. പറയൂ, എന്താണ് അറിയേണ്ടത്?"
    ),
}


def render_inbound_opening(spec: CampaignSpec, language: Language) -> tuple[Language, str]:
    """The line that answers an incoming call, and the language it is in."""
    if language not in INBOUND_OPENING:
        language = Language.ENGLISH
    values = {
        "persona_name": spec.persona.name,
        "institution_name": spec.institution_name or "us",
    }
    return language, INBOUND_OPENING[language].format_map(values)


def opening_language(spec: CampaignSpec, preferred: str | None) -> Language:
    for language in spec.persona.languages:
        if language.value == preferred:
            return language
    return spec.persona.default_language


FAREWELL: dict[Language, str] = {
    Language.ENGLISH: "Thank you for your time. A counsellor will follow up with you. Goodbye.",
    Language.HINDI: "आपके समय के लिए धन्यवाद। हमारे काउंसलर आपसे संपर्क करेंगे। नमस्ते।",
    Language.MALAYALAM: "സമയം തന്നതിന് നന്ദി. ഞങ്ങളുടെ കൗൺസിലർ നിങ്ങളെ ബന്ധപ്പെടും. നമസ്കാരം.",
}


# --- Instructions ----------------------------------------------------------------------------


def call_context(
    spec: CampaignSpec,
    *,
    contact_name: str | None,
    fields: Mapping[str, Any],
    subject_is_minor: bool,
    now: datetime,
    memory: str = "",
) -> str:
    """The per-call part of the prompt: the date and only the fields the script uses.

    A field the list left empty is not listed, so the agent asks for it instead of assuming it.
    `memory` is the person's earlier conversations, WhatsApp and calls
    (services/contact_memory.call_memory_text); it ends the context, so the agent carries on from it.
    """
    local = now.astimezone(IST)
    lines = [f"Now: {local:%A %d %B %Y, %H:%M} India time."]
    if contact_name and contact_name.strip():
        lines.append(f"Contact name: {contact_name.strip()}")
    else:
        lines.append("Contact name: not given in the enquiry. Do not guess or invent a name.")
    for contact_field in spec.contact_fields:
        if contact_field.in_prompt and contact_field.key != "contact_name":
            value = fields.get(contact_field.key)
            if value not in (None, ""):
                lines.append(f"{contact_field.label}: {value}")
    if subject_is_minor:
        lines.append("The student is a minor: speak only with the parent or guardian.")
    if memory.strip():
        lines += ["", memory.strip()]
    return "\n".join(lines)


def build_instructions(
    prompt: Prompt,
    spec: CampaignSpec,
    *,
    template_title: str,
    template_description: str,
    knowledge_pack: str,
    context: str,
) -> str:
    languages = ", ".join(language.value for language in spec.persona.languages)
    return prompt.render_system(
        persona_name=spec.persona.name,
        institution_name=spec.institution_name or "the institution",
        languages=languages,
        soft_wrap_minutes=str(max(1, spec.calling.soft_wrap_seconds // 60)),
        template_block=f"{template_title}: {template_description}",
        goal=spec.goal.description,
        success_definition=spec.goal.success_definition,
        script_steps="\n".join(f"{n}. {q}" for n, q in enumerate(spec.script.questions, 1)) or "-",
        campaign_rules="\n".join(f"- {g}" for g in spec.script.guardrails) or "-",
        knowledge_pack=knowledge_pack or "(empty: say a counsellor will confirm any detail)",
        call_context=context,
    )


def campaign_sources(spec: CampaignSpec, *, template_title: str, template_description: str) -> list[str]:
    """The campaign's own text in the instructions, which the agent may quote figures from.

    Not the prompt's wording: its examples ("for example 85,000") are not facts about anything.
    """
    return [
        spec.institution_name or "",
        f"{template_title}: {template_description}",
        spec.goal.description,
        spec.goal.success_definition,
        *spec.script.questions,
        *spec.script.guardrails,
        f"{max(1, spec.calling.soft_wrap_seconds // 60)} minutes",
    ]


def keyterms(spec: CampaignSpec, fields: Mapping[str, Any], knowledge_pack: str) -> list[str]:
    """Up to ten names to bias speech recognition: institution, area and frequent pack terms."""
    terms: list[str] = []
    for value in (spec.institution_name, fields.get("area"), spec.persona.name):
        if value and str(value) not in terms:
            terms.append(str(value)[:64])
    for word in re.findall(r"\b[A-Z][a-zA-Z]{3,}\b", knowledge_pack):
        if word not in terms and len(terms) < 10:
            terms.append(word)
    return terms[:10]


# --- Grounding on streamed replies -----------------------------------------------------------

_BOUNDARY = re.compile(r"[.!?।](?=\s)|\n")


@dataclass
class StreamingGrounder:
    """Buffers streamed text into sentences and swaps any sentence whose figure has no source."""

    allowed: frozenset[Decimal]
    language: Language
    replaced: list[str] = field(default_factory=list)
    _buffer: str = ""

    def extend(self, sources: Sequence[str]) -> None:
        extra: set[Decimal] = set()
        for source in sources:
            extra |= source_figures(source)
        self.allowed = self.allowed | frozenset(extra)

    def _check(self, sentence: str) -> str:
        if not sentence.strip():
            return sentence
        if unsupported(sentence, self.allowed):
            self.replaced.append(sentence.strip())
            fallback = COUNSELLOR_WILL_CONFIRM.get(self.language, COUNSELLOR_WILL_CONFIRM[Language.ENGLISH])
            return fallback + " "
        return sentence

    def feed(self, delta: str) -> list[str]:
        self._buffer += delta
        out: list[str] = []
        while True:
            match = _BOUNDARY.search(self._buffer)
            if match is None:
                break
            end = match.end()
            sentence, self._buffer = self._buffer[:end], self._buffer[end:]
            out.append(self._check(sentence))
        return out

    def flush(self) -> list[str]:
        sentence, self._buffer = self._buffer, ""
        return [self._check(sentence)] if sentence.strip() else []


# --- Transcript ------------------------------------------------------------------------------


@dataclass
class TranscriptRecorder:
    attempt_id: UUID
    started_at: datetime
    opening_language: str
    turns: list[Turn] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)

    def turn(
        self,
        speaker: Speaker,
        text: str,
        *,
        language: str | None,
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        interrupted: bool = False,
    ) -> None:
        text = text.strip()
        if text and len(self.turns) < 400:
            self.turns.append(
                Turn(
                    speaker=speaker,
                    text=text[:4000],
                    language=language,
                    started_at=started_at,
                    ended_at=ended_at,
                    interrupted=interrupted,
                )
            )

    def tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        ok: bool,
        result: dict[str, Any] | None,
        error: str | None,
        at: datetime,
    ) -> None:
        try:
            tool = ToolName(name)
        except ValueError:
            return  # a name the model made up is refused before it runs; nothing to record
        if len(self.tool_calls) < 100:
            self.tool_calls.append(
                ToolCall(
                    name=tool,
                    arguments=arguments,
                    ok=ok,
                    result=result,
                    error=(error or None) and error[:500],
                    at=at,
                )
            )

    def build(self, *, ended_at: datetime, end_reason: str | None) -> Transcript:
        return Transcript(
            call_attempt_id=self.attempt_id,
            started_at=self.started_at,
            ended_at=max(ended_at, self.started_at),
            opening_language=self.opening_language,
            end_reason=end_reason,
            turns=tuple(self.turns),
            tool_calls=tuple(self.tool_calls),
        )


# --- System outcome --------------------------------------------------------------------------


def conversation_outcome(tool_calls: Sequence[ToolCall]) -> tuple[SystemOutcome, datetime | None]:
    """A conversation that reached a person: do-not-call wins, then a callback unless a visit
    was booked, else the call goes to the analyser."""
    if any(c.ok and c.name is ToolName.MARK_DO_NOT_CALL for c in tool_calls):
        return SystemOutcome.DO_NOT_CALL, None
    booked = any(c.ok and c.name is ToolName.BOOK_VISIT for c in tool_calls)
    callbacks = [c for c in tool_calls if c.ok and c.name is ToolName.SCHEDULE_CALLBACK and c.result]
    if callbacks and not booked:
        return SystemOutcome.CALL_BACK_LATER, datetime.fromisoformat(callbacks[-1].result["callback_at"])
    return SystemOutcome.CONNECTED, None
