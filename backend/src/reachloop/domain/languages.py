"""Languages the voice stack can speak, as BCP-47 codes in the form the speech APIs expect."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any


class Language(StrEnum):
    ENGLISH = "en-IN"
    HINDI = "hi-IN"
    MALAYALAM = "ml-IN"
    TAMIL = "ta-IN"
    TELUGU = "te-IN"
    KANNADA = "kn-IN"
    MARATHI = "mr-IN"
    BENGALI = "bn-IN"
    GUJARATI = "gu-IN"
    PUNJABI = "pa-IN"
    ODIA = "od-IN"


def _norm(text: str) -> str:
    return re.sub(r"[\s_.]+", "-", text.strip().casefold()).strip("-")


_ALIASES: dict[str, Language] = {}


def _alias(language: Language, *names: str) -> None:
    for name in (language.value, *names):
        _ALIASES[_norm(name)] = language


_alias(Language.ENGLISH, "en", "eng", "english", "अंग्रेज़ी", "ഇംഗ്ലീഷ്")
_alias(Language.HINDI, "hi", "hin", "hindi", "हिंदी", "हिन्दी")
_alias(Language.MALAYALAM, "ml", "mal", "malayalam", "മലയാളം")
_alias(Language.TAMIL, "ta", "tam", "tamil", "தமிழ்")
_alias(Language.TELUGU, "te", "tel", "telugu", "తెలుగు")
_alias(Language.KANNADA, "kn", "kan", "kannada", "ಕನ್ನಡ")
_alias(Language.MARATHI, "mr", "mar", "marathi", "मराठी")
_alias(Language.BENGALI, "bn", "ben", "bengali", "bangla", "বাংলা")
_alias(Language.GUJARATI, "gu", "guj", "gujarati", "ગુજરાતી")
_alias(Language.PUNJABI, "pa", "pan", "punjabi", "ਪੰਜਾਬੀ")
_alias(Language.ODIA, "od", "or", "ori", "odia", "oriya", "ଓଡ଼ିଆ")


def parse_language(value: Any) -> Language | None:
    """Map a spreadsheet value such as "Malayalam", "ml" or "हिंदी" to a Language.

    Blank values return None. Unknown values raise ValueError.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return _ALIASES[_norm(text)]
    except KeyError:
        raise ValueError(f"unknown language {text!r}") from None
