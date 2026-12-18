"""The strict JSON Schema every call outcome must satisfy, built from a campaign's outcome spec.

The post-call analyser sends this schema as its structured-output format, then validates the
reply twice: against the schema here, then against business rules in the analyser.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator

from reachloop.domain.campaigns.spec import NO_SUB_LABEL, OutcomeSpec

OUTCOME_KEYS = ("outcome", "sub_label", "confidence", "language", "fields", "summary", "next_action")


def outcome_json_schema(outcome: OutcomeSpec) -> dict[str, Any]:
    sub_labels = [s for label in outcome.labels for s in label.sub_labels]
    sub_labels = list(dict.fromkeys(sub_labels)) + [NO_SUB_LABEL]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(OUTCOME_KEYS),
        "properties": {
            "outcome": {"enum": [label.key for label in outcome.labels]},
            "sub_label": {"enum": sub_labels},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "language": {"type": "string"},
            "fields": outcome.fields_schema,
            "summary": {"type": "string", "maxLength": outcome.summary_max_chars},
            "next_action": {"enum": list(outcome.next_actions)},
        },
    }


# Keywords the model's structured output refuses: Sarvam answers a schema with uniqueItems with an
# error (HTTP 500 wrapping a 400, checked 18 December 2026). They stay in the schema the answer is
# validated against; the analyser removes repeats itself (tidy_fields) before validating.
MODEL_UNSUPPORTED_KEYWORDS = frozenset({"uniqueItems"})


def model_json_schema(outcome: OutcomeSpec) -> dict[str, Any]:
    """The outcome schema as sent to the model: outcome_json_schema without the keywords its
    structured output refuses."""
    return _without(outcome_json_schema(outcome), MODEL_UNSUPPORTED_KEYWORDS)


def _without(schema: Any, keywords: frozenset[str]) -> Any:
    if isinstance(schema, dict):
        return {k: _without(v, keywords) for k, v in schema.items() if k not in keywords}
    if isinstance(schema, list):
        return [_without(v, keywords) for v in schema]
    return schema


def blank_fields(outcome: OutcomeSpec) -> dict[str, Any]:
    """Details that say nothing: null, an empty list or false, wherever the schema allows it.

    A field with no such value is left out, so validation asks the reviewer for it.
    """
    blanks: dict[str, Any] = {}
    for name, schema in outcome.fields_schema.get("properties", {}).items():
        types = schema.get("type")
        types = types if isinstance(types, list) else [types]
        if "null" in types:
            blanks[name] = None
        elif "array" in types:
            blanks[name] = []
        elif "boolean" in types:
            blanks[name] = False
    return blanks


def validate_outcome(payload: Any, outcome: OutcomeSpec) -> list[str]:
    """Return every problem with an analyser result; an empty list means it is valid."""
    validator = Draft202012Validator(outcome_json_schema(outcome))
    errors = [
        f"{'/'.join(str(p) for p in error.absolute_path) or '(root)'}: {error.message}"
        for error in sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path))
    ]
    if errors:
        return errors
    label = outcome.label(payload["outcome"])
    assert label is not None  # the enum above guarantees it
    sub_label = payload["sub_label"]
    if label.sub_labels and sub_label not in label.sub_labels:
        errors.append(f"sub_label: {label.key!r} needs one of {list(label.sub_labels)}")
    if not label.sub_labels and sub_label != NO_SUB_LABEL:
        errors.append(f"sub_label: {label.key!r} takes no sub-label; use {NO_SUB_LABEL!r}")
    return errors
