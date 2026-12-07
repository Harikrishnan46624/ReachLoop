from datetime import date, datetime

import pytest

from reachloop.domain.compliance.rules import IST
from reachloop.domain.imports.values import (
    age_on,
    infer_subject_minor,
    is_school_grade,
    parse_datetime,
    parse_integer,
    parse_text,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("02/12/2026", date(2026, 12, 2)),  # day first, as Indian forms write it
        ("2-12-2026", date(2026, 12, 2)),
        ("2 Dec 2026", date(2026, 12, 2)),
        ("December 2, 2026", date(2026, 12, 2)),
        ("2026-12-02", date(2026, 12, 2)),  # ISO stays year-month-day
        (datetime(2026, 12, 2, 14, 30), date(2026, 12, 2)),
        (date(2026, 12, 2), date(2026, 12, 2)),
        (46358, date(2026, 12, 2)),  # Excel serial number
    ],
)
def test_dates_parse_day_first(raw, expected):
    parsed = parse_datetime(raw, IST)
    assert parsed.date() == expected
    assert parsed.tzinfo is not None


def test_iso_time_with_offset_is_kept():
    parsed = parse_datetime("2026-12-02T10:30:00+05:30", IST)
    assert parsed.hour == 10 and parsed.utcoffset().total_seconds() == 19800


@pytest.mark.parametrize("raw", ["Dec 2026", "12", "tomorrow", "2026-13-45", 5])
def test_incomplete_or_wrong_dates_are_rejected(raw):
    with pytest.raises(ValueError):
        parse_datetime(raw, IST)


def test_text_and_integer_parsing():
    assert parse_text("  Kakkanad   East ") == "Kakkanad East"
    assert parse_text(6.0) == "6"
    assert parse_integer("12") == 12 and parse_integer(3.0) == 3
    with pytest.raises(ValueError):
        parse_integer("3.5")
    with pytest.raises(ValueError):
        parse_text("x" * 501)


@pytest.mark.parametrize(
    "grade", ["LKG", "UKG", "Nursery", "Pre-KG", "Grade 6", "class 10", "Std X", "XII", "11th", "6", "PP1"]
)
def test_school_grades_are_recognised(grade):
    assert is_school_grade(grade)


@pytest.mark.parametrize("grade", ["B.Com", "MBA", "Grade 13", "BSc Computer Science", "Diploma"])
def test_other_courses_are_not_school_grades(grade):
    assert not is_school_grade(grade)


def test_minor_flag_prefers_date_of_birth():
    today = date(2026, 12, 8)
    assert age_on(date(2008, 12, 8), today) == 18
    assert age_on(date(2008, 12, 9), today) == 17
    # A date of birth decides, even against the grade or the default.
    assert infer_subject_minor(dob=date(2008, 1, 1), grade="XII", default=True, today=today) is False
    assert infer_subject_minor(dob=date(2010, 1, 1), grade="B.Com", default=False, today=today) is True
    # Without one, a school grade means a minor; otherwise the template default applies.
    assert infer_subject_minor(dob=None, grade="Grade 6", default=False, today=today) is True
    assert infer_subject_minor(dob=None, grade="B.Com", default=False, today=today) is False
    assert infer_subject_minor(dob=None, grade="B.Com", default=True, today=today) is True
