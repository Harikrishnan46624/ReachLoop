"""Phone number normalisation to E.164."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import phonenumbers
from phonenumbers import PhoneNumberFormat, PhoneNumberType

_CALLABLE_TYPES = {
    PhoneNumberType.MOBILE: "mobile",
    PhoneNumberType.FIXED_LINE: "fixed_line",
    PhoneNumberType.FIXED_LINE_OR_MOBILE: "fixed_line_or_mobile",
}

# Separators people type inside a single number. "/" and "," are deliberately absent:
# they usually join two numbers, and such a cell should be rejected, not merged.
_SEPARATORS = re.compile(r"[\s\-(). ​]")


class PhoneError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class NormalizedPhone:
    e164: str
    number_type: str
    region: str | None

    @property
    def last4(self) -> str:
        return self.e164[-4:]

    @property
    def masked(self) -> str:
        return mask_e164(self.e164)


def mask_e164(e164: str) -> str:
    """+919876543210 -> +91******3210, for logs and screens that must not show the number."""
    return e164[:3] + "*" * max(len(e164) - 7, 0) + e164[-4:]


def _to_text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        raise PhoneError("invalid", "Not a phone number")
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        # Excel stores long numbers as floats.
        if not raw.is_integer():
            raise PhoneError("invalid", "Not a phone number")
        return str(int(raw))
    text = str(raw).strip()
    # Spreadsheet exports sometimes write numbers as 9.1987654321E+11 or 9876543210.0.
    if re.fullmatch(r"\d+(\.\d+)?[eE]\+?\d+", text):
        try:
            value = Decimal(text)
        except InvalidOperation:
            return text
        if value == value.to_integral_value():
            return str(int(value))
    if re.fullmatch(r"\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def normalize_phone(raw: Any, default_region: str = "IN") -> NormalizedPhone:
    text = _SEPARATORS.sub("", _to_text(raw))
    if not text:
        raise PhoneError("missing", "Phone number is empty")
    if text.startswith("00"):
        text = "+" + text[2:]
    # Indian numbers often arrive as 91XXXXXXXXXX, country code without the plus sign.
    if default_region == "IN" and re.fullmatch(r"91[6-9]\d{9}", text):
        text = "+" + text
    try:
        number = phonenumbers.parse(text, default_region)
    except phonenumbers.NumberParseException as exc:
        raise PhoneError("invalid", "Not a phone number") from exc
    if not phonenumbers.is_valid_number(number):
        raise PhoneError("invalid", "Not a valid phone number")
    number_type = phonenumbers.number_type(number)
    if number_type not in _CALLABLE_TYPES:
        raise PhoneError("unsupported_type", "Toll-free, premium and similar numbers are not called")
    return NormalizedPhone(
        e164=phonenumbers.format_number(number, PhoneNumberFormat.E164),
        number_type=_CALLABLE_TYPES[number_type],
        region=phonenumbers.region_code_for_number(number),
    )
