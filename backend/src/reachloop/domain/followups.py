"""The follow-up playbook, evaluated without a model, and the checks every message must pass.

plan_steps turns an outcome into dated steps. A step can wait after the call (offset_minutes)
and can depend on what the person said in it (only_if, tested on the analyser's fields), so a
parent who booked a visit and one who only asked for the application get different messages.
The journey runner executes each step as its own job, keyed on outcome and step, so a retry
never sends a message twice.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Any

from reachloop.domain.campaigns.spec import (
    Anchor,
    CampaignSpec,
    FieldCondition,
    PlaybookAction,
    PlaybookRule,
)
from reachloop.domain.compliance.rules import IST
from reachloop.domain.compliance.windows import to_ist


@dataclass(frozen=True, slots=True)
class PlannedStep:
    index: int
    action: PlaybookAction
    template: str | None
    run_at: datetime
    task_due_at: datetime | None
    skip_reason: str | None = None
    anchor: Anchor = Anchor.OUTCOME
    skip_if_engaged: bool = False


def find_rule(spec: CampaignSpec, outcome: str, sub_label: str | None) -> PlaybookRule | None:
    """The rule for exactly (outcome, sub_label), else the rule for the outcome as a whole."""
    exact = fallback = None
    for rule in spec.playbook:
        if rule.when.outcome != outcome:
            continue
        if rule.when.sub_label is None:
            fallback = rule
        elif rule.when.sub_label == sub_label:
            exact = rule
    return exact or fallback


def _moment(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _has_value(value: Any) -> bool:
    return value is not None and value is not False and value not in ("", [], {})


def condition_holds(condition: FieldCondition, fields: Mapping[str, Any]) -> bool:
    value = fields.get(condition.field)
    if condition.is_set is not None:
        return _has_value(value) is condition.is_set
    if condition.includes is not None:
        return isinstance(value, list) and condition.includes in value
    # True == 1 in Python: a boolean field matches only a boolean value.
    return value == condition.equals and isinstance(value, bool) == isinstance(condition.equals, bool)


def plan_steps(
    spec: CampaignSpec,
    outcome: str,
    sub_label: str | None,
    fields: Mapping[str, Any],
    recorded_at: datetime,
) -> list[PlannedStep]:
    rule = find_rule(spec, outcome, sub_label)
    if rule is None:
        return []
    planned: list[PlannedStep] = []
    for index, step in enumerate(rule.steps):
        skip = None
        offset = timedelta(minutes=step.offset_minutes)
        if not all(condition_holds(c, fields) for c in step.only_if):
            run_at, skip = recorded_at, "condition_not_met"
        elif step.anchor is Anchor.VISIT_SLOT:
            slot = _moment(fields.get("visit_slot"))
            if slot is None:
                run_at, skip = recorded_at, "no_visit_slot"
            else:
                run_at = slot + offset
                if run_at < recorded_at:
                    run_at, skip = recorded_at, "anchor_passed"
        else:
            run_at = recorded_at + offset
        due = run_at + timedelta(minutes=step.task_due_minutes) if step.task_due_minutes else None
        planned.append(
            PlannedStep(
                index, step.action, step.template, run_at, due, skip, step.anchor, step.skip_if_engaged
            )
        )
    return planned


# --- Sending ---------------------------------------------------------------------------------

# Follow-ups go out in the same daytime hours as calls; a message due at night waits for 09:00.
MESSAGE_WINDOW_START = time(9, 0)
MESSAGE_WINDOW_END = time(21, 0)
# Per contact, across every campaign of the workspace, in any rolling 24 hours.
MAX_MESSAGES_PER_CONTACT_PER_DAY = 3


class SendBlock(StrEnum):
    OPTED_OUT = "opted_out"
    CONTACT_INVALID = "contact_invalid"
    NO_OPT_IN = "no_whatsapp_opt_in"
    TEMPLATE_NOT_APPROVED = "template_not_approved"
    FREQUENCY_CAP = "frequency_cap"


@dataclass(frozen=True, slots=True)
class SendFacts:
    opted_out: bool
    contact_invalid: bool
    has_opt_in: bool
    template_approved: bool
    messages_last_24h: int


def send_blocks(facts: SendFacts) -> list[SendBlock]:
    blocks = []
    if facts.opted_out:
        blocks.append(SendBlock.OPTED_OUT)
    if facts.contact_invalid:
        blocks.append(SendBlock.CONTACT_INVALID)
    if not facts.has_opt_in:
        blocks.append(SendBlock.NO_OPT_IN)
    if not facts.template_approved:
        blocks.append(SendBlock.TEMPLATE_NOT_APPROVED)
    if facts.messages_last_24h >= MAX_MESSAGES_PER_CONTACT_PER_DAY:
        blocks.append(SendBlock.FREQUENCY_CAP)
    return blocks


def next_send_time(now: datetime) -> datetime:
    """`now` if it is inside the daytime message window, else the next 09:00 IST."""
    local = to_ist(now)
    if MESSAGE_WINDOW_START <= local.time() < MESSAGE_WINDOW_END:
        return now
    day = local.date() if local.time() < MESSAGE_WINDOW_START else local.date() + timedelta(days=1)
    return datetime.combine(day, MESSAGE_WINDOW_START, IST)
