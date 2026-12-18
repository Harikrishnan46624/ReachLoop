"""Which slot a book_visit argument means: only a slot this call's list_visit_slots offered."""

from __future__ import annotations

import pytest

from reachloop.services.agent_calls import ToolRefused, _offered_slot_id

MORNING = "529d3806-fb37-4b65-81c2-d39c63e8d15c"
AFTERNOON = "17583ed1-ab3b-42e8-84d1-902c7c2df662"
OFFERED = [
    {"slot_id": MORNING, "starts_at": "2026-12-21T10:30:00+05:30", "spoken": "Monday 21 December, 10:30 AM"},
    {"slot_id": AFTERNOON, "starts_at": "2026-12-21T14:30:00+05:30", "spoken": "Monday 21 December, 2:30 PM"},
]


def test_an_offered_slot_id_is_accepted():
    assert _offered_slot_id(AFTERNOON, OFFERED) == AFTERNOON


@pytest.mark.parametrize(
    "reference",
    [
        "2026-12-21_10:30",
        "2026-12-21T10:30",
        "2026-12-21 10:30",
        "2026-12-21T10:30:00+05:30",
        " 2026-12-21_10:30 ",
    ],
)
def test_the_start_time_of_an_offered_slot_names_it(reference: str):
    """The agent sometimes books in the same turn as it lists, and writes the time it was told."""
    assert _offered_slot_id(reference, OFFERED) == MORNING


@pytest.mark.parametrize(
    "reference", ["2026-12-21_11:30", "2026-12-22_10:30", "slot_12345", "slot-1", "", "Monday 10:30"]
)
def test_anything_else_is_refused_with_the_open_slots(reference: str):
    with pytest.raises(ToolRefused) as refused:
        _offered_slot_id(reference, OFFERED)
    message = str(refused.value)
    assert "Nothing is booked" in message
    assert MORNING in message and AFTERNOON in message and "10:30 AM" in message
    assert "unless book_visit succeeds" in message


def test_booking_before_listing_says_to_list_first():
    with pytest.raises(ToolRefused, match="Call list_visit_slots first"):
        _offered_slot_id("2026-12-21_10:30", [])


def test_a_slot_that_was_never_offered_cannot_be_named_by_time():
    other = [{"slot_id": "x", "starts_at": "2026-12-22T10:30:00+05:30", "spoken": "Tuesday"}]
    with pytest.raises(ToolRefused):
        _offered_slot_id("2026-12-21_10:30", other)


def test_the_only_offered_slot_is_the_one_meant():
    """One slot was offered and the person said yes to it; the model's made-up id cannot mean another."""
    only = OFFERED[:1]
    assert _offered_slot_id("slot_12345", only) == MORNING
    assert _offered_slot_id("", only) == MORNING


def test_with_nothing_offered_even_a_single_reference_is_refused():
    with pytest.raises(ToolRefused, match="Call list_visit_slots first"):
        _offered_slot_id("slot_12345", [])
