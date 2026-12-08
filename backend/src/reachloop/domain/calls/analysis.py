"""Checks on an analyser answer that need the call record, run after the JSON Schema check.

- rule_errors: business rules. An answer that breaks one is sent back to the model once, then
  goes to human review.
- conflicts: strong tool evidence that points at a different outcome. Each one halves the
  confidence, which usually sends the call to human review.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from reachloop.domain.calls.transcript import Transcript
from reachloop.domain.campaigns.spec import CampaignSpec, OutcomeRule, ToolName

CONFLICT_PENALTY = 0.5


def evidence_present(evidence: str, fields: Mapping[str, Any], transcript: Transcript) -> bool:
    kind, _, name = evidence.partition(":")
    if kind == "tool":
        try:
            return bool(transcript.successful(ToolName(name)))
        except ValueError:
            return False
    return fields.get(name) not in (None, False, "", [], {})


def describe_evidence(evidence: str) -> str:
    kind, _, name = evidence.partition(":")
    return f"a successful {name} tool call" if kind == "tool" else f"fields.{name} set"


def _ref(rule: OutcomeRule) -> str:
    return f"{rule.when.outcome}/{rule.when.sub_label}" if rule.when.sub_label else rule.when.outcome


def describe_rules(spec: CampaignSpec) -> str:
    if not spec.outcome.rules:
        return "- No extra evidence rules."
    return "\n".join(
        f"- {_ref(rule)}: {rule.description} Needs one of: "
        + "; ".join(describe_evidence(e) for e in rule.require_any)
        for rule in spec.outcome.rules
    )


def _parse_moment(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def rule_errors(payload: Mapping[str, Any], spec: CampaignSpec, transcript: Transcript) -> list[str]:
    """Business-rule problems with a schema-valid answer. Empty means it passes."""
    errors: list[str] = []
    fields = payload["fields"]
    for rule in spec.outcome.rules_for(payload["outcome"], payload["sub_label"]):
        if not any(evidence_present(e, fields, transcript) for e in rule.require_any):
            errors.append(
                f"{_ref(rule)}: {rule.description} The call shows none of: "
                + "; ".join(describe_evidence(e) for e in rule.require_any)
                + "."
            )

    if "visit_slot" in spec.outcome.fields_schema.get("properties", {}):
        booked = transcript.booked_slots()
        value = fields.get("visit_slot")
        if value is not None:
            moment = _parse_moment(value)
            if moment is None:
                errors.append("fields.visit_slot: not an ISO date-time with a time zone.")
            elif not booked:
                errors.append("fields.visit_slot: set, but no book_visit call succeeded; use null.")
            elif moment not in booked:
                errors.append(
                    "fields.visit_slot: must equal the starts_at of a successful book_visit: "
                    + ", ".join(slot.isoformat() for slot in booked)
                    + "."
                )
        elif booked:
            errors.append(f"fields.visit_slot: null, but a visit was booked for {booked[-1].isoformat()}.")
    return errors


def conflicts(payload: Mapping[str, Any], spec: CampaignSpec, transcript: Transcript) -> list[str]:
    """Tool evidence for an outcome rule other than the one the answer chose."""
    chosen = (payload["outcome"], payload["sub_label"])
    found: list[str] = []
    for rule in spec.outcome.rules:
        if rule.when.outcome == chosen[0] and rule.when.sub_label in (None, chosen[1]):
            continue
        for evidence in rule.require_any:
            if evidence.startswith("tool:") and evidence_present(evidence, payload["fields"], transcript):
                found.append(f"{describe_evidence(evidence)} points to {_ref(rule)}")
    return found


def combined_confidence(model_confidence: float, conflict_count: int) -> float:
    return round(max(0.0, min(1.0, model_confidence)) * CONFLICT_PENALTY**conflict_count, 3)
