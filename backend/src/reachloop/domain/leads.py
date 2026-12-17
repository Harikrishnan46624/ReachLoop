"""Lead scoring: how likely a family is to enrol, from what they have done so far.

The score is rules, not a model, so a counsellor can read why a family is hot: each rule that
fired is listed with its points. It is recomputed whenever something about the family changes
(a call is analysed, a visit is booked or marked, they write on WhatsApp, an admission stage is
recorded), so the People list and the task queue can be sorted by it.

Outcome labels belong to each campaign. The rules read the conventions the templates share: a
"hot" or "warm" sub-label, and the labels "not_interested" and "not_a_lead".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

HOT_AT = 70
WARM_AT = 40
BASE = 10


@dataclass(frozen=True)
class LeadSignals:
    label: str | None = None  # the latest call's outcome label (a reviewer's, if reviewed)
    sub_label: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    visit_status: str | None = None  # booked, attended, no_show or cancelled: the latest booking
    visit_upcoming: bool = False
    visit_confirmed: bool = False
    visit_feedback: str | None = None  # great, okay or poor
    whatsapp_replies_14d: int = 0
    admission_stage: str | None = None
    opted_out: bool = False
    enquiry_at: datetime | None = None


@dataclass(frozen=True)
class LeadScore:
    score: int
    tier: str  # hot, warm or cold
    reasons: list[dict[str, Any]]


def tier_for(score: int) -> str:
    return "hot" if score >= HOT_AT else "warm" if score >= WARM_AT else "cold"


def score_lead(signals: LeadSignals, now: datetime) -> LeadScore:
    if signals.opted_out:
        return LeadScore(0, "cold", [{"points": 0, "reason": "Asked not to be contacted"}])
    stage = signals.admission_stage
    if stage == "joined":
        return LeadScore(100, "hot", [{"points": 100, "reason": "Enrolled"}])
    if stage == "lost":
        return LeadScore(0, "cold", [{"points": 0, "reason": "Marked as lost"}])
    if signals.label == "not_a_lead":
        return LeadScore(0, "cold", [{"points": 0, "reason": "Not a lead on the last call"}])

    reasons: list[dict[str, Any]] = []

    def add(points: int, reason: str) -> None:
        reasons.append({"points": points, "reason": reason})

    if signals.sub_label == "hot":
        add(35, "Hot lead on the last call")
    elif signals.sub_label == "warm":
        add(20, "Warm lead on the last call")
    if signals.fields.get("application_requested") is True:
        add(15, "Asked for the application")
    questions = signals.fields.get("questions")
    if isinstance(questions, list) and {"fees", "scholarship"} & set(questions):
        add(5, "Asked about fees or scholarships")

    if signals.visit_status == "attended":
        add(25, "Came to the campus visit")
    elif signals.visit_status == "booked" and signals.visit_upcoming:
        add(15, "Has a campus visit booked")
        if signals.visit_confirmed:
            add(10, "Confirmed they are coming")
    elif signals.visit_status == "no_show":
        add(-10, "Missed their campus visit")
    if signals.visit_feedback == "great":
        add(10, "Loved the visit")
    elif signals.visit_feedback == "poor":
        add(-15, "Did not like the visit")

    if signals.whatsapp_replies_14d:
        add(min(signals.whatsapp_replies_14d * 5, 15), "Replying on WhatsApp")

    if stage == "applied":
        add(25, "Applied")
    elif stage == "fee_paid":
        add(50, "Paid the fee")

    if signals.enquiry_at is not None:
        age = now - signals.enquiry_at
        if age <= timedelta(days=7):
            add(10, "Enquired in the last 7 days")
        elif age > timedelta(days=60):
            add(-10, "Enquired more than 60 days ago")

    score = max(0, min(100, BASE + sum(r["points"] for r in reasons)))
    if signals.label == "not_interested":
        score = min(score, 15)
        add(0, "Not interested on the last call")
    reasons.sort(key=lambda r: -abs(r["points"]))
    return LeadScore(score, tier_for(score), reasons)
