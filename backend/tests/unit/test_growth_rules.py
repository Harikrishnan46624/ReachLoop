"""The rules behind growth and savings, without a database: lead scores, objection categories,
voicemail detection, A/B assignment and comparison, retry bands, and the new dial blocks."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import timedelta

import pytest

from reachloop.channels.sarvam_voice import number_not_in_service
from reachloop.domain.calls.machine import machine_answered
from reachloop.domain.calls.transcript import Speaker, ToolCall, Turn
from reachloop.domain.campaigns.spec import CampaignSpec, Experiment, ToolName, Variant
from reachloop.domain.compliance.eligibility import Block, callback_blocks, evaluate_dial
from reachloop.domain.compliance.windows import best_next_band, next_band_start
from reachloop.domain.experiments import MIN_REACHED, compare, variant_for
from reachloop.domain.insights import categorise, clean_competitor
from reachloop.domain.leads import LeadSignals, score_lead
from tests.factories import admissions_spec, dial_facts, ist

NOW = ist(2026, 12, 8, 11, 0)


# --- Lead scores ------------------------------------------------------------------------------


def test_a_hot_lead_with_a_booked_visit_is_hot_and_says_why():
    score = score_lead(
        LeadSignals(
            label="lead",
            sub_label="hot",
            visit_status="booked",
            visit_upcoming=True,
            enquiry_at=NOW - timedelta(days=2),
        ),
        NOW,
    )
    assert (score.score, score.tier) == (70, "hot")
    assert score.reasons[0] == {"points": 35, "reason": "Hot lead on the last call"}


def test_scores_follow_what_happened_after_the_call():
    base = LeadSignals(label="lead", sub_label="warm", enquiry_at=NOW - timedelta(days=30))
    assert score_lead(base, NOW).tier == "cold"  # 10 + 20
    attended = score_lead(LeadSignals(**{**base.__dict__, "visit_status": "attended"}), NOW)
    missed = score_lead(LeadSignals(**{**base.__dict__, "visit_status": "no_show"}), NOW)
    assert attended.score == 55 and missed.score == 20
    paid = score_lead(LeadSignals(**{**base.__dict__, "admission_stage": "fee_paid"}), NOW)
    assert paid.tier == "hot"
    assert score_lead(LeadSignals(admission_stage="joined"), NOW).score == 100
    assert score_lead(LeadSignals(admission_stage="lost", sub_label="hot"), NOW).score == 0
    assert score_lead(LeadSignals(sub_label="hot", opted_out=True), NOW).score == 0


def test_not_interested_caps_the_score_whatever_else_happened():
    score = score_lead(
        LeadSignals(label="not_interested", visit_status="attended", whatsapp_replies_14d=5), NOW
    )
    assert score.score == 15 and score.tier == "cold"
    assert {"points": 0, "reason": "Not interested on the last call"} in score.reasons


def test_old_enquiries_lose_points_and_replies_are_capped():
    old = score_lead(LeadSignals(enquiry_at=NOW - timedelta(days=90), whatsapp_replies_14d=9), NOW)
    assert old.score == 10 - 10 + 15


# --- Reasons ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("objection", "category"),
    [
        ("Fees are too high for us", "fees"),
        ("Already took admission in another school", "chose_other_institution"),
        ("The campus is too far, no bus to our area", "distance"),
        ("Coffee is not served", "other"),  # "fee" must start a word to count
        ("", None),
        (None, None),
    ],
)
def test_objections_are_sorted_into_categories(objection, category):
    assert categorise(objection) == category


def test_competitor_names_are_cleaned():
    assert clean_competitor("  st. mary's   school ") == "St. Mary's School"
    assert clean_competitor("none") is None and clean_competitor("") is None


# --- Voicemail ------------------------------------------------------------------------------


def _caller(text: str) -> Turn:
    return Turn(speaker=Speaker.CALLER, text=text)


def test_a_voicemail_greeting_is_a_machine():
    turns = [_caller("The number you have dialled is currently switched off. Please try after some time.")]
    assert machine_answered(turns, [])
    end = ToolCall(name=ToolName.END_CALL, arguments={"reason": "voicemail"}, ok=True)
    assert machine_answered([], [end])


def test_a_person_who_booked_or_talked_is_not_a_machine():
    turns = [_caller("Please leave a message, I mean, yes I can come on Saturday")]
    booked = ToolCall(name=ToolName.BOOK_VISIT, arguments={}, ok=True)
    assert not machine_answered(turns, [booked])
    talkative = [_caller("leave a message " + "word " * 70)]
    assert not machine_answered(talkative, [])
    assert not machine_answered([_caller("Hello? Who is this?")], [])


@pytest.mark.parametrize(
    ("status", "reason", "dead"),
    [
        ("failed", "SIP 404: number not found", True),
        ("failed", "The number does not exist", True),
        ("failed", "busy", False),
        ("completed", "number not found", False),
        ("failed", None, False),
    ],
)
def test_dead_numbers_are_told_from_other_failures(status, reason, dead):
    assert number_not_in_service(status, reason) is dead


# --- A/B tests ------------------------------------------------------------------------------


def _experiment(weights=(50, 50)) -> Experiment:
    return Experiment(
        name="Opening line",
        variants=tuple(
            Variant(key=key, label=key.upper(), weight=w, script_note=f"Variant {key}")
            for key, w in zip(("a", "b", "c"), weights, strict=False)
        ),
    )


def test_each_contact_keeps_one_variant_and_weights_are_respected():
    experiment = _experiment((80, 20))
    campaign = uuid.uuid4()
    contact = uuid.uuid4()
    assert {variant_for(experiment, campaign, contact) for _ in range(5)} == {
        variant_for(experiment, campaign, contact)
    }
    spread = Counter(variant_for(experiment, campaign, uuid.uuid4()) for _ in range(4000))
    assert 0.75 < spread["a"] / 4000 < 0.85


def test_a_winner_is_called_only_with_enough_data_and_a_real_gap():
    assert compare({"a": (6, 10), "b": (2, 10)}).enough_data is False
    small = compare({"a": (6, 10), "b": (2, 10)})
    assert small.leader == "a" and not small.significant
    close = compare({"a": (31, 100), "b": (29, 100)})
    assert close.enough_data and not close.significant
    clear = compare({"a": (40, 100), "b": (15, 100)})
    assert clear.leader == "a" and clear.significant and clear.p_value < 0.05
    assert compare({"a": (3, MIN_REACHED)}).leader is None


def test_a_variant_changes_only_what_it_names():
    spec = admissions_spec()
    language = next(iter(spec.disclosure.opening))
    opening = spec.disclosure.opening[language].replace("Hello", "Namaste", 1)
    with_test = spec.model_copy(
        update={
            "experiment": Experiment(
                name="Greeting",
                variants=(
                    Variant(key="plain", label="As approved"),
                    Variant(
                        key="namaste",
                        label="Namaste",
                        opening={language: opening},
                        script_note="Mention the early-bird scholarship.",
                    ),
                ),
            )
        }
    )
    checked = CampaignSpec.model_validate(with_test.model_dump(mode="json"))
    assert checked.for_variant("plain") == checked.for_variant(None)
    changed = checked.for_variant("namaste")
    assert changed.disclosure.opening[language] == opening
    assert "early-bird scholarship" in changed.model_dump_json()


# --- Retry bands and dial blocks ------------------------------------------------------------


def test_with_no_history_the_retry_goes_to_the_next_band():
    calling = admissions_spec().calling
    after = ist(2026, 12, 8, 11, 30)
    assert best_next_band(after, calling, exclude=["morning"]) == next_band_start(
        after, calling, exclude=["morning"]
    )


def test_the_retry_prefers_the_band_people_pick_up_in():
    calling = admissions_spec().calling
    after = ist(2026, 12, 8, 11, 30)
    rates = {"morning": 0.2, "afternoon": 0.3, "evening": 0.6}
    assert best_next_band(after, calling, exclude=["morning"], answer_rates=rates) == ist(2026, 12, 8, 16, 0)
    # A band this person answered in before wins over the workspace's rates.
    assert best_next_band(
        after, calling, exclude=["morning"], answer_rates=rates, answered_bands={"afternoon"}
    ) == ist(2026, 12, 8, 13, 0)


def test_a_contact_called_by_another_campaign_waits_out_the_gap():
    facts = dial_facts(called_elsewhere_at=NOW - timedelta(hours=3))
    assert Block.CALLED_ELSEWHERE_RECENTLY in evaluate_dial(facts, NOW).blocks
    later = dial_facts(called_elsewhere_at=NOW - timedelta(hours=30))
    assert Block.CALLED_ELSEWHERE_RECENTLY not in evaluate_dial(later, NOW).blocks
    asked = dial_facts(called_elsewhere_at=NOW - timedelta(hours=3), is_requested_callback=True)
    assert Block.CALLED_ELSEWHERE_RECENTLY not in evaluate_dial(asked, NOW).blocks


def test_a_number_that_never_answers_stops_being_dialled_unless_they_ask():
    facts = dial_facts(unanswered_streak=6)
    decision = evaluate_dial(facts, NOW)
    assert Block.NEVER_ANSWERS in decision.blocks and decision.permanently_blocked
    assert Block.NEVER_ANSWERS not in evaluate_dial(dial_facts(unanswered_streak=5), NOW).blocks
    assert Block.NEVER_ANSWERS not in callback_blocks(facts, NOW + timedelta(hours=2), NOW)
