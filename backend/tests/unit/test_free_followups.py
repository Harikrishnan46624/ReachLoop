"""A playbook step inside the service window goes out as a free session message: when that is
allowed, and what the template becomes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from reachloop.channels.library import message_library
from reachloop.channels.whatsapp import ButtonsReply, ListReply, TextReply
from reachloop.domain.languages import Language
from reachloop.services.journeys import free_window_open, session_version

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
VALUES = {
    "contact_name": "Priya",
    "institution_name": "Greenfield Academy",
    "student_name": "Ananya",
    "visit_time": "Sat 12 Dec, 10:00 AM",
}


def row(hours_ago: float | None, number: str | None = None) -> SimpleNamespace:
    at = None if hours_ago is None else NOW - timedelta(hours=hours_ago)
    return SimpleNamespace(last_inbound_at=at, last_inbound_number=number)


def own(number: str) -> tuple[SimpleNamespace, object]:
    return SimpleNamespace(phone_number_id=number), object()


def template(name: str):
    found = message_library().template(name, Language.ENGLISH)
    assert found is not None
    return found


def test_the_window_must_be_open_with_time_to_spare():
    assert free_window_open(row(1), None, NOW)
    assert not free_window_open(None, None, NOW)  # never wrote to us
    assert not free_window_open(row(None), None, NOW)
    assert not free_window_open(row(25), None, NOW)  # closed
    assert not free_window_open(row(23.95), None, NOW)  # closes in three minutes


def test_the_window_belongs_to_the_number_they_wrote_to():
    assert free_window_open(row(1, "own-1"), own("own-1"), NOW)
    assert not free_window_open(row(1), own("own-1"), NOW)  # wrote to the platform's number
    assert not free_window_open(row(1, "own-1"), None, NOW)  # wrote to a number since disconnected
    assert not free_window_open(row(1, "own-1"), own("own-2"), NOW)


def test_quick_replies_become_reply_buttons_with_the_same_ids():
    content = session_version(template("visit_confirmation"), VALUES)
    assert isinstance(content, ButtonsReply)
    assert content.header == "Campus visit confirmed" and content.footer == "Reply STOP to stop messages"
    assert content.body.startswith(
        "Hi Priya, your campus visit at Greenfield Academy is booked for Sat 12 Dec"
    )
    assert [b.id for b in content.buttons] == ["directions", "visit_reschedule", "call_me_back"]
    assert "{{" not in content.body


def test_more_than_three_quick_replies_become_a_list():
    content = session_version(template("admissions_open"), VALUES)
    assert isinstance(content, ListReply)
    assert [r.id for r in content.rows] == ["book_visit", "courses", "call_me_back", "stop"]


def test_every_library_template_has_a_valid_session_version():
    for known in message_library().templates:
        content = session_version(known, VALUES)
        assert isinstance(content, ButtonsReply | ListReply | TextReply)
