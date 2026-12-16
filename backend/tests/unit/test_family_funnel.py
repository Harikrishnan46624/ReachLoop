"""The family funnel: one count per family, nested steps, stuck groups, the biggest drop-off, what to
do next, and the return on spend."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import get_args

from reachloop.api.contact_routes import FunnelGroup
from reachloop.domain.funnel import (
    GROUPS,
    MIN_BASE_FOR_LEAK,
    STAGES,
    Family,
    build,
    furthest,
    group_of,
    in_group,
    returns,
    week_start,
)


def _steps(result: dict) -> dict[str, dict]:
    return {s["key"]: s for s in result["steps"]}


def _build(families, spend="0", attendance=True, admissions=True) -> dict:
    return build(families, spend=Decimal(spend), attendance_trusted=attendance, admissions_trusted=admissions)


def test_a_family_is_placed_at_its_furthest_step_even_when_signals_skip_ahead():
    assert STAGES[furthest(Family())] == "listed"
    assert STAGES[furthest(Family(worked=True))] == "worked"
    # Booked over WhatsApp without a call or a lead label: still past "talked" and "interested".
    assert STAGES[furthest(Family(visit_booked=True))] == "visit_booked"
    # An admission recorded with no visit marked still counts as having visited.
    assert STAGES[furthest(Family(admission_rank=0))] == "applied"
    assert STAGES[furthest(Family(worked=True, admission_rank=2))] == "joined"


def test_each_step_is_nested_in_the_one_before_and_counts_families_not_calls():
    families = [
        Family(),
        Family(worked=True),
        Family(worked=True, talked=True),
        Family(worked=True, talked=True, interested=True, hot=True),
        Family(visit_booked=True, visited=True),  # booked on WhatsApp, came
        Family(worked=True, talked=True, interested=True, visit_booked=True, visited=True, admission_rank=2),
    ]
    steps = _steps(_build(families, spend="600"))
    counts = [steps[k]["count"] for k in STAGES]
    assert counts == [6, 5, 4, 3, 2, 2, 1, 1, 1]
    assert counts == sorted(counts, reverse=True)
    assert [steps[k]["stuck"] for k in STAGES] == [1, 1, 1, 1, 0, 1, 0, 0, 1]
    assert steps["talked"]["base"] == 5 and steps["talked"]["rate"] == 0.8
    assert steps["listed"]["base"] is None and steps["listed"]["rate"] is None
    assert (steps["interested"]["hot"], steps["interested"]["hot_no_visit"]) == (1, 1)
    assert steps["interested"]["groups"] == [{"key": "interested_no_visit", "count": 1}]
    # Families who joined are not stuck, so the last step lists no group.
    assert steps["joined"]["groups"] == []
    assert steps["joined"]["cost_per_family_inr"] == "600.00"
    assert steps["listed"]["cost_per_family_inr"] == "100.00"


def test_show_up_rate_leaves_out_visits_still_to_come():
    families = [
        Family(visit_booked=True, visited=True),
        Family(visit_booked=True, no_show=True),
        Family(visit_booked=True, visit_upcoming=True),
        Family(visit_booked=True),  # past and never marked
    ]
    steps = _steps(_build(families))
    booked = steps["visit_booked"]
    assert booked["count"] == 4 and booked["stuck"] == 3
    assert booked["groups"] == [
        {"key": "visit_upcoming", "count": 1},
        {"key": "missed_visit", "count": 1},
        {"key": "visit_unmarked", "count": 1},
    ]
    assert steps["visited"]["base"] == 3 and steps["visited"]["rate"] == 0.333
    # A family that missed one visit but has another booked is waiting, not a no-show.
    rebooked = _steps(_build([Family(visit_booked=True, no_show=True, visit_upcoming=True)]))
    assert rebooked["visit_booked"]["groups"] == [{"key": "visit_upcoming", "count": 1}]
    assert rebooked["visited"]["base"] == 0 and rebooked["visited"]["rate"] is None


def test_the_biggest_drop_is_the_lowest_rate_on_enough_trusted_data():
    n = MIN_BASE_FOR_LEAK * 2
    # Everyone worked and talked; half interested; a quarter of those booked; all of those came.
    families = (
        [Family(worked=True, talked=True)] * (n // 2)
        + [Family(worked=True, talked=True, interested=True)] * (n // 2 - n // 8)
        + [Family(worked=True, talked=True, interested=True, visit_booked=True, visited=True)] * (n // 8)
    )
    result = _build(families)
    assert _steps(result)["visit_booked"]["rate"] == 0.25
    assert result["biggest_drop"] == "visit_booked"
    # Nobody applied, a rate of 0, but on 5 families: too few to call.
    assert _steps(result)["applied"]["rate"] == 0.0 and _steps(result)["applied"]["base"] < MIN_BASE_FOR_LEAK


def test_steps_resting_on_incomplete_records_are_not_flagged():
    n = MIN_BASE_FOR_LEAK
    families = [Family(worked=True, talked=True, interested=True, visit_booked=True)] * n + [
        Family(worked=True, talked=True, interested=True, visit_booked=True, visited=True)
    ] * n
    # Admission stages unknown: "nobody applied" is a gap in the records, not a loss.
    trusted = _build(families, admissions=False)
    assert _steps(trusted)["applied"]["rate"] == 0.0 and _steps(trusted)["applied"]["trusted"] is False
    assert trusted["biggest_drop"] == "visited"
    untrusted = _build(families, attendance=False, admissions=False)
    assert _steps(untrusted)["visited"]["trusted"] is False
    # Every other step kept everyone, so there is no drop to point at.
    assert untrusted["biggest_drop"] is None


def test_an_empty_campaign_has_no_rates_costs_or_drop():
    result = _build([], spend="0")
    assert all(s["count"] == 0 and s["cost_per_family_inr"] is None for s in result["steps"])
    assert result["biggest_drop"] is None


def test_every_family_sits_in_exactly_one_group_and_the_api_accepts_every_group():
    families = [
        Family(),
        Family(worked=True),
        Family(talked=True),
        Family(interested=True, hot=True),
        Family(visit_booked=True, visit_upcoming=True, visit_tomorrow_unconfirmed=True),
        Family(visit_booked=True, no_show=True),
        Family(visit_booked=True),
        Family(visited=True),
        Family(admission_rank=0),
        Family(admission_rank=1),
        Family(admission_rank=2),
    ]
    assert [group_of(f) for f in families] == [
        "not_tried",
        "not_reached",
        "no_interest",
        "interested_no_visit",
        "visit_upcoming",
        "missed_visit",
        "visit_unmarked",
        "came_no_application",
        "applied_no_fee",
        "paid_not_joined",
        "joined",
    ]
    # The cross-cutting groups.
    assert [in_group(f, "hot_no_visit") for f in families[2:5]] == [False, True, False]
    assert in_group(Family(interested=True, hot=True, visit_booked=True), "hot_no_visit") is False
    assert [f for f in families if in_group(f, "visit_tomorrow_unconfirmed")] == [families[4]]
    assert set(get_args(FunnelGroup)) == set(GROUPS)


def test_do_this_next_counts_the_groups_to_work_first_in_order():
    families = [
        Family(interested=True, hot=True),
        Family(interested=True),
        Family(visit_booked=True, no_show=True),
        Family(visit_booked=True, visit_upcoming=True, visit_tomorrow_unconfirmed=True),
        Family(visited=True),
        Family(visited=True),
    ]
    assert _build(families)["next_actions"] == [
        {"key": "hot_no_visit", "count": 1},
        {"key": "missed_visit", "count": 1},
        {"key": "visit_tomorrow_unconfirmed", "count": 1},
        {"key": "came_no_application", "count": 2},
    ]
    assert _build([Family(worked=True)])["next_actions"] == []


def test_return_on_spend_needs_a_fee_and_compares_with_the_old_cost_per_admission():
    r = returns(
        spend=Decimal("20000"),
        joined=4,
        average_fee=Decimal("85000"),
        baseline_cost_per_admission=Decimal("12000"),
    )
    assert r["fee_value_inr"] == "340000.00" and r["return_multiple"] == 17.0
    # Four admissions at the old ₹12,000 each would have cost ₹48,000; this campaign spent ₹20,000.
    assert r["saved_vs_baseline_inr"] == "28000.00"
    unset = returns(spend=Decimal("20000"), joined=4, average_fee=None, baseline_cost_per_admission=None)
    assert unset["fee_value_inr"] is None and unset["return_multiple"] is None
    assert unset["saved_vs_baseline_inr"] is None
    nobody = returns(
        spend=Decimal("0"), joined=0, average_fee=Decimal("85000"), baseline_cost_per_admission=None
    )
    assert nobody["fee_value_inr"] is None and nobody["return_multiple"] is None


def test_weeks_start_on_monday():
    assert week_start(date(2026, 12, 16)) == date(2026, 12, 14)  # a Wednesday
    assert week_start(date(2026, 12, 14)) == date(2026, 12, 14)
    assert week_start(date(2026, 12, 20)) == date(2026, 12, 14)  # Sunday ends the week
