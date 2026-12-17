"""Playbook planning, send checks, message hours and system outcomes."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from reachloop.domain.calls.results import USES_ATTEMPT, SystemOutcome, system_outcome_for_sip
from reachloop.domain.campaigns.spec import CampaignSpec, FieldCondition, PlaybookAction
from reachloop.domain.followups import (
    SendBlock,
    SendFacts,
    condition_holds,
    find_rule,
    next_send_time,
    plan_steps,
    send_blocks,
)
from tests.factories import NOW, VISIT, admissions_spec, ist

SPEC = admissions_spec()


def test_a_hot_lead_with_a_visit_gets_a_confirmation_after_the_call_a_task_and_a_reminder():
    steps = plan_steps(SPEC, "lead", "hot", {"visit_slot": VISIT, "application_requested": False}, NOW)
    assert [(s.action, s.template, s.skip_reason) for s in steps] == [
        (PlaybookAction.SEND_WHATSAPP, "visit_confirmation", None),
        (PlaybookAction.SEND_WHATSAPP, "brochure_and_fees", "condition_not_met"),
        (PlaybookAction.CREATE_TASK, None, None),
        (PlaybookAction.SEND_WHATSAPP, "visit_reminder", None),
        (PlaybookAction.SEND_WHATSAPP, "visit_today", None),
    ]
    assert steps[0].run_at == NOW + timedelta(minutes=10)
    assert steps[2].task_due_at == NOW + timedelta(minutes=15)
    assert steps[3].run_at == datetime.fromisoformat(VISIT) - timedelta(days=1)
    # On the morning of the visit, a check that they are still coming, with a button to move it.
    assert steps[4].run_at == datetime.fromisoformat(VISIT) - timedelta(hours=3)


@pytest.mark.parametrize("asked", [True, False])
def test_a_hot_lead_without_a_visit_gets_the_brochure(asked):
    steps = plan_steps(SPEC, "lead", "hot", {"visit_slot": None, "application_requested": asked}, NOW)
    assert [(s.template, s.skip_reason) for s in steps] == [
        ("visit_confirmation", "condition_not_met"),
        ("brochure_and_fees", None),
        (None, None),
        ("visit_reminder", "no_visit_slot"),
        ("visit_today", "no_visit_slot"),
    ]
    assert steps[1].run_at == NOW + timedelta(minutes=10)


def test_a_missed_visit_gets_a_new_time_offered_then_a_call_unless_the_family_answers():
    steps = plan_steps(SPEC, "visit_no_show", None, {}, NOW)
    assert [(s.action, s.template) for s in steps] == [
        (PlaybookAction.SEND_WHATSAPP, "visit_missed"),
        (PlaybookAction.RECALL, None),
    ]
    assert steps[0].run_at == NOW + timedelta(hours=1)
    assert steps[1].run_at == NOW + timedelta(days=1)
    rule = find_rule(SPEC, "visit_no_show", None)
    assert rule is not None and rule.steps[1].skip_if_engaged


def test_a_reminder_without_a_future_visit_is_skipped():
    tomorrow_morning = ist(2026, 12, 9, 10, 0).isoformat()
    too_late = plan_steps(SPEC, "lead", "hot", {"visit_slot": tomorrow_morning}, NOW)
    assert too_late[3].skip_reason == "anchor_passed"


def test_messages_wait_after_the_call_and_a_warm_lead_is_recalled_in_three_days():
    warm = plan_steps(SPEC, "lead", "warm", {}, NOW)
    assert warm[0].template == "brochure_and_fees" and warm[0].run_at == NOW + timedelta(minutes=10)
    assert warm[1].action is PlaybookAction.RECALL and warm[1].run_at == NOW + timedelta(days=3)
    declined = plan_steps(SPEC, "not_interested", "none", {}, NOW)
    assert declined[0].template == "thank_you" and declined[0].run_at == NOW + timedelta(minutes=10)
    unreached = plan_steps(SPEC, "unreached", None, {}, NOW)
    assert unreached[0].template == "call_me_back" and unreached[0].run_at == NOW + timedelta(minutes=10)


@pytest.mark.parametrize(
    ("condition", "fields", "holds"),
    [
        ({"field": "visit_slot", "is_set": True}, {"visit_slot": VISIT}, True),
        ({"field": "visit_slot", "is_set": True}, {"visit_slot": None}, False),
        ({"field": "visit_slot", "is_set": False}, {}, True),
        ({"field": "questions", "is_set": False}, {"questions": []}, True),
        ({"field": "visitors", "is_set": True}, {"visitors": 0}, True),
        ({"field": "application_requested", "equals": True}, {"application_requested": True}, True),
        ({"field": "application_requested", "equals": True}, {"application_requested": False}, False),
        ({"field": "visitors", "equals": 1}, {"visitors": True}, False),
        ({"field": "application_requested", "equals": True}, {"application_requested": 1}, False),
        ({"field": "questions", "includes": "fees"}, {"questions": ["transport", "fees"]}, True),
        ({"field": "questions", "includes": "fees"}, {"questions": ["transport"]}, False),
        ({"field": "questions", "includes": "fees"}, {"questions": None}, False),
    ],
)
def test_conditions_test_what_the_call_recorded(condition, fields, holds):
    assert condition_holds(FieldCondition.model_validate(condition), fields) is holds


def _with_playbook(playbook: list[dict]) -> dict:
    return {**SPEC.model_dump(mode="json"), "playbook": playbook}


def test_conditions_must_name_real_fields_and_values():
    def rule(condition: dict, outcome: str = "lead") -> list[dict]:
        step = {"action": "send_whatsapp", "template": "brochure_and_fees", "only_if": [condition]}
        return [{"when": {"outcome": outcome}, "steps": [step]}]

    CampaignSpec.model_validate(_with_playbook(rule({"field": "questions", "includes": "fees"})))
    for playbook, message in [
        (rule({"field": "shoe_size", "is_set": True}), "unknown field"),
        (rule({"field": "objection", "includes": "fees"}), "is not a list"),
        (rule({"field": "questions", "includes": "parking"}), "never holds"),
        (rule({"field": "visit_slot", "is_set": True}, outcome="unreached"), "no call fields"),
        (rule({"field": "visit_slot"}), "exactly one"),
        (rule({"field": "visit_slot", "is_set": True, "equals": "x"}), "exactly one"),
    ]:
        with pytest.raises(ValidationError, match=message):
            CampaignSpec.model_validate(_with_playbook(playbook))


def test_rules_match_exactly_then_by_outcome_and_system_triggers_have_rules():
    assert find_rule(SPEC, "unclear", "none").when.outcome == "unclear"
    assert find_rule(SPEC, "lead", "none") is None
    assert [s.template for s in plan_steps(SPEC, "unreached", None, {}, NOW)] == ["call_me_back"]
    assert [s.action for s in plan_steps(SPEC, "do_not_call", None, {}, NOW)] == [
        PlaybookAction.BLOCK_CONTACT
    ]
    assert plan_steps(SPEC, "unanalysed", "none", {}, NOW) == []


def test_every_send_check_is_reported():
    clear = SendFacts(False, False, True, True, 0)
    assert send_blocks(clear) == []
    blocked = SendFacts(True, True, False, False, 3)
    assert send_blocks(blocked) == list(SendBlock)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (ist(2026, 12, 8, 11, 0), ist(2026, 12, 8, 11, 0)),
        (ist(2026, 12, 8, 7, 30), ist(2026, 12, 8, 9, 0)),
        (ist(2026, 12, 8, 21, 0), ist(2026, 12, 9, 9, 0)),
        (ist(2026, 12, 8, 23, 59), ist(2026, 12, 9, 9, 0)),
    ],
)
def test_messages_wait_for_daytime(now, expected):
    assert next_send_time(now) == expected


def test_sip_codes_map_to_system_outcomes():
    assert system_outcome_for_sip(480) is SystemOutcome.NO_ANSWER
    assert system_outcome_for_sip(404) is SystemOutcome.NO_ANSWER
    assert system_outcome_for_sip(486) is SystemOutcome.BUSY
    assert system_outcome_for_sip(503) is SystemOutcome.TRUNK_FAILURE
    assert SystemOutcome.TRUNK_FAILURE not in USES_ATTEMPT and SystemOutcome.VOICEMAIL in USES_ATTEMPT


# --- Outcome evidence rules in the spec ------------------------------------------------------


def _with_rules(rules: list[dict]) -> dict:
    data = SPEC.model_dump(mode="json")
    data["outcome"] = {**data["outcome"], "rules": rules}
    return data


def test_outcome_rules_must_name_real_labels_fields_and_offered_tools():
    good = {
        "when": {"outcome": "lead", "sub_label": "hot"},
        "require_any": ["tool:book_visit"],
        "description": "d",
    }
    CampaignSpec.model_validate(_with_rules([good]))
    for bad, message in [
        ({**good, "when": {"outcome": "ghost"}}, "unknown outcome"),
        ({**good, "when": {"outcome": "lead", "sub_label": "cold"}}, "no sub-label"),
        ({**good, "require_any": ["field:shoe_size"]}, "unknown field"),
        ({**good, "require_any": ["tool:send_fax"]}, "does not offer"),
    ]:
        with pytest.raises(ValidationError, match=message):
            CampaignSpec.model_validate(_with_rules([bad]))
    with pytest.raises(ValidationError, match="two outcome rules"):
        CampaignSpec.model_validate(_with_rules([good, good]))
