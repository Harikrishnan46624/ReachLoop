from datetime import time, timedelta

import pytest
from pydantic import ValidationError

from reachloop.domain.compliance.calling_rules import CallingRules, TimeBand
from reachloop.domain.compliance.eligibility import Block, callback_blocks, evaluate_dial
from reachloop.domain.compliance.rules import CampaignType, ConsentBasis
from reachloop.domain.compliance.windows import band_at, legal_window_allows, next_band_start
from tests.factories import NOW, dial_facts, ist

RULES = CallingRules()
EIGHT_MIN = timedelta(minutes=8)


# --- Calling rules ---------------------------------------------------------------------------


def test_default_rules_match_the_design():
    assert (RULES.window_start, RULES.window_end) == (time(10), time(19))
    assert [b.key for b in RULES.bands] == ["morning", "afternoon", "evening"]
    assert RULES.max_attempts == 3 and RULES.max_concurrent_calls == 30


@pytest.mark.parametrize(
    "changes",
    [
        {"window_start": time(8), "bands": [TimeBand(key="a", start=time(8), end=time(19))]},
        {"window_end": time(21, 30), "bands": [TimeBand(key="a", start=time(10), end=time(21, 30))]},
        {
            "bands": [
                TimeBand(key="a", start=time(10), end=time(12)),
                TimeBand(key="b", start=time(13), end=time(19)),
            ]
        },
        {"bands": [TimeBand(key="a", start=time(10), end=time(18))]},
        {"days": []},
        {"soft_wrap_seconds": 480, "hard_stop_seconds": 480},
        {"max_attempts": 9},
    ],
)
def test_campaign_rules_can_only_narrow_the_legal_limits(changes):
    with pytest.raises(ValidationError):
        CallingRules(**changes)


# --- Windows ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moment", "allowed"),
    [
        (ist(2026, 12, 8, 8, 59), False),
        (ist(2026, 12, 8, 9, 0), True),
        (ist(2026, 12, 8, 20, 52), True),  # an 8-minute call ends exactly at 21:00
        (ist(2026, 12, 8, 20, 53), False),
        (ist(2026, 12, 8, 23, 0), False),
    ],
)
def test_legal_window_needs_room_for_the_whole_call(moment, allowed):
    assert legal_window_allows(moment, EIGHT_MIN) is allowed


def test_legal_window_is_judged_in_ist_whatever_the_input_zone():
    from datetime import UTC, datetime

    # 03:30 UTC is 09:00 IST.
    assert legal_window_allows(datetime(2026, 12, 8, 3, 30, tzinfo=UTC), EIGHT_MIN)
    with pytest.raises(ValueError):
        legal_window_allows(datetime(2026, 12, 8, 11, 0), EIGHT_MIN)  # naive


def test_bands_and_next_band_start():
    assert band_at(ist(2026, 12, 8, 13, 0), RULES).key == "afternoon"
    assert band_at(ist(2026, 12, 13, 11, 0), RULES) is None  # Sunday
    # Inside an untried band: now.
    assert next_band_start(NOW, RULES) == NOW
    # Morning tried: the afternoon band today.
    assert next_band_start(NOW, RULES, exclude={"morning"}) == ist(2026, 12, 8, 13, 0)
    # Saturday evening with evening tried: skip Sunday, Monday morning.
    assert next_band_start(ist(2026, 12, 12, 17, 0), RULES, exclude={"evening"}) == ist(2026, 12, 14, 10, 0)
    assert next_band_start(NOW, RULES, exclude={"morning", "afternoon", "evening"}) is None


# --- Dial eligibility ------------------------------------------------------------------------


def test_fresh_enquiry_in_the_morning_band_can_be_called():
    decision = evaluate_dial(dial_facts(), NOW)
    assert decision.allowed and decision.blocks == () and decision.band == "morning"


def test_a_number_allowed_any_series_is_not_blocked_on_series():
    assert evaluate_dial(dial_facts(caller_id_series=None, caller_id_any_series=True), NOW).allowed
    undeclared = dial_facts(caller_id_series=None, caller_id_any_series=True, caller_id_declared=False)
    assert evaluate_dial(undeclared, NOW).blocks == (Block.CALLER_ID_NOT_DECLARED,)


@pytest.mark.parametrize(
    ("changes", "block"),
    [
        ({"opted_out": True}, Block.OPTED_OUT),
        ({"contact_invalid": True}, Block.CONTACT_INVALID),
        ({"caller_id_series": "1600"}, Block.CALLER_ID_SERIES_MISMATCH),
        ({"caller_id_series": None}, Block.CALLER_ID_SERIES_MISMATCH),
        ({"caller_id_declared": False}, Block.CALLER_ID_NOT_DECLARED),
        ({"dnd_categories": None}, Block.DND_NOT_CHECKED),
        ({"dnd_checked_at": ist(2026, 12, 7, 10, 0)}, Block.DND_NOT_CHECKED),
        ({"dnd_categories": frozenset({"all"})}, Block.DND_REGISTERED),
        ({"dnd_categories": frozenset({"education"})}, Block.DND_REGISTERED),
        ({"consent_bases": frozenset()}, Block.NO_CONSENT),
        ({"enquiry_at": None}, Block.NO_CONSENT),
        ({"enquiry_at": ist(2026, 12, 1, 11, 5)}, Block.ENQUIRY_PERIOD_EXPIRED),
        ({"attempts_made": 3}, Block.NO_ATTEMPTS_LEFT),
        ({"tried_bands": frozenset({"morning"})}, Block.BAND_ALREADY_TRIED),
    ],
)
def test_each_rule_blocks_the_dial(changes, block):
    decision = evaluate_dial(dial_facts(**changes), NOW)
    assert not decision.allowed
    assert block in decision.blocks


