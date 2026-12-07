import pytest

from reachloop.domain.languages import Language, parse_language
from reachloop.domain.phone import PhoneError, mask_e164, normalize_phone


@pytest.mark.parametrize(
    "raw",
    [
        "9876543210",
        "+91 98765 43210",
        "+91-98765-43210",
        "098765 43210",
        "919876543210",
        "0091 9876543210",
        "(+91) 98765.43210",
        9876543210,
        9876543210.0,
        "9.87654321E+9",
        "9876543210.0",
    ],
)
def test_indian_mobile_formats_normalise_to_e164(raw):
    phone = normalize_phone(raw)
    assert phone.e164 == "+919876543210"
    assert phone.number_type == "mobile"
    assert phone.last4 == "3210"


def test_landline_is_accepted():
    assert normalize_phone("0484 234 5678").number_type == "fixed_line"


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("", "missing"),
        (None, "missing"),
        ("12345", "invalid"),
        ("not a number", "invalid"),
        ("98765 43210 / 98765 43211", "invalid"),
        ("1800 123 4567", "unsupported_type"),
        (True, "invalid"),
    ],
)
def test_bad_numbers_are_rejected_with_a_code(raw, code):
    with pytest.raises(PhoneError) as info:
        normalize_phone(raw)
    assert info.value.code == code


def test_mask_hides_the_middle_digits():
    assert mask_e164("+919876543210") == "+91******3210"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Malayalam", Language.MALAYALAM),
        ("ml", Language.MALAYALAM),
        ("മലയാളം", Language.MALAYALAM),
        ("hi_IN", Language.HINDI),
        ("हिंदी", Language.HINDI),
        (" English ", Language.ENGLISH),
        ("Oriya", Language.ODIA),
    ],
)
def test_languages_parse_from_common_spellings(raw, expected):
    assert parse_language(raw) is expected


def test_blank_language_is_none_and_unknown_raises():
    assert parse_language("  ") is None
    with pytest.raises(ValueError):
        parse_language("Klingon")
