"""The agent's behaviour that needs no LiveKit: voices, the opening line, the instructions,
the grounding filter on streamed replies, the transcript and the call's system outcome.

Everything here is pure, so it is unit-tested; the LiveKit worker only wires it to audio.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from typing import Any
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict

from reachloop.agent.contract import UsageReport, VoiceSettings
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


def subject_name(spec: CampaignSpec, contact_name: str, fields: Mapping[str, Any]) -> str:
    key = spec.audience.subject_name_field or ("student_name" if spec.field("student_name") else None)
    value = fields.get(key) if key else None
    return str(value).strip() if value else contact_name


def render_opening(
    spec: CampaignSpec, language: Language, contact_name: str, fields: Mapping[str, Any]
) -> str:
    """The approved disclosure line with its placeholders filled in. Spoken verbatim."""
    line = spec.disclosure.opening[language]
    values = {
        "persona_name": spec.persona.name,
        "institution_name": spec.institution_name,
        "contact_name": contact_name,
        "subject_name": subject_name(spec, contact_name, fields),
    }
    return re.sub(r"\{([a-z_]+)\}", lambda m: values[m.group(1)], " ".join(line.split()))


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
    contact_name: str,
    fields: Mapping[str, Any],
    subject_is_minor: bool,
    now: datetime,
) -> str:
    """The per-call part of the prompt: the date and only the fields the script uses."""
    local = now.astimezone(IST)
    lines = [f"Now: {local:%A %d %B %Y, %H:%M} India time."]
    lines.append(f"Contact name: {contact_name}")
    for contact_field in spec.contact_fields:
        if contact_field.in_prompt and contact_field.key != "contact_name":
            value = fields.get(contact_field.key)
            if value not in (None, ""):
                lines.append(f"{contact_field.label}: {value}")
    if subject_is_minor:
        lines.append("The student is a minor: speak only with the parent or guardian.")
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

MACHINE_CATEGORIES = frozenset({"machine-vm", "machine-ivr", "machine-screening", "machine-unavailable"})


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


def usage_report(model_usage: Iterable[Any], *, session_seconds: float, sip_seconds: float) -> UsageReport:
    """Sum a session's per-model usage (LiveKit's model_usage entries) into the dial's report.

    Text-to-speech characters are kept per voice model, as Malayalam's model costs more.
    """
    report = UsageReport(session_seconds=round(session_seconds, 1), sip_seconds=round(sip_seconds, 1))
    for usage in model_usage:
        kind = getattr(usage, "type", "")
        model = str(getattr(usage, "model", "") or "")[:100]
        if kind == "llm_usage":
            report.llm_input_tokens += int(usage.input_tokens or 0)
            report.llm_cached_tokens += int(usage.input_cached_tokens or 0)
            report.llm_output_tokens += int(usage.output_tokens or 0)
        elif kind == "tts_usage":
            characters = int(usage.characters_count or 0)
            report.tts_characters += characters
            if model and characters:
                by_model = report.tts_characters_by_model
                by_model[model] = by_model.get(model, 0) + characters
        elif kind == "stt_usage":
            report.stt_seconds += float(usage.audio_duration or 0)
            report.stt_model = model or report.stt_model
    return report