def test_dnd_for_another_sector_does_not_block_education():
    assert evaluate_dial(dial_facts(dnd_categories=frozenset({"real_estate"})), NOW).allowed


def test_enquiry_period_counts_to_the_end_of_the_call():
    # Enquiry at 11:05 on 1 Dec: at 11:00 on 8 Dec the call would run past the 7-day mark.
    blocked = evaluate_dial(dial_facts(enquiry_at=ist(2026, 12, 1, 11, 5)), NOW)
    assert blocked.blocks == (Block.ENQUIRY_PERIOD_EXPIRED,)
    assert blocked.permanently_blocked
    assert evaluate_dial(dial_facts(enquiry_at=ist(2026, 12, 1, 11, 9)), NOW).allowed


def test_explicit_consent_replaces_the_enquiry_clock():
    facts = dial_facts(enquiry_at=ist(2026, 11, 1), consent_bases=frozenset({ConsentBasis.EXPLICIT}))
    assert evaluate_dial(facts, NOW).allowed


def test_time_of_day_blocks_are_not_permanent():
    evening = evaluate_dial(dial_facts(), ist(2026, 12, 8, 20, 0))
    assert evening.blocks == (Block.OUTSIDE_CAMPAIGN_WINDOW,)
    assert not evening.permanently_blocked
    night = evaluate_dial(dial_facts(), ist(2026, 12, 8, 22, 0))
    assert set(night.blocks) == {Block.OUTSIDE_LEGAL_WINDOW, Block.OUTSIDE_CAMPAIGN_WINDOW}
    sunday_facts = dial_facts(enquiry_at=ist(2026, 12, 12, 9, 0), dnd_checked_at=ist(2026, 12, 13, 9, 0))
    assert evaluate_dial(sunday_facts, ist(2026, 12, 13, 11, 0)).blocks == (Block.OUTSIDE_CAMPAIGN_WINDOW,)


def test_band_rotation_and_requested_callbacks():
    tried = frozenset({"morning"})
    assert evaluate_dial(dial_facts(tried_bands=tried), ist(2026, 12, 8, 14, 0)).allowed
    assert evaluate_dial(dial_facts(tried_bands=tried, is_requested_callback=True), NOW).allowed


def test_a_retry_the_team_asked_for_passes_the_attempt_limit_but_no_legal_check():
    spent = dict(attempts_made=3, unanswered_streak=10, tried_bands=frozenset({"morning"}))
    assert set(evaluate_dial(dial_facts(**spent), NOW).blocks) == {
        Block.NO_ATTEMPTS_LEFT,
        Block.NEVER_ANSWERS,
        Block.BAND_ALREADY_TRIED,
    }
    assert evaluate_dial(dial_facts(**spent, is_manual_retry=True), NOW).allowed
    # Opt-outs, DND, consent and calling hours still stop it.
    for changes in (
        {"opted_out": True},
        {"dnd_categories": frozenset({"all"})},
        {"consent_bases": frozenset()},
    ):
        assert not evaluate_dial(dial_facts(**spent, **changes, is_manual_retry=True), NOW).allowed
    evening = evaluate_dial(dial_facts(**spent, is_manual_retry=True), ist(2026, 12, 8, 20, 0))
    assert evening.blocks == (Block.OUTSIDE_CAMPAIGN_WINDOW,)


def test_every_block_is_reported_at_once():
    facts = dial_facts(opted_out=True, caller_id_declared=False, attempts_made=3)
    blocks = set(evaluate_dial(facts, ist(2026, 12, 8, 22, 0)).blocks)
    assert {
        Block.OPTED_OUT,
        Block.CALLER_ID_NOT_DECLARED,
        Block.NO_ATTEMPTS_LEFT,
        Block.OUTSIDE_LEGAL_WINDOW,
    } <= blocks


def test_service_campaigns_need_an_existing_customer_not_an_enquiry():
    service = dict(campaign_type=CampaignType.SERVICE, caller_id_series="1600", dnd_categories=None)
    assert evaluate_dial(dial_facts(**service), NOW).blocks == (Block.NO_CONSENT,)
    customer = dial_facts(
        **service, consent_bases=frozenset({ConsentBasis.EXISTING_CUSTOMER}), enquiry_at=None
    )
    assert evaluate_dial(customer, NOW).allowed


def test_callback_slots_must_fit_the_windows_and_the_enquiry_period():
    facts = dial_facts()
    assert callback_blocks(facts, ist(2026, 12, 9, 17, 30), NOW) == []
    assert Block.OUTSIDE_CAMPAIGN_WINDOW in callback_blocks(facts, ist(2026, 12, 9, 20, 0), NOW)
    assert Block.OUTSIDE_LEGAL_WINDOW in callback_blocks(facts, ist(2026, 12, 9, 22, 0), NOW)
    assert Block.ENQUIRY_PERIOD_EXPIRED in callback_blocks(facts, ist(2026, 12, 14, 11, 0), NOW)
    assert Block.OUTSIDE_CAMPAIGN_WINDOW in callback_blocks(
        facts, ist(2026, 12, 8, 10, 0), NOW
    )  # in the past
    # A callback is still allowed after the last regular attempt.
    assert callback_blocks(dial_facts(attempts_made=3), ist(2026, 12, 9, 17, 30), NOW) == []
