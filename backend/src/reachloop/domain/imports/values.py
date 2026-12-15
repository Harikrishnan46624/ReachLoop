"""Parsing spreadsheet cell values: dates, integers, text, and the minor flag."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from dateutil import parser as date_parser

from reachloop.domain.compliance.rules import ADULT_AGE

_EXCEL_EPOCH = datetime(1899, 12, 30)
MAX_TEXT = 500


def blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def parse_text(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime | date):
        value = value.isoformat()
    text = " ".join(str(value).split())
    if len(text) > MAX_TEXT:
        raise ValueError(f"longer than {MAX_TEXT} characters")
    return text


def parse_integer(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("not a whole number")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = str(value).strip()
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    raise ValueError("not a whole number")


_YES = {"yes", "y", "true", "1", "opted in", "opt in", "agreed", "ok", "हाँ", "हां", "അതെ"}
_NO = {"no", "n", "false", "0", "opted out", "not agreed", "नहीं", "ഇല്ല"}


def parse_boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float) and value in (0, 1):
        return bool(value)
    text = str(value).strip().casefold()
    if text in _YES:
        return True
    if text in _NO:
        return False
    raise ValueError("not yes or no")


def parse_datetime(value: Any, tz: tzinfo) -> datetime:
    """Parse a date or date-time cell. Naive values are read in `tz`.

    Slash and dash dates are day-first, as Indian spreadsheets write them: 02/12/2026 is
    2 December. A value missing its day, month or year is rejected instead of being completed
    from today's date.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime.combine(value, time.min)
    elif isinstance(value, int | float) and not isinstance(value, bool):
        # An Excel serial date in a cell without date formatting.
        if not 20_000 <= value <= 80_000:
            raise ValueError("not a date")
        parsed = _EXCEL_EPOCH + timedelta(days=float(value))
    else:
        text = str(value).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}([T ].*)?", text):
            try:
                parsed = datetime.fromisoformat(text)
            except ValueError as exc:
                raise ValueError("not a date") from exc
        else:
            try:
                first = date_parser.parse(text, dayfirst=True, default=datetime(2000, 1, 1))
                second = date_parser.parse(text, dayfirst=True, default=datetime(2001, 2, 2))
            except (ValueError, OverflowError) as exc:
                raise ValueError("not a date") from exc
            if first.date() != second.date():
                raise ValueError("incomplete date; give day, month and year")
            parsed = first
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=tz)


_PRESCHOOL = {
    "nursery",
    "prenursery",
    "lkg",
    "ukg",
    "kg",
    "prekg",
    "jkg",
    "skg",
    "playgroup",
    "playschool",
    "kindergarten",
    "pp1",
    "pp2",
    "preprimary",
}
_ROMAN = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
    "xi": 11,
    "xii": 12,
}
_GRADE = re.compile(r"^(?:grade|class|std|standard|gr)?\s*(\d{1,2}|[ivx]{1,4})(?:st|nd|rd|th)?$")


def is_school_grade(grade: str) -> bool:
    """True for nursery to grade 12 in the ways Indian forms write them: "LKG", "Grade 6", "Std X", "11th"."""
    text = " ".join(re.sub(r"[.\-_/]", " ", grade.casefold()).split())
    if text.replace(" ", "") in _PRESCHOOL:
        return True
    match = _GRADE.match(text)
    if not match:
        return False
    token = match.group(1)
    number = int(token) if token.isdigit() else _ROMAN.get(token, 0)
    return 1 <= number <= 12


def age_on(born: date, day: date) -> int:
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


def infer_subject_minor(*, dob: date | None, grade: str | None, default: bool, today: date) -> bool:
    """Whether the person the call is about is under 18.

    A date of birth decides. Without one, a school grade means a minor. Otherwise the
    template's default applies, which is True for school admissions so the agent errs
    towards speaking only to a parent.
    """
    if dob is not None:
        return age_on(dob, today) < ADULT_AGE
    if grade and is_school_grade(grade):
        return True
    return default
