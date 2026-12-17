"""Why families say no: the reasons report's categories.

From admissions template 1.7.0 the call analyser files each objection under a category itself
(objection_category). Older calls only have the parent's objection in a few words, so those are
sorted by the keywords below; a counsellor's "lost" reason on an admission record is used as given.
"""

from __future__ import annotations

import re

CATEGORIES = (
    "chose_other_institution",
    "fees",
    "distance",
    "course_unavailable",
    "timing",
    "not_eligible",
    "other",
)

LABELS = {
    "chose_other_institution": "Chose another institution",
    "fees": "Fees",
    "distance": "Distance or transport",
    "course_unavailable": "Course not offered",
    "timing": "Timing or intake",
    "not_eligible": "Not eligible",
    "no_response": "Stopped responding",
    "other": "Other",
}

_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "chose_other_institution",
        (
            "another school",
            "another college",
            "other school",
            "other college",
            "already admitted",
            "already joined",
            "joined elsewhere",
            "chose",
            "decided on",
            "got admission",
            "competitor",
        ),
    ),
    ("fees", ("fee", "fees", "expensive", "costly", "afford", "budget", "price", "cost")),
    ("distance", ("far", "distance", "transport", "bus", "travel", "commute", "location", "hostel")),
    (
        "course_unavailable",
        (
            "course not",
            "not offered",
            "no such course",
            "stream",
            "branch not",
            "subject not",
            "specialisation",
        ),
    ),
    ("timing", ("next year", "later", "timing", "intake", "too late", "too early", "not now")),
    ("not_eligible", ("eligib", "marks", "percentage", "age limit", "cut-off", "cutoff", "qualif")),
)


def categorise(objection: str | None) -> str | None:
    """A category for an objection in free text; None when there is no objection to sort."""
    if not objection or not objection.strip():
        return None
    text = re.sub(r"\s+", " ", objection.casefold())
    for category, words in _KEYWORDS:
        # Matched at the start of a word: "fee" finds "fees", and "far" is not found inside "affordable".
        if any(re.search(rf"\b{re.escape(word)}", text) for word in words):
            return category
    return "other"


def clean_competitor(name: str | None) -> str | None:
    """A competitor's name as the report groups it: trimmed, spaces collapsed, each word capitalised.
    None for no name, or a placeholder such as "none"."""
    if not name:
        return None
    text = re.sub(r"\s+", " ", name).strip(" .,'\"")
    if len(text) < 2 or text.casefold() in _NO_NAME:
        return None
    return " ".join(word[:1].upper() + word[1:] for word in text.split(" "))[:100]


_NO_NAME = frozenset({"none", "no", "nil", "na", "n/a", "unknown", "not mentioned", "not sure", "null"})
