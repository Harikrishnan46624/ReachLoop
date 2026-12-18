"""The call analyser: transcript in, schema-valid outcome out.

1. Render the versioned prompt from the transcript, tool log, the contact fields the script uses
   and the campaign's outcome definitions.
2. Ask the model gateway for a strict JSON-schema answer.
3. Validate it twice: against the outcome JSON Schema, then against business rules.
4. On failure, send the problems back once and ask for a corrected answer.
5. Combine the model's confidence with deterministic agreement from the tool log.

The result is "valid", "needs_review" (low confidence, or still invalid after the repair round) or
"failed" (no model answer at all). The analyser never writes anything; callers persist the result.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from reachloop.domain.calls.analysis import combined_confidence, conflicts, describe_rules, rule_errors
from reachloop.domain.calls.transcript import Transcript
from reachloop.domain.campaigns.outcome_schema import model_json_schema, validate_outcome
from reachloop.domain.campaigns.spec import NO_SUB_LABEL, CampaignSpec
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.types import (
    Attribution,
    BudgetExceeded,
    ChatMessage,
    JsonSchemaFormat,
    ModelCall,
    ModelError,
)
from reachloop.observability import tracing
from reachloop.prompts import Prompt

PURPOSE = "call_analysis"
SCHEMA_NAME = "call_outcome"
MAX_ROUNDS = 2  # the first answer and one repair

Status = Literal["valid", "needs_review", "failed"]


@dataclass(frozen=True)
class Analysis:
    status: Status
    prompt_ref: str
    prompt_sha256: str
    payload: dict[str, Any] | None = None
    model: str | None = None
    model_confidence: float | None = None
    confidence: float = 0.0
    conflicts: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    # The final answer passed the JSON Schema (it may still break a business rule).
    schema_valid: bool = False
    rounds: int = 0
    calls: tuple[ModelCall, ...] = field(default=())
    failure: str | None = None
    # True when the failure is worth retrying later (a provider outage), False when it is not (over budget).
    retryable: bool = False

    def record(self) -> dict[str, Any]:
        """What the outcome row keeps about how this answer was produced, for audit and evaluation."""
        return {
            "status": self.status,
            "prompt": self.prompt_ref,
            "prompt_sha256": self.prompt_sha256,
            "model": self.model,
            "model_confidence": self.model_confidence,
            "confidence": self.confidence,
            "conflicts": list(self.conflicts),
            "errors": list(self.errors),
            "rounds": self.rounds,
            "failure": self.failure,
            "requests": len(self.calls),
            "latency_ms": sum(c.latency_ms for c in self.calls),
            "cost_inr": str(sum((c.cost_inr for c in self.calls), 0)),
        }


# --- Prompt inputs ---------------------------------------------------------------------------

_TRANSCRIPT_TAG = re.compile(r"</?\s*transcript\s*>", re.IGNORECASE)


def prompt_fields(spec: CampaignSpec, values: Mapping[str, Any]) -> dict[str, Any]:
    """Data minimisation: only fields the campaign marks in_prompt reach the model."""
    allowed = {f.key for f in spec.contact_fields if f.in_prompt}
    return {k: v for k, v in values.items() if k in allowed and v not in (None, "")}


def _labels(spec: CampaignSpec) -> str:
    lines = []
    for label in spec.outcome.labels:
        line = f"- {label.key} ({label.label}): {label.description}"
        if label.sub_labels:
            line += f" Sub-labels: {', '.join(label.sub_labels)}."
        if label.signals:
            line += f" Signals: {'; '.join(label.signals)}."
        lines.append(line)
    return "\n".join(lines)


def _tool_log(transcript: Transcript) -> str:
    if not transcript.tool_calls:
        return "- none"
    lines = []
    for number, call in enumerate(transcript.tool_calls, 1):
        arguments = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)
        outcome = (
            f"ok {json.dumps(call.result or {}, ensure_ascii=False, sort_keys=True)}"
            if call.ok
            else f"failed: {call.error or 'no reason given'}"
        )
        lines.append(f"{number}. {call.name.value}({arguments}) -> {outcome}")
    return "\n".join(lines)


def _transcript(transcript: Transcript) -> str:
    if not transcript.turns:
        return "(no speech recorded)"
    lines = []
    for number, turn in enumerate(transcript.turns, 1):
        text = _TRANSCRIPT_TAG.sub("[tag removed]", " ".join(turn.text.split()))
        suffix = " [interrupted]" if turn.interrupted else ""
        lines.append(f"[{number}] {turn.speaker.value} ({turn.language or '?'}): {text}{suffix}")
    return "\n".join(lines)


def _type_names(schema: Mapping[str, Any]) -> str:
    kinds = schema.get("type", "string")
    kinds = kinds if isinstance(kinds, list) else [kinds]
    return " or ".join(str(kind) for kind in kinds)


def field_guide(spec: CampaignSpec) -> str:
    """One line per outcome field: its type, its options and the campaign's description of it."""
    lines = []
    for name, schema in spec.outcome.fields_schema.get("properties", {}).items():
        options = schema.get("enum") or (schema.get("items") or {}).get("enum")
        line = f"- {name} ({_type_names(schema)})"
        if options:
            line += ": one of " + ", ".join("null" if o is None else str(o) for o in options)
        description = " ".join(str(schema.get("description") or "").split())
        if description:
            line += f". {description}"
        lines.append(line)
    return "\n".join(lines) or "- none"


