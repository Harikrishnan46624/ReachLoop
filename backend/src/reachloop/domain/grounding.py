"""Grounded figures: every number the agent says must appear in a source it was given.

The technical design's guardrail: before a reply goes to text-to-speech, every number, amount
and date in it is compared with the knowledge pack and the passages retrieved on that turn. A
sentence with an unsupported figure is replaced with a line saying a counsellor will confirm it.
The same check rejects fact-sheet entries whose figures are not in their source passage.

The check is a few regular expressions and set lookups, well inside the 5 ms budget. It reads
digits in any script's sentences and English number words. The agent's prompt asks for digits,
so Hindi and Malayalam number words are not parsed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from reachloop.domain.languages import Language

# Figures small enough to be conversational ("one moment", "two minutes") pass without a source.
ALWAYS_ALLOWED = frozenset({Decimal(0), Decimal(1), Decimal(2)})

_MULTIPLIERS = {
    "k": Decimal(1_000),
    "thousand": Decimal(1_000),
    "lakh": Decimal(100_000),
    "lakhs": Decimal(100_000),
    "lac": Decimal(100_000),
    "lacs": Decimal(100_000),
    "crore": Decimal(10_000_000),
    "crores": Decimal(10_000_000),
}
_DIGITS = re.compile(
    r"(?<![\w.])(\d{1,3}(?:,\d{2,3})+|\d+)(\.\d+)?(?:\s*(k|thousand|lakhs?|lacs?|crores?)\b)?",
    re.IGNORECASE,
)

_UNIT_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen"
)
_UNITS = {word: value for value, word in enumerate(_UNIT_WORDS.split(" "))}
_TENS = {
    word: 10 * (index + 2)
    for index, word in enumerate(
        ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
    )
}
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000, "crore": 10_000_000}
_NUMBER_WORD = re.compile(
    r"\b(?:"
    + "|".join([*_UNITS, *_TENS, *_SCALES, "and"])
    + r")\b(?:[\s-]+(?:"
    + "|".join([*_UNITS, *_TENS, *_SCALES, "and"])
    + r")\b)*",
    re.IGNORECASE,
)

_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+|\n+")

# Spoken in place of a sentence whose figure has no source. The Hindi and Malayalam lines need
# review by native speakers before the pilot.
COUNSELLOR_WILL_CONFIRM: dict[Language, str] = {
    Language.ENGLISH: "A counsellor will confirm the exact figure for you.",
    Language.HINDI: "सटीक जानकारी हमारे काउंसलर आपको बताएंगे।",
    Language.MALAYALAM: "കൃത്യമായ വിവരം ഞങ്ങളുടെ കൗൺസിലർ അറിയിക്കും.",
}
# In place of a sentence whose figure is not an amount (a date, a time, a count). "The exact
# figure" read as nonsense there (live WhatsApp replies, 16 December 2026). The Hindi and Malayalam
# lines above already say "the exact information", so they serve both.
COUNSELLOR_WILL_CONFIRM_DETAILS: dict[Language, str] = {
    **COUNSELLOR_WILL_CONFIRM,
    Language.ENGLISH: "A counsellor will confirm the details with you.",
}
# A sentence about money: its replacement may speak of "the exact figure".
_MONEY = re.compile(
    r"[₹%]|\b(?:rs\.?|inr|rupees?|fees?|lakhs?|lacs?|crores?|amount|cost|price|percent|per cent"
    r"|scholarships?|discount|concession|instal+ments?|deposit)(?!\w)|रुपये|रुपए|फीस|രൂപ|ഫീസ്",
    re.IGNORECASE,
)


def is_about_money(sentence: str, figures_in_it: Iterable[Decimal] = ()) -> bool:
    """A money word, or a figure of 1,000 or more that is not a year ("The bus is 12,000 extra")."""
    if _MONEY.search(sentence):
        return True
    return any(v >= 1000 and not (1900 <= v <= 2100 and v == v.to_integral_value()) for v in figures_in_it)


def _digit_values(text: str, *, bare: bool) -> set[Decimal]:
    """Numbers written in digits. With `bare`, "85k" also gives 85, as a source may be quoted that way."""
    values: set[Decimal] = set()
    for match in _DIGITS.finditer(text):
        whole, fraction, unit = match.groups()
        try:
            number = Decimal(whole.replace(",", "") + (fraction or ""))
        except InvalidOperation:
            continue
        if unit:
            if bare:
                values.add(number)
            number *= _MULTIPLIERS[unit.lower()]
        values.add(number)
    return {v.normalize() for v in values}


def _words_value(phrase: str) -> Decimal | None:
    total = current = 0
    seen = False
    for word in re.split(r"[\s-]+", phrase.lower()):
        if word == "and" or not word:
            continue
        seen = True
        if word in _UNITS:
            current += _UNITS[word]
        elif word in _TENS:
            current += _TENS[word]
        elif word == "hundred":
            current = max(current, 1) * 100
        else:
            total += max(current, 1) * _SCALES[word]
            current = 0
    return Decimal(total + current) if seen else None


def figures(text: str, *, bare: bool = False) -> set[Decimal]:
    """Every number `text` states, normalised so "85,000", "85000" and "85 thousand" compare equal."""
    values = _digit_values(text, bare=bare)
    # Number words, read from what the digit pattern left, so "2.5 lakh" is not also "1 lakh".
    for match in _NUMBER_WORD.finditer(_DIGITS.sub(" ", text)):
        phrase = match.group(0)
        if phrase.strip().lower() == "and":
            continue
        value = _words_value(phrase)
        if value is not None:
            values.add(value.normalize())
    return values


def source_figures(text: str) -> set[Decimal]:
    """What a reply may quote from a source: its figures and the bare numbers in "85k", "2.5 lakh"."""
    return figures(text, bare=True)


def allowed_figures(sources: Iterable[str]) -> frozenset[Decimal]:
    allowed: set[Decimal] = set(ALWAYS_ALLOWED)
    for source in sources:
        allowed |= source_figures(source)
    return frozenset(allowed)


def unsupported(text: str, allowed: frozenset[Decimal]) -> set[Decimal]:
    return {value for value in figures(text) if value.normalize() not in allowed}


def split_sentences(text: str) -> list[str]:
    return [part for part in _SENTENCE_END.split(text) if part.strip()]


@dataclass(frozen=True)
class GroundedText:
    text: str
    replaced: tuple[str, ...]  # the sentences taken out, for the log

    @property
    def changed(self) -> bool:
        return bool(self.replaced)


def confirm_line(sentence: str, language: Language, missing: Iterable[Decimal] = ()) -> str:
    """What replaces `sentence`: "the exact figure" for money, "the details" for anything else."""
    money = is_about_money(sentence, missing)
    table = COUNSELLOR_WILL_CONFIRM if money else COUNSELLOR_WILL_CONFIRM_DETAILS
    return table.get(language, table[Language.ENGLISH])


def ground(text: str, allowed: frozenset[Decimal], language: Language) -> GroundedText:
    """Replace each sentence that states an unsupported figure, and only those sentences. A run
    of replaced sentences becomes one line."""
    fallbacks = {*COUNSELLOR_WILL_CONFIRM.values(), *COUNSELLOR_WILL_CONFIRM_DETAILS.values()}
    kept: list[str] = []
    replaced: list[str] = []
    for sentence in split_sentences(text):
        missing = unsupported(sentence, allowed)
        if missing:
            replaced.append(sentence)
            if not kept or kept[-1] not in fallbacks:
                kept.append(confirm_line(sentence, language, missing))
        else:
            kept.append(sentence.strip())
    return GroundedText(" ".join(kept), tuple(replaced))


@dataclass(frozen=True)
class UnsourcedStatement:
    sentence: str
    figures: frozenset[Decimal]


def unsourced_statements(spoken: Iterable[str], allowed: frozenset[Decimal]) -> list[UnsourcedStatement]:
    """After a call: each sentence the agent spoke that states a figure no source gives.

    The voice agent runs on the vendor's platform, so nothing is replaced while it speaks; this
    finds what should have been, for a counsellor to correct with the person.
    """
    found: list[UnsourcedStatement] = []
    for text in spoken:
        for sentence in split_sentences(text):
            missing = unsupported(sentence, allowed)
            if missing:
                found.append(UnsourcedStatement(sentence.strip(), frozenset(missing)))
    return found


def figure_label(value: Decimal) -> str:
    """A figure for a counsellor's task. Long digit runs, which may be phone numbers, are masked."""
    text = format(value.normalize(), "f")
    digits = sum(ch.isdigit() for ch in text)
    if digits >= 9 and value == value.to_integral_value():
        return "a long number"
    if value == value.to_integral_value() and abs(value) >= 1000:
        return f"{int(value):,}"
    return text
