"""Suggest and validate which spreadsheet column fills which contact field."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from reachloop.domain.campaigns.spec import ContactField

_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)


def normalize_header(text: str) -> str:
    return " ".join(_NON_WORD.sub(" ", text.casefold()).split())


def _names(field: ContactField) -> list[str]:
    names = [field.key.replace("_", " "), field.label, *field.synonyms]
    return list(dict.fromkeys(n for n in (normalize_header(x) for x in names) if n))


def suggest_mapping(headers: Iterable[str], fields: Iterable[ContactField]) -> dict[str, str | None]:
    """Map each field key to the best-matching header, or None.

    An exact match beats a header that merely contains a field name, and a longer name
    beats a shorter one, so "Student Name" goes to student_name, not to the generic "name".
    Each header is used at most once.
    """
    fields = list(fields)
    headers = list(headers)
    candidates: list[tuple[int, int, str, str]] = []
    for field_order, field in enumerate(fields):
        for header in headers:
            normalized = normalize_header(header)
            if not normalized:
                continue
            best = 0
            for name in _names(field):
                if normalized == name:
                    best = max(best, 1000 + len(name))
                elif re.search(rf"(?:^| ){re.escape(name)}(?: |$)", normalized):
                    best = max(best, 100 + len(name))
            if best:
                candidates.append((best, -field_order, field.key, header))
    mapping: dict[str, str | None] = {field.key: None for field in fields}
    used: set[str] = set()
    for _, _, key, header in sorted(candidates, reverse=True):
        if mapping[key] is None and header not in used:
            mapping[key] = header
            used.add(header)
    return mapping


def validate_mapping(
    mapping: Mapping[str, str | None], headers: Iterable[str], fields: Iterable[ContactField]
) -> list[str]:
    headers = set(headers)
    by_key = {field.key: field for field in fields}
    problems: list[str] = []
    for key in mapping:
        if key not in by_key:
            problems.append(f"Unknown field {key!r}.")
    seen: dict[str, str] = {}
    for key, header in mapping.items():
        if header is None:
            continue
        if header not in headers:
            problems.append(f"Field {key!r} is mapped to {header!r}, which is not a column in the file.")
        elif header in seen:
            problems.append(f"Column {header!r} is mapped to both {seen[header]!r} and {key!r}.")
        else:
            seen[header] = key
    for key, field in by_key.items():
        if field.required and not mapping.get(key):
            problems.append(f"Required field {field.label!r} ({key}) has no column.")
    return problems