def tidy_fields(payload: dict[str, Any], spec: CampaignSpec) -> dict[str, Any]:
    """Each list field without repeats and within its maxItems. A model can repeat one item until
    its token limit (seen live, 16 December 2026: "fees" about 400 times), which is no answer."""
    fields = payload.get("fields")
    if not isinstance(fields, dict):
        return payload
    properties = spec.outcome.fields_schema.get("properties", {})
    tidied = dict(fields)
    for name, value in fields.items():
        if not isinstance(value, list):
            continue
        unique: list[Any] = []
        for item in value:
            if item not in unique:
                unique.append(item)
        limit = (properties.get(name) or {}).get("maxItems")
        tidied[name] = unique[:limit] if isinstance(limit, int) else unique
    return {**payload, "fields": tidied}


def prompt_values(spec: CampaignSpec, transcript: Transcript, contact: Mapping[str, Any]) -> dict[str, Any]:
    fields = prompt_fields(spec, contact)
    return {
        "field_guide": field_guide(spec),
        "institution_name": spec.institution_name or "the institution",
        "label_definitions": _labels(spec),
        "evidence_rules": describe_rules(spec),
        "next_actions": ", ".join(spec.outcome.next_actions),
        "summary_max_chars": spec.outcome.summary_max_chars,
        "goal": spec.goal.description,
        "success_definition": spec.goal.success_definition,
        "call_facts": (
            f"{transcript.duration_seconds} s long, opened in {transcript.opening_language}, "
            f"ended by {transcript.end_reason or 'unknown'}, caller spoke {transcript.caller_words()} words"
        ),
        "contact_fields": "\n".join(f"- {k}: {v}" for k, v in fields.items()) or "- none",
        "tool_log": _tool_log(transcript),
        "transcript": _transcript(transcript),
    }


# --- The analyser ----------------------------------------------------------------------------


