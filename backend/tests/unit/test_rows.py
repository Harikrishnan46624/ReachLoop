from reachloop.domain.imports.mapping import suggest_mapping
from reachloop.domain.imports.reader import Sheet
from reachloop.domain.languages import Language
from tests.factories import NOW, admissions_spec, ist

HEADERS = [
    "Parent",
    "Mobile",
    "Student",
    "Grade",
    "Source",
    "Enquiry date",
    "Language",
    "Area",
    "DOB",
    "Fees paid",
]


def sheet(*rows: list) -> Sheet:
    return Sheet(
        headers=HEADERS,
        rows=[dict(zip(HEADERS, row, strict=True)) for row in rows],
        row_numbers=list(range(2, 2 + len(rows))),
    )


def clean(data: Sheet, **kwargs):
    from reachloop.domain.imports.rows import clean_rows

    spec = admissions_spec()
    mapping = suggest_mapping(data.headers, spec.contact_fields)
    return clean_rows(data, mapping, spec, now=NOW, **kwargs)


GOOD = [
    "Ramesh Nair",
    "+91 98765 43210",
    "Ananya",
    "Grade 6",
    "Website form",
    "06/12/2026",
    "Malayalam",
    "Kakkanad",
    None,
    "no",
]


def test_good_row_becomes_a_clean_contact():
    result = clean(sheet(GOOD))
    assert not result.rejected and not result.duplicates and not result.warnings
    (contact,) = result.contacts
    assert contact.phone.e164 == "+919876543210"
    assert contact.contact_name == "Ramesh Nair"
    assert contact.enquiry_at.date().isoformat() == "2026-12-06"
    assert contact.language is Language.MALAYALAM
    assert contact.subject_is_minor is True
    assert contact.fields == {
        "student_name": "Ananya",
        "grade": "Grade 6",
        "area": "Kakkanad",
        "notes": None,
        "student_dob": None,
    }


def test_rejections_name_row_and_field_without_repeating_values():
    bad_phone = [*GOOD[:1], "12345", *GOOD[2:]]
    no_student = [*GOOD[:2], None, *GOOD[3:]]
    future = [*GOOD[:5], "25/12/2026", *GOOD[6:]]
    result = clean(sheet(bad_phone, no_student, future))
    assert not result.contacts
    assert {(i.row, i.field, i.code) for i in result.rejected} == {
        (2, "phone", "phone_invalid"),
        (3, "student_name", "required"),
        (4, "enquiry_date", "in_future"),
    }
    assert all("12345" not in i.message for i in result.rejected)


def test_a_student_name_and_a_number_are_enough():
    row = [None, GOOD[1], GOOD[2], None, None, None, None, None, None, None]
    result = clean(sheet(row))
    assert not result.rejected
    (contact,) = result.contacts
    assert contact.contact_name is None
    assert contact.enquiry_at is None and contact.enquiry_source is None
    assert contact.fields["student_name"] == "Ananya" and contact.fields["grade"] is None
    assert contact.subject_is_minor is True  # no grade or birth date: the template's default
    # The column is mapped but this cell is empty: a promotional campaign will not call the row.
    assert [(w.field, w.code) for w in result.warnings] == [("enquiry_date", "no_enquiry_date")]


def test_a_stated_enquiry_date_fills_empty_cells_only():
    no_date = [*GOOD[:1], "+91 98765 11111", *GOOD[2:5], None, *GOOD[6:]]
    unreadable = [*GOOD[:1], "+91 98765 22222", *GOOD[2:5], "someday", *GOOD[6:]]
    stated = ist(2026, 12, 7)
    result = clean(sheet(GOOD, no_date, unreadable), stated_enquiry_at=stated)
    by_row = {c.row: c for c in result.contacts}
    assert by_row[2].enquiry_at.date().isoformat() == "2026-12-06" and not by_row[2].enquiry_date_stated
    assert by_row[3].enquiry_at == stated and by_row[3].enquiry_date_stated
    # A date that could not be read is not silently replaced by the stated one.
    assert by_row[4].enquiry_at is None
    assert ("enquiry_date", "invalid") in {(w.field, w.code) for w in result.warnings if w.row == 4}


def test_a_file_without_an_enquiry_date_column_warns_once_in_the_report_not_per_row():
    spec = admissions_spec()
    data = sheet(GOOD)
    mapping = {**suggest_mapping(data.headers, spec.contact_fields), "enquiry_date": None}
    from reachloop.domain.imports.rows import clean_rows

    result = clean_rows(data, mapping, spec, now=NOW)
    assert result.contacts[0].enquiry_at is None
    assert not result.warnings


def test_duplicates_keep_the_first_row():
    same_number_other_format = [*GOOD[:1], "09876543210", *GOOD[2:]]
    result = clean(sheet(GOOD, same_number_other_format))
    assert [c.row for c in result.contacts] == [2]
    assert [(d.row, d.code) for d in result.duplicates] == [(3, "duplicate_in_file")]
    assert "row 2" in result.duplicates[0].message


def test_bad_optional_values_warn_and_are_dropped():
    row = [*GOOD[:6], "Klingon", *GOOD[7:]]
    result = clean(sheet(row))
    (contact,) = result.contacts
    assert contact.language is None
    assert [(w.field, w.code) for w in result.warnings] == [("preferred_language", "invalid")]


def test_old_enquiries_warn_for_promotional_campaigns():
    row = [*GOOD[:5], "20/11/2026", *GOOD[6:]]
    result = clean(sheet(row))
    assert len(result.contacts) == 1
    assert [w.code for w in result.warnings] == ["enquiry_older_than_7_days"]


def test_adult_student_by_date_of_birth_is_not_a_minor():
    row = [*GOOD[:3], "B.Com", *GOOD[4:8], "01/01/2007", "no"]
    (contact,) = clean(sheet(row)).contacts
    assert contact.subject_is_minor is False
    assert contact.fields["student_dob"] == "2007-01-01"


def test_unmapped_columns_are_dropped_unless_asked_for():
    assert "unmapped" not in clean(sheet(GOOD)).contacts[0].fields
    kept = clean(sheet(GOOD), keep_unmapped=True).contacts[0].fields
    assert kept["unmapped"] == {"Fees paid": "no"}
