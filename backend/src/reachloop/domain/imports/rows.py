"""Turn mapped spreadsheet rows into clean contacts, with a reason for every rejected row.

Issues name the row and field but never repeat the cell's value, so import reports can be
shown and stored without copying phone numbers or names around.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from reachloop.domain.campaigns.spec import CORE_FIELDS, CampaignSpec, FieldType
from reachloop.domain.compliance.rules import ENQUIRY_CONTACT_PERIOD, IST, CampaignType
from reachloop.domain.imports.reader import Sheet
from reachloop.domain.imports.values import (
    MAX_TEXT,
    blank,
    infer_subject_minor,
    parse_boolean,
    parse_datetime,
    parse_integer,
    parse_text,
)
from reachloop.domain.languages import Language, parse_language
from reachloop.domain.phone import NormalizedPhone, PhoneError, normalize_phone

# An enquiry date a little ahead of now is clock skew; more than this is a data error.
FUTURE_TOLERANCE = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class RowIssue:
    row: int
    field: str | None
    code: str
    message: str


@dataclass(slots=True)
class CleanContact:
    row: int
    phone: NormalizedPhone
    contact_name: str | None
    # None: no enquiry date in the row and none stated for the file, so no enquiry proof.
    enquiry_at: datetime | None
    enquiry_source: str | None
    language: Language | None
    subject_is_minor: bool
    fields: dict[str, Any]  # template-specific fields, JSON-ready
    whatsapp_opt_in: bool = False  # the file says the person agreed to WhatsApp messages
    # The enquiry date is the one the uploader stated for rows without their own.
    enquiry_date_stated: bool = False


@dataclass(slots=True)
class CleanResult:
    contacts: list[CleanContact] = field(default_factory=list)
    rejected: list[RowIssue] = field(default_factory=list)
    duplicates: list[RowIssue] = field(default_factory=list)
    warnings: list[RowIssue] = field(default_factory=list)


def _parse(field_type: FieldType, raw: Any, default_region: str) -> Any:
    match field_type:
        case FieldType.PHONE:
            return normalize_phone(raw, default_region)
        case FieldType.DATE:
            return parse_datetime(raw, IST)
        case FieldType.INTEGER:
            return parse_integer(raw)
        case FieldType.LANGUAGE:
            return parse_language(raw)
        case FieldType.BOOLEAN:
            return parse_boolean(raw)
        case FieldType.STRING:
            return parse_text(raw)


def _json_value(field_type: FieldType, value: Any) -> Any:
    if value is None:
        return None
    if field_type is FieldType.DATE:
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if field_type is FieldType.LANGUAGE:
        return value.value
    return value


def clean_rows(
    sheet: Sheet,
    mapping: Mapping[str, str | None],
    spec: CampaignSpec,
    *,
    now: datetime,
    default_region: str = "IN",
    keep_unmapped: bool = False,
    stated_enquiry_at: datetime | None = None,
) -> CleanResult:
    """`stated_enquiry_at` is the enquiry date the uploader gave for rows without their own."""
    result = CleanResult()
    mapped_headers = {h for h in mapping.values() if h}
    date_column = bool(mapping.get("enquiry_date"))
    first_row_for_phone: dict[str, int] = {}

    for row, number in zip(sheet.rows, sheet.row_numbers, strict=True):
        errors: list[RowIssue] = []
        warnings: list[RowIssue] = []
        values: dict[str, Any] = {}

        for spec_field in spec.contact_fields:
            header = mapping.get(spec_field.key)
            raw = row.get(header) if header else None
            values[spec_field.key] = None
            if blank(raw):
                if spec_field.required:
                    errors.append(
                        RowIssue(number, spec_field.key, "required", f"{spec_field.label} is empty.")
                    )
                continue
            try:
                values[spec_field.key] = _parse(spec_field.type, raw, default_region)
            except PhoneError as exc:
                errors.append(RowIssue(number, spec_field.key, f"phone_{exc.code}", str(exc) + "."))
            except ValueError as exc:
                issue_list = errors if spec_field.required else warnings
                suffix = "" if spec_field.required else " The value was left out."
                issue_list.append(
                    RowIssue(number, spec_field.key, "invalid", f"{spec_field.label}: {exc}.{suffix}")
                )

        enquiry_at: datetime | None = values.get("enquiry_date")
        enquiry_date_stated = False
        # The stated date fills only an empty cell: a date that could not be read is not replaced.
        unreadable = any(i.field == "enquiry_date" for i in (*errors, *warnings))
        if enquiry_at is None and stated_enquiry_at is not None and not unreadable:
            enquiry_at, enquiry_date_stated = stated_enquiry_at, True
        if enquiry_at is None:
            # A file without the column is one fact, counted in the report, not a warning per row.
            if spec.campaign_type is CampaignType.PROMOTIONAL and date_column:
                warnings.append(
                    RowIssue(
                        number,
                        "enquiry_date",
                        "no_enquiry_date",
                        "No enquiry date: the contact is added but not called until consent is recorded.",
                    )
                )
        else:
            if enquiry_at > now + FUTURE_TOLERANCE:
                errors.append(RowIssue(number, "enquiry_date", "in_future", "Enquiry date is in the future."))
            elif (
                spec.campaign_type is CampaignType.PROMOTIONAL and now - enquiry_at >= ENQUIRY_CONTACT_PERIOD
            ):
                warnings.append(
                    RowIssue(
                        number,
                        "enquiry_date",
                        "enquiry_older_than_7_days",
                        "Enquiry is over 7 days old; promotional calls need recorded consent.",
                    )
                )

        dob: date | None = None
        dob_field = spec.audience.dob_field
        if dob_field and values.get(dob_field) is not None:
            dob = values[dob_field].date()
            if dob > now.date():
                warnings.append(
                    RowIssue(number, dob_field, "invalid", "Date of birth is in the future; ignored.")
                )
                values[dob_field] = None
                dob = None

        if errors:
            result.rejected.extend(errors)
            continue

        phone: NormalizedPhone = values["phone"]
        if phone.e164 in first_row_for_phone:
            first = first_row_for_phone[phone.e164]
            result.duplicates.append(
                RowIssue(number, "phone", "duplicate_in_file", f"Same number as row {first}; row skipped.")
            )
            continue
        first_row_for_phone[phone.e164] = number

        grade_field = spec.audience.grade_field
        grade = values.get(grade_field) if grade_field else None
        extra_fields = {
            f.key: _json_value(f.type, values[f.key]) for f in spec.contact_fields if f.key not in CORE_FIELDS
        }
        if keep_unmapped:
            extra = {
                h: parse_text(str(v)[:MAX_TEXT])
                for h, v in row.items()
                if h not in mapped_headers and not blank(v)
            }
            if extra:
                extra_fields["unmapped"] = extra

        result.contacts.append(
            CleanContact(
                row=number,
                phone=phone,
                contact_name=values.get("contact_name"),
                enquiry_at=enquiry_at,
                enquiry_source=values.get("enquiry_source"),
                language=values.get("preferred_language"),
                subject_is_minor=infer_subject_minor(
                    dob=dob, grade=grade, default=spec.audience.subject_minor_default, today=now.date()
                ),
                fields=extra_fields,
                whatsapp_opt_in=values.get("whatsapp_opt_in") is True,
                enquiry_date_stated=enquiry_date_stated,
            )
        )
        result.warnings.extend(warnings)

    return result
