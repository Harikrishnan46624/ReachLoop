import io
from datetime import datetime

import pytest
from openpyxl import Workbook

from reachloop.domain.imports.mapping import suggest_mapping, validate_mapping
from reachloop.domain.imports.reader import ImportFileError, read_sheet
from tests.factories import admissions_spec

# The column names from the product document's Step 1 table.
PRODUCT_DOC_HEADERS = [
    "Parent or guardian name",
    "Mobile number",
    "Student name",
    "Grade or course of interest",
    "Enquiry source",
    "Enquiry date",
    "Preferred language",
    "Area",
    "Notes",
]


def xlsx(rows: list[list]) -> bytes:
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_csv_with_bom_semicolons_and_blank_rows():
    data = "﻿Name;Mobile\n\nRamesh Nair;9876543210\n;\nLeela;9876543211\n".encode()
    sheet = read_sheet(data, "list.csv", max_rows=10)
    assert sheet.headers == ["Name", "Mobile"]
    assert [r["Name"] for r in sheet.rows] == ["Ramesh Nair", "Leela"]
    assert sheet.row_numbers == [3, 5]


def test_cp1252_csv_from_excel_on_windows():
    data = "Name,Notes\nRamesh,Fees \x96 instalments\n".encode("latin-1")
    sheet = read_sheet(data, "LIST.CSV", max_rows=10)
    assert sheet.rows[0]["Notes"] == "Fees – instalments"


def test_xlsx_with_duplicate_and_missing_headers():
    data = xlsx(
        [["Name", "Phone", None, "phone"], ["Ramesh", 9876543210, "x", "y"], [None, None, None, None]]
    )
    sheet = read_sheet(data, "list.xlsx", max_rows=10)
    assert sheet.headers == ["Name", "Phone", "Column 3", "phone (2)"]
    assert sheet.rows == [{"Name": "Ramesh", "Phone": 9876543210, "Column 3": "x", "phone (2)": "y"}]


def test_xlsx_keeps_dates_as_datetimes():
    data = xlsx([["Enquiry date"], [datetime(2026, 12, 2)]])
    assert read_sheet(data, "a.xlsx", max_rows=10).rows[0]["Enquiry date"] == datetime(2026, 12, 2)


@pytest.mark.parametrize(
    ("data", "name", "code"),
    [
        (b"a,b\n1,2\n", "list.xls", "unsupported_format"),
        (b"a,b\n1,2\n", "list.pdf", "unsupported_format"),
        (b"", "list.csv", "empty"),
        (b"Name,Phone\n", "list.csv", "empty"),
        (b"not a zip", "list.xlsx", "unreadable"),
        (b"Name\n1\n2\n3\n", "list.csv", "too_many_rows"),
    ],
)
def test_bad_files_are_rejected(data, name, code):
    with pytest.raises(ImportFileError) as info:
        read_sheet(data, name, max_rows=2)
    assert info.value.code == code


def test_product_doc_headers_map_to_every_field():
    mapping = suggest_mapping(PRODUCT_DOC_HEADERS, admissions_spec().contact_fields)
    assert mapping == {
        "contact_name": "Parent or guardian name",
        "phone": "Mobile number",
        "student_name": "Student name",
        "grade": "Grade or course of interest",
        "enquiry_source": "Enquiry source",
        "enquiry_date": "Enquiry date",
        "preferred_language": "Preferred language",
        "area": "Area",
        "notes": "Notes",
        "student_dob": None,
        "whatsapp_opt_in": None,
    }


def test_messy_headers_map_by_synonym_and_specific_names_win():
    headers = ["Name", "Student Name", "Father's Mobile No.", "Class", "Date", "DOB", "Source", "Remarks"]
    mapping = suggest_mapping(headers, admissions_spec().contact_fields)
    assert mapping["student_name"] == "Student Name"
    assert mapping["contact_name"] == "Name"
    assert mapping["phone"] == "Father's Mobile No."
    assert mapping["grade"] == "Class"
    assert mapping["enquiry_date"] == "Date"
    assert mapping["student_dob"] == "DOB"
    assert mapping["enquiry_source"] == "Source"
    assert mapping["notes"] == "Remarks"


def test_a_lone_name_column_is_the_students():
    fields = admissions_spec().contact_fields
    mapping = suggest_mapping(["Name", "Mobile"], fields)
    assert mapping["student_name"] == "Name"
    assert mapping["phone"] == "Mobile"
    assert mapping["contact_name"] is None
    # Only the student's name and the number are needed.
    assert validate_mapping(mapping, ["Name", "Mobile"], fields) == []


def test_mapping_validation_reports_every_problem():
    fields = admissions_spec().contact_fields
    problems = validate_mapping(
        {"phone": "Mobile", "contact_name": "Mobile", "bogus": "Name"},
        ["Mobile", "Name"],
        fields,
    )
    text = " ".join(problems)
    assert "Unknown field 'bogus'" in text
    assert "mapped to both" in text
    assert "Student name" in text  # required and unmapped
    assert "Enquiry date" not in text  # optional
    assert "not a column" in " ".join(validate_mapping({"student_name": "Missing"}, ["Mobile"], fields))
    assert validate_mapping(suggest_mapping(PRODUCT_DOC_HEADERS, fields), PRODUCT_DOC_HEADERS, fields) == []
