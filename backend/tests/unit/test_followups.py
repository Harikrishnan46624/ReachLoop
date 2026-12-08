"""Playbook planning, send checks, message hours and system outcomes."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from reachloop.domain.calls.results import USES_ATTEMPT, SystemOutcome, system_outcome_for_sip
from reachloop.domain.campaigns.spec import CampaignSpec, PlaybookAction
from reachloop.domain.followups import (
    SendBlock,
    SendFacts,
    find_rule,
    next_send_time,
    plan_steps,
    send_blocks,
)
from tests.factories import NOW, VISIT, admissions_spec, ist

SPEC = admissions_spec()


def test_a_hot_lead_gets_a_confirmation_a_task_and_a_reminder():
    steps = plan_steps(SPEC, "lead", "hot", {"visit_slot": VISIT}, NOW)
    assert [(s.action, s.template) for s in steps] == [
        (PlaybookAction.SEND_WHATSAPP, "visit_confirmation"),
        (PlaybookAction.CREATE_TASK, None),
        (PlaybookAction.SEND_WHATSAPP, "visit_reminder"),
    ]
    assert steps[0].run_at == NOW and steps[0].skip_reason is None
    assert steps[1].task_due_at == NOW + timedelta(minutes=15)
    assert steps[2].run_at == datetime.fromisoformat(VISIT) - timedelta(days=1)


def test_a_reminder_without_a_future_visit_is_skipped():
    no_slot = plan_steps(SPEC, "lead", "hot", {"visit_slot": None}, NOW)
    assert no_slot[2].skip_reason == "no_visit_slot"
    tomorrow_morning = ist(2026, 12, 9, 10, 0).isoformat()
    too_late = plan_steps(SPEC, "lead", "hot", {"visit_slot": tomorrow_morning}, NOW)
    assert too_late[2].skip_reason == "anchor_passed"


def test_a_warm_lead_is_recalled_in_three_days():
    steps = plan_steps(SPEC, "lead", "warm", {}, NOW)
    assert steps[1].action is PlaybookAction.RECALL and steps[1].run_at == NOW + timedelta(days=3)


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