class CallAnalyser:
    def __init__(self, gateway: ModelGateway, prompt: Prompt) -> None:
        if prompt.repair is None:
            raise ValueError("the call analyser prompt needs a repair message")
        self._gateway = gateway
        self.prompt = prompt

    def _base(self, status: Status, **values: Any) -> Analysis:
        return Analysis(status=status, prompt_ref=self.prompt.ref, prompt_sha256=self.prompt.sha256, **values)

    async def analyse(
        self,
        spec: CampaignSpec,
        transcript: Transcript,
        contact: Mapping[str, Any],
        attribution: Attribution,
    ) -> Analysis:
        with tracing.observe(
            "analyse-call",
            as_type="chain",
            input=tracing.content({"transcript": _transcript(transcript)}),
            version=self.prompt.ref,
            metadata={
                "prompt": self.prompt.ref,
                "prompt_sha256": self.prompt.sha256,
                "call_attempt_id": str(attribution.source_id) if attribution.source_id else None,
                "duration_seconds": transcript.duration_seconds,
                "opening_language": transcript.opening_language,
                "end_reason": transcript.end_reason,
            },
        ) as step:
            analysis = await self._analyse(spec, transcript, contact, attribution)
            outcome = analysis.payload.get("outcome") if analysis.payload else None
            step.update(
                output={
                    "status": analysis.status,
                    "outcome": outcome if isinstance(outcome, str) else None,
                    "confidence": analysis.confidence,
                    "summary": tracing.content(analysis.payload.get("summary") if analysis.payload else None),
                },
                metadata={
                    "rounds": analysis.rounds,
                    "model": analysis.model,
                    "schema_valid": analysis.schema_valid,
                    "errors": len(analysis.errors),
                    "conflicts": len(analysis.conflicts),
                    "retryable": analysis.retryable,
                },
                level="ERROR"
                if analysis.status == "failed"
                else ("WARNING" if analysis.status == "needs_review" else None),
                status_message=analysis.failure
                or (f"{len(analysis.errors)} rule errors" if analysis.errors else None),
            )
            return analysis

    async def _analyse(
        self,
        spec: CampaignSpec,
        transcript: Transcript,
        contact: Mapping[str, Any],
        attribution: Attribution,
    ) -> Analysis:
        values = prompt_values(spec, transcript, contact)
        # Each prompt version takes its own variables; an older one has no field guide.
        messages: list[ChatMessage] = self.prompt.render(
            **{name: values[name] for name in self.prompt.variables}
        )
        response_format = JsonSchemaFormat(SCHEMA_NAME, model_json_schema(spec.outcome))
        calls: list[ModelCall] = []
        payload: dict[str, Any] | None = None
        model: str | None = None
        errors: list[str] = []
        schema_valid = False
        round_number = 0

        for round_number in range(1, MAX_ROUNDS + 1):
            try:
                result = await self._gateway.structured(PURPOSE, messages, response_format, attribution)
            except ModelError as exc:
                calls.extend(exc.calls)
                if payload is not None:
                    break  # keep the invalid first answer for the reviewer
                return self._base(
                    "failed",
                    rounds=round_number,
                    calls=tuple(calls),
                    failure=str(exc),
                    retryable=not isinstance(exc, BudgetExceeded),
                )
            calls.extend(result.calls)
            payload, model = tidy_fields(result.data, spec), result.model
            errors = validate_outcome(payload, spec.outcome)
            schema_valid = not errors
            if schema_valid:
                errors = rule_errors(payload, spec, transcript)
            if not errors:
                break
            if round_number < MAX_ROUNDS:
                messages = [
                    *messages,
                    ChatMessage("assistant", json.dumps(payload, ensure_ascii=False)),
                    self.prompt.render_repair(errors),
                ]

        assert payload is not None
        if errors:
            return self._base(
                "needs_review",
                payload=payload,
                model=model,
                model_confidence=_number(payload.get("confidence")),
                errors=tuple(errors),
                schema_valid=schema_valid,
                rounds=round_number,
                calls=tuple(calls),
            )

        found = conflicts(payload, spec, transcript)
        model_confidence = float(payload["confidence"])
        confidence = combined_confidence(model_confidence, len(found))
        return self._base(
            "valid" if confidence >= spec.outcome.confidence_threshold else "needs_review",
            payload=payload,
            model=model,
            model_confidence=model_confidence,
            confidence=confidence,
            conflicts=tuple(found),
            schema_valid=True,
            rounds=round_number,
            calls=tuple(calls),
        )


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


# The label stored when no usable answer exists. It is never a campaign label, so it never counts
# as Unclear in the funnel, and the playbook ignores it until a reviewer relabels the call.
UNANALYSED = "unanalysed"


def placeholder_outcome() -> dict[str, Any]:
    """Outcome values for a call without a usable answer; the reviewer sets the real ones."""
    return {
        "outcome": UNANALYSED,
        "sub_label": NO_SUB_LABEL,
        "fields": {},
        "summary": "",
        "language": "",
        "next_action": "human_review",
    }
