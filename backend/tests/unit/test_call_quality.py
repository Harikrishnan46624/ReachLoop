"""Checks on a finished call that do not trust the language model: silent pickups, promises the
agent made that no tool recorded, and the analyser's field guide and list clean-up.

The cases come from the first live calls (16-18 December 2026), reworded and anonymised.
"""

from __future__ import annotations

import pytest

from reachloop.analysis.call_analyser import field_guide, tidy_fields
from reachloop.domain.calls.machine import nobody_spoke
from reachloop.domain.calls.promises import Promise, promises_made, unbacked_promises
from reachloop.domain.calls.transcript import Speaker, ToolCall, Turn
from reachloop.domain.campaigns.spec import ToolName
from tests.factories import admissions_spec, make_transcript, turn


def _agent(text: str) -> Turn:
    return Turn(speaker=Speaker.AGENT, text=text)


def _caller(text: str) -> Turn:
    return Turn(speaker=Speaker.CALLER, text=text)


def _ok(tool: ToolName) -> ToolCall:
    return ToolCall(name=tool, arguments={}, ok=True)


# --- Silent pickups ---------------------------------------------------------------------------


def test_a_pickup_with_only_the_agent_talking_is_nobody():
    opening = [_agent("Hello, I'm Asha from Greenfield Academy. Is now a good time?"), _agent("Hello?")]
    assert nobody_spoke(opening, [])
    # The agent ending the call or looking something up on its own is still nobody.
    assert nobody_spoke(opening, [_ok(ToolName.END_CALL), _ok(ToolName.LOOKUP_KNOWLEDGE)])
    assert nobody_spoke([_caller("   ")], [])


def test_a_word_from_the_caller_or_a_tool_they_caused_is_somebody():
    assert not nobody_spoke([_caller("Hello?")], [])
    assert not nobody_spoke([], [_ok(ToolName.BOOK_VISIT)])
    assert not nobody_spoke([], [_ok(ToolName.MARK_DO_NOT_CALL)])
    # A failed tool call proves nothing.
    failed = ToolCall(name=ToolName.BOOK_VISIT, arguments={}, ok=False)
    assert nobody_spoke([], [failed])


# --- Promises ---------------------------------------------------------------------------------


def _said(*lines: str, tools: list[dict] | None = None):
    turns = [turn("agent", line) if i % 2 == 0 else turn("caller", line) for i, line in enumerate(lines)]
    return make_transcript(turns=turns, tool_calls=tools or [])


@pytest.mark.parametrize(
    ("agent_line", "expected"),
    [
        ("Your visit has been booked for Monday at 10 AM.", [Promise.VISIT]),
        ("Great, I've booked it for Saturday.", [Promise.VISIT]),
        ("See you at the campus on Saturday.", [Promise.VISIT]),
        ("I will call you back tomorrow at 5 PM.", [Promise.CALLBACK]),
        ("A counsellor will call you in 10 minutes.", [Promise.COUNSELLOR]),
        ("I'll inform our counsellor right away.", [Promise.COUNSELLOR]),
        (
            "Our counsellor will contact you shortly. Your visit is confirmed.",
            [Promise.VISIT, Promise.COUNSELLOR],
        ),
        # Offers and questions promise nothing.
        ("Should I have a counsellor call you?", []),
        ("Would you like me to book a visit for Saturday?", []),
        ("Thank you for your time. Have a good day.", []),
    ],
)
def test_promises_are_read_from_what_the_agent_stated(agent_line, expected):
    assert promises_made(_said(agent_line)) == expected


def test_a_caller_saying_it_is_not_a_promise():
    transcript = make_transcript(
        turns=[
            turn("agent", "Hello."),
            turn("caller", "I will call you back tomorrow, the visit is booked."),
        ],
        tool_calls=[],
    )
    assert promises_made(transcript) == []


def test_a_promise_a_tool_made_true_is_backed_and_a_counsellor_never_is():
    booked = [{"name": "book_visit", "arguments": {}, "ok": True, "result": {}}]
    transcript = _said("Your visit has been booked. A counsellor will call you today.", tools=booked)
    assert promises_made(transcript) == [Promise.VISIT, Promise.COUNSELLOR]
    assert unbacked_promises(transcript) == [Promise.COUNSELLOR]

    failed = [{"name": "book_visit", "arguments": {}, "ok": False, "error": "slot_taken"}]
    assert unbacked_promises(_said("Your visit has been booked.", tools=failed)) == [Promise.VISIT]


# --- The analyser's field guide and list clean-up ------------------------------------------------


def test_the_field_guide_lists_each_field_with_its_options_and_description():
    guide = field_guide(admissions_spec()).splitlines()
    by_name = {line.split(" ", 2)[1]: line for line in guide}
    assert by_name["questions"].startswith("- questions (array): one of fees, transport,")
    assert "each once" in by_name["questions"]
    assert by_name["objection_category"].endswith("marks, age or eligibility.")
    assert ", null." in by_name["objection_category"]
    assert by_name["counsellor_requested"].startswith("- counsellor_requested (boolean). True when")
    # A field with no description or options is just its name and type.
    assert by_name["grade"] == "- grade (string or null)"


def test_list_fields_lose_repeats_and_stay_within_max_items():
    spec = admissions_spec()
    limit = spec.outcome.fields_schema["properties"]["questions"]["maxItems"]
    payload = {"outcome": "lead", "fields": {"questions": ["fees"] * 400 + ["hostel"], "visitors": 2}}
    tidied = tidy_fields(payload, spec)
    assert tidied["fields"]["questions"] == ["fees", "hostel"]
    assert tidied["fields"]["visitors"] == 2 and tidied["outcome"] == "lead"
    many = [f"q{i}" for i in range(limit + 3)]
    assert len(tidy_fields({"fields": {"questions": many}}, spec)["fields"]["questions"]) == limit
    # Not a dict of fields: left for the schema check to reject.
    assert tidy_fields({"fields": "none"}, spec) == {"fields": "none"}


def test_the_schema_sent_to_the_model_leaves_out_what_it_refuses():
    """Sarvam's structured output fails on uniqueItems; validation still enforces it."""
    import json

    from reachloop.domain.campaigns.outcome_schema import (
        model_json_schema,
        outcome_json_schema,
        validate_outcome,
    )

    outcome = admissions_spec().outcome
    assert '"uniqueItems"' in json.dumps(outcome_json_schema(outcome))
    sent = json.dumps(model_json_schema(outcome))
    assert '"uniqueItems"' not in sent and '"maxItems"' in sent
    problems = validate_outcome(
        {
            "outcome": "lead",
            "sub_label": "warm",
            "confidence": 0.9,
            "language": "en-IN",
            "fields": {**dict.fromkeys(outcome.fields_schema["required"]), "questions": ["fees", "fees"]},
            "summary": "x",
            "next_action": "send_brochure",
        },
        outcome,
    )
    assert any("non-unique" in p for p in problems)
