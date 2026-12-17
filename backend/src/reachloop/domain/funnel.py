"""The family funnel: each family counted once, at the furthest step it has reached.

A family that joined also counts as having applied, visited, booked, shown interest, talked to us
and been worked, so every step is no larger than the one before it and the rate at each step reads
as "of those who got this far, how many went on". Signals can arrive out of order: a visit booked
over WhatsApp without a call still puts the family past "talked to" and "interested".

Every family sits in exactly one group: where it stopped, such as "interested, no visit booked" or
"missed the visit, not rebooked". A step's stuck families are its groups, the People page filters
by group, and the "do this next" list counts the groups a counsellor should work first. Two more
groups cut across those: hot leads with no visit, and visits tomorrow that are not yet confirmed.

The step with the lowest rate is flagged as the biggest drop-off, but only where the rate rests on
enough families and, past the visit, on attendance and admission data complete enough to trust.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

PAISA = Decimal("0.01")

STAGES = (
    "listed",
    "worked",
    "talked",
    "interested",
    "visit_booked",
    "visited",
    "applied",
    "fee_paid",
    "joined",
)
_INDEX = {key: i for i, key in enumerate(STAGES)}

# Where a family stopped, by the step it reached. A family at "visit booked" is placed by its visit.
STEP_GROUPS: dict[str, tuple[str, ...]] = {
    "listed": ("not_tried",),
    "worked": ("not_reached",),
    "talked": ("no_interest",),
    "interested": ("interested_no_visit",),
    "visit_booked": ("visit_upcoming", "missed_visit", "visit_unmarked"),
    "visited": ("came_no_application",),
    "applied": ("applied_no_fee",),
    "fee_paid": ("paid_not_joined",),
    "joined": ("joined",),
}
# Groups that cut across the ones above.
EXTRA_GROUPS = ("hot_no_visit", "visit_tomorrow_unconfirmed")
GROUPS = (*(g for groups in STEP_GROUPS.values() for g in groups), *EXTRA_GROUPS)
# What a counsellor should work first, in order. Unmarked visits are counted per booking elsewhere.
NEXT_ACTIONS = ("hot_no_visit", "missed_visit", "visit_tomorrow_unconfirmed", "came_no_application")

# A rate on fewer families than this is too noisy to call a drop-off.
MIN_BASE_FOR_LEAK = 20
# "Worked" measures how far through the list the campaign is, not a loss, so it is never flagged.
LEAK_CANDIDATES = STAGES[2:]
# Steps whose rate depends on what the institution records after the visit.
NEEDS_ATTENDANCE = ("visited",)
NEEDS_ADMISSIONS = ("applied", "fee_paid", "joined")
# Admission rank (services/admissions.STAGE_ORDER) to the funnel step it reaches.
ADMISSION_STEPS = ("applied", "fee_paid", "joined")


@dataclass(frozen=True, slots=True)
class Family:
    """What the campaign knows about one family on its list."""

    worked: bool = False  # called, or written to on WhatsApp
    talked: bool = False  # answered a call (not a voicemail) or replied on WhatsApp
    interested: bool = False  # a call was labelled a lead
    hot: bool = False  # ... and a hot one
    visit_booked: bool = False  # holds a visit that was not cancelled
    visit_upcoming: bool = False  # holds a visit still to happen or within its marking window
    visit_tomorrow_unconfirmed: bool = False  # holds a visit tomorrow they have not confirmed
    no_show: bool = False  # a visit was marked missed
    visited: bool = False  # a visit was marked attended
    admission_rank: int = -1  # furthest admission stage not lost: 0 applied, 1 fee paid, 2 joined


def furthest(family: Family) -> int:
    """Index in STAGES of the furthest step this family has reached."""
    if family.admission_rank >= 0:
        return _INDEX[ADMISSION_STEPS[min(family.admission_rank, len(ADMISSION_STEPS) - 1)]]
    for key, reached in (
        ("visited", family.visited),
        ("visit_booked", family.visit_booked),
        ("interested", family.interested),
        ("talked", family.talked),
        ("worked", family.worked),
    ):
        if reached:
            return _INDEX[key]
    return _INDEX["listed"]


def group_of(family: Family) -> str:
    """The one group this family sits in: where it stopped."""
    step = STAGES[furthest(family)]
    if step == "visit_booked":
        # A family that missed one visit but has another booked is waiting, not a no-show.
        if family.visit_upcoming:
            return "visit_upcoming"
        return "missed_visit" if family.no_show else "visit_unmarked"
    return STEP_GROUPS[step][0]


def in_group(family: Family, group: str) -> bool:
    if group == "hot_no_visit":
        return family.hot and group_of(family) == "interested_no_visit"
    if group == "visit_tomorrow_unconfirmed":
        return family.visit_tomorrow_unconfirmed
    return group_of(family) == group


def _rate(count: int, base: int) -> float | None:
    return round(count / base, 3) if base else None


def _per(spend: Decimal, families: int) -> str | None:
    """Spend per family at a step; none before anything is spent or anyone gets there."""
    return str((spend / families).quantize(PAISA)) if families and spend else None


def build(
    families: Iterable[Family],
    *,
    spend: Decimal,
    attendance_trusted: bool,
    admissions_trusted: bool,
) -> dict[str, Any]:
    """The funnel steps, each with its count, rate, stuck groups and cost per family."""
    rows = list(families)
    at = [furthest(f) for f in rows]
    count = [sum(1 for i in at if i >= step) for step in range(len(STAGES))]
    stuck = [sum(1 for i in at if i == step) for step in range(len(STAGES))]
    groups = Counter(group_of(f) for f in rows)
    for extra in EXTRA_GROUPS:
        groups[extra] = sum(1 for f in rows if in_group(f, extra))
    hot = sum(1 for f, i in zip(rows, at, strict=True) if i >= _INDEX["interested"] and f.hot)

    steps: list[dict[str, Any]] = []
    for idx, key in enumerate(STAGES):
        base: int | None
        if idx == 0:
            base = None
        elif key == "visited":
            # Whether a family came can only be known once its visit has happened.
            base = count[_INDEX["visit_booked"]] - groups["visit_upcoming"]
        else:
            base = count[idx - 1]
        step: dict[str, Any] = {
            "key": key,
            "count": count[idx],
            "base": base,
            "rate": _rate(count[idx], base) if base is not None else None,
            "stuck": stuck[idx],
            # Families who joined are not stuck; their group is still there to list them.
            "groups": []
            if key == "joined"
            else [{"key": g, "count": groups[g]} for g in STEP_GROUPS[key] if groups[g]],
            "cost_per_family_inr": _per(spend, count[idx]),
            "trusted": not (
                (key in NEEDS_ATTENDANCE and not attendance_trusted)
                or (key in NEEDS_ADMISSIONS and not admissions_trusted)
            ),
        }
        if key == "interested":
            step["hot"] = hot
            step["hot_no_visit"] = groups["hot_no_visit"]
        steps.append(step)

    candidates = [
        s
        for s in steps
        if s["key"] in LEAK_CANDIDATES
        and s["rate"] is not None
        and s["rate"] < 1
        and s["trusted"]
        and s["base"] >= MIN_BASE_FOR_LEAK
    ]
    leak = min(candidates, key=lambda s: (s["rate"], -s["base"]), default=None)
    return {
        "steps": steps,
        "biggest_drop": leak["key"] if leak else None,
        "min_base_for_drop": MIN_BASE_FOR_LEAK,
        "next_actions": [{"key": g, "count": groups[g]} for g in NEXT_ACTIONS if groups[g]],
    }


def returns(
    *,
    spend: Decimal,
    joined: int,
    average_fee: Decimal | None,
    baseline_cost_per_admission: Decimal | None,
) -> dict[str, Any]:
    """What the families who joined are worth against what the campaign spent.

    The fee is the institution's average first-year fee, from its growth settings. The baseline is
    what one admission cost before, if the institution knows it; the saving is what the same
    admissions would have cost at that rate, less what this campaign spent.
    """
    fee_value = average_fee * joined if average_fee is not None and joined else None
    baseline_cost = baseline_cost_per_admission * joined if baseline_cost_per_admission and joined else None
    return {
        "average_fee_inr": str(average_fee.quantize(PAISA)) if average_fee is not None else None,
        "joined": joined,
        "fee_value_inr": str(fee_value.quantize(PAISA)) if fee_value is not None else None,
        "return_multiple": round(float(fee_value / spend), 1) if fee_value is not None and spend else None,
        "baseline_cost_per_admission_inr": (
            str(baseline_cost_per_admission.quantize(PAISA))
            if baseline_cost_per_admission is not None
            else None
        ),
        "saved_vs_baseline_inr": str((baseline_cost - spend).quantize(PAISA))
        if baseline_cost is not None
        else None,
    }


def week_start(day: date) -> date:
    """The Monday of the week a day falls in."""
    return day - timedelta(days=day.weekday())
