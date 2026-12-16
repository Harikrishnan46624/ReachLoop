"""From a booked visit to an admission: attendance, admission stages, the admissions upload.

Attendance
    A booking is marked attended or no_show once its slot has started; a cancelled booking cannot
    be. Marking no_show plans the campaign's "visit_no_show" playbook (a message offering a new time,
    then a call unless the family answers); changing it to attended skips what is still waiting.

Admission stages
    applied, fee_paid, joined (shown as "Enrolled") or lost, each with the date it happened. Records
    are append-only: a mistake is voided. The contact's current stage is the latest live record. The
    same stage on the same date is recorded once, so an upload can be sent again safely.

Attribution (rule "v1")
    The campaign credited with a stage is the campaign of the family's latest visit booking (booked
    or attended) made before the end of the stage's day; else the campaign of their latest answered
    call or WhatsApp message in the 90 days before; else none.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    ADMISSION_STAGES,
    LOST_REASONS,
    AdmissionRecord,
    CallAttempt,
    Campaign,
    CampaignVersion,
    Contact,
    ConversationTurn,
    JourneyJob,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.campaigns.spec import SystemTrigger
from reachloop.domain.compliance.rules import IST
from reachloop.domain.imports.mapping import normalize_header
from reachloop.domain.imports.reader import ImportFileError, read_sheet
from reachloop.domain.imports.values import blank, parse_datetime, parse_text
from reachloop.domain.phone import PhoneError, normalize_phone
from reachloop.security.crypto import keyed_hash
from reachloop.services.calls import load_spec
from reachloop.services.common import Actor, ServiceError, audit, conflict, invalid, not_found
from reachloop.services.followup_plans import enqueue_playbook
from reachloop.services.lead_scores import rescore

ATTRIBUTION_RULE = "v1"
ATTRIBUTION_WINDOW = timedelta(days=90)
# A booking whose slot ended this long ago with no mark is listed as needing one.
MARK_WITHIN = timedelta(hours=24)
# Statuses of a visit that was booked and not cancelled: still booked, or since marked.
HELD = ("booked", "attended", "no_show")
STAGE_ORDER = {stage: rank for rank, stage in enumerate(ADMISSION_STAGES)}
MAX_IMPORT_ISSUES = 200


def today(now: datetime) -> date:
    return now.astimezone(IST).date()


# --- Attendance -----------------------------------------------------------------------------


async def mark_attendance(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    booking_id: uuid.UUID,
    *,
    status: str,
    via: str,
    now: datetime,
    actual_visitors: int | None = None,
) -> VisitBooking:
    if status not in ("attended", "no_show"):
        raise invalid("status_invalid", "Mark a visit as attended or no_show.")
    booking = await session.scalar(
        select(VisitBooking).where(VisitBooking.id == booking_id).with_for_update()
    )
    if booking is None:
        raise not_found("Visit booking")
    if booking.status == "cancelled":
        raise conflict("visit_cancelled", "This visit was cancelled, so it cannot be marked.")
    slot = await session.get(VisitSlot, booking.slot_id)
    assert slot is not None
    if slot.starts_at > now:
        raise conflict("visit_not_started", "A visit can be marked once its time has come.")
    previous = booking.status
    if previous == status and (actual_visitors is None or actual_visitors == booking.actual_visitors):
        return booking
    booking.status = status
    booking.attendance_marked_at, booking.attendance_marked_by, booking.attendance_marked_via = (
        now,
        actor.ref[:100],
        via,
    )
    booking.actual_visitors = actual_visitors if status == "attended" else 0
    audit(
        session,
        workspace_id,
        actor,
        "visit.attendance_marked",
        target_type="visit_booking",
        target_id=booking.id,
        data={"from": previous, "to": status, "via": via},
    )
    if status == "no_show":
        await _plan_no_show(session, booking, now)
    elif previous == "no_show":
        await _skip_no_show_steps(session, booking.id, now)
    await session.flush()
    await rescore(session, workspace_id, booking.contact_id, now)
    return booking


async def mark_unmarked(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    slot_id: uuid.UUID,
    *,
    status: str,
    now: datetime,
) -> int:
    """Mark every still-unmarked booking of a slot that has started; returns how many."""
    slot = await session.get(VisitSlot, slot_id)
    if slot is None:
        raise not_found("Visit slot")
    if slot.starts_at > now:
        raise conflict("visit_not_started", "A visit can be marked once its time has come.")
    ids = list(
        await session.scalars(
            select(VisitBooking.id).where(VisitBooking.slot_id == slot_id, VisitBooking.status == "booked")
        )
    )
    for booking_id in ids:
        await mark_attendance(session, actor, workspace_id, booking_id, status=status, via="console", now=now)
    return len(ids)


async def _version_for(session: AsyncSession, booking: VisitBooking) -> uuid.UUID | None:
    """The campaign version a booking was made under: its call's, else the campaign's current one."""
    if booking.call_attempt_id is not None:
        attempt = await session.get(CallAttempt, booking.call_attempt_id)
        if attempt is not None:
            return attempt.campaign_version_id
    if booking.campaign_id is None:
        return None
    return await session.scalar(
        select(CampaignVersion.id)
        .join(Campaign, Campaign.id == CampaignVersion.campaign_id)
        .where(Campaign.id == booking.campaign_id, CampaignVersion.version == Campaign.current_version)
    )


async def _plan_no_show(session: AsyncSession, booking: VisitBooking, now: datetime) -> None:
    version_id = await _version_for(session, booking)
    if version_id is None or booking.campaign_id is None:
        return
    _, spec = await load_spec(session, version_id)
    await enqueue_playbook(
        session,
        workspace_id=booking.workspace_id,
        contact_id=booking.contact_id,
        campaign_id=booking.campaign_id,
        campaign_version_id=version_id,
        spec=spec,
        outcome=SystemTrigger.VISIT_NO_SHOW.value,
        sub_label=None,
        fields={},
        recorded_at=now,
        source_key=f"no_show:{booking.id}",
        call_attempt_id=booking.call_attempt_id,
    )


async def _skip_no_show_steps(session: AsyncSession, booking_id: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(JourneyJob)
        .where(
            JourneyJob.idempotency_key.startswith(f"playbook:no_show:{booking_id}:"),
            JourneyJob.status == "scheduled",
        )
        .values(status="skipped", result={"skipped": "visit_attended"}, finished_at=now)
    )


async def list_bookings(
    session: AsyncSession,
    *,
    campaign_id: uuid.UUID | None,
    unmarked: bool,
    now: datetime,
    limit: int,
) -> list[tuple[VisitBooking, VisitSlot, Contact]]:
    query = (
        select(VisitBooking, VisitSlot, Contact)
        .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
        .join(Contact, Contact.id == VisitBooking.contact_id)
    )
    if campaign_id is not None:
        query = query.where(VisitBooking.campaign_id == campaign_id)
    if unmarked:
        query = query.where(VisitBooking.status == "booked", VisitSlot.ends_at < now - MARK_WITHIN)
    rows = await session.execute(query.order_by(VisitSlot.starts_at.desc()).limit(limit))
    return [tuple(r) for r in rows.all()]  # type: ignore[misc]


async def unmarked_count(session: AsyncSession, now: datetime) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(VisitBooking)
            .join(VisitSlot, VisitSlot.id == VisitBooking.slot_id)
            .where(VisitBooking.status == "booked", VisitSlot.ends_at < now - MARK_WITHIN)
        )
        or 0
    )


# --- Admission stages -----------------------------------------------------------------------


async def attribute(session: AsyncSession, contact_id: uuid.UUID, occurred_on: date) -> uuid.UUID | None:
    """The campaign credited with a stage reached on `occurred_on` (rule v1, module docstring)."""
    day_end = datetime.combine(occurred_on + timedelta(days=1), time.min, IST)
    visit_campaign = await session.scalar(
        select(VisitBooking.campaign_id)
        .where(
            VisitBooking.contact_id == contact_id,
            VisitBooking.campaign_id.is_not(None),
            VisitBooking.status.in_(("booked", "attended")),
            VisitBooking.created_at < day_end,
        )
        .order_by(VisitBooking.created_at.desc())
        .limit(1)
    )
    if visit_campaign is not None:
        return visit_campaign
    since = day_end - ATTRIBUTION_WINDOW
    call = (
        await session.execute(
            select(CallAttempt.campaign_id, CallAttempt.answered_at)
            .where(
                CallAttempt.contact_id == contact_id,
                CallAttempt.answered_at >= since,
                CallAttempt.answered_at < day_end,
                CallAttempt.system_outcome.not_in(("voicemail", "no_answer", "busy")),
            )
            .order_by(CallAttempt.answered_at.desc())
            .limit(1)
        )
    ).first()
    chat = (
        await session.execute(
            select(ConversationTurn.campaign_id, ConversationTurn.at)
            .where(
                ConversationTurn.contact_id == contact_id,
                ConversationTurn.campaign_id.is_not(None),
                ConversationTurn.speaker == "person",
                ConversationTurn.at >= since,
                ConversationTurn.at < day_end,
            )
            .order_by(ConversationTurn.at.desc())
            .limit(1)
        )
    ).first()
    found = [row for row in (call, chat) if row is not None]
    if not found:
        return None
    # A call's campaign must still exist to be credited; a chat's campaign id is not a foreign key.
    for campaign_id, _ in sorted(found, key=lambda row: row[1], reverse=True):
        if await session.get(Campaign, campaign_id) is not None:
            return campaign_id
    return None


async def refresh_stage(session: AsyncSession, contact: Contact) -> None:
    """Set the contact's current stage from its latest live record."""
    rank = case(STAGE_ORDER, value=AdmissionRecord.stage, else_=0)
    latest = (
        await session.execute(
            select(AdmissionRecord.stage, AdmissionRecord.occurred_on)
            .where(AdmissionRecord.contact_id == contact.id, AdmissionRecord.voided_at.is_(None))
            .order_by(AdmissionRecord.occurred_on.desc(), AdmissionRecord.created_at.desc(), rank.desc())
            .limit(1)
        )
    ).first()
    contact.admission_stage, contact.admission_stage_on = (latest[0], latest[1]) if latest else (None, None)


async def record_stage(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    *,
    stage: str,
    occurred_on: date,
    via: str,
    now: datetime,
    lost_reason: str | None = None,
    external_ref: str | None = None,
) -> tuple[AdmissionRecord, bool]:
    """Record a stage; returns the record and whether it is new."""
    if stage not in ADMISSION_STAGES:
        raise invalid("stage_invalid", f"Stage must be one of {', '.join(ADMISSION_STAGES)}.")
    if stage == "lost":
        if lost_reason not in LOST_REASONS:
            raise invalid("lost_reason_required", "Say why the family was lost.")
    else:
        lost_reason = None
    if occurred_on > today(now) + timedelta(days=1):
        raise invalid("date_in_future", "The date is in the future.")
    contact = await session.get(Contact, contact_id, with_for_update=True)
    if contact is None:
        raise not_found("Contact")
    existing = await session.scalar(
        select(AdmissionRecord).where(
            AdmissionRecord.contact_id == contact_id,
            AdmissionRecord.stage == stage,
            AdmissionRecord.occurred_on == occurred_on,
            AdmissionRecord.voided_at.is_(None),
        )
    )
    if existing is not None:
        return existing, False
    record = AdmissionRecord(
        workspace_id=workspace_id,
        contact_id=contact_id,
        stage=stage,
        lost_reason=lost_reason,
        occurred_on=occurred_on,
        source=via,
        recorded_by=actor.ref[:100],
        external_ref=(external_ref or "").strip()[:100] or None,
        attributed_campaign_id=await attribute(session, contact_id, occurred_on),
        attribution_rule=ATTRIBUTION_RULE,
    )
    session.add(record)
    await session.flush()
    await refresh_stage(session, contact)
    audit(
        session,
        workspace_id,
        actor,
        "admission.recorded",
        target_type="contact",
        target_id=contact_id,
        data={
            "stage": stage,
            "occurred_on": occurred_on.isoformat(),
            "via": via,
            "record_id": str(record.id),
        },
    )
    await rescore(session, workspace_id, contact_id, now)
    return record, True


async def void_record(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, record_id: uuid.UUID, *, now: datetime
) -> AdmissionRecord:
    record = await session.scalar(
        select(AdmissionRecord).where(AdmissionRecord.id == record_id).with_for_update()
    )
    if record is None:
        raise not_found("Admission record")
    if record.voided_at is None:
        record.voided_at, record.voided_by = now, actor.ref[:100]
        contact = await session.get(Contact, record.contact_id, with_for_update=True)
        assert contact is not None
        await session.flush()
        await refresh_stage(session, contact)
        audit(
            session,
            workspace_id,
            actor,
            "admission.voided",
            target_type="contact",
            target_id=record.contact_id,
            data={"record_id": str(record.id), "stage": record.stage},
        )
        await rescore(session, workspace_id, record.contact_id, now)
    return record


async def records_for(session: AsyncSession, contact_id: uuid.UUID) -> list[AdmissionRecord]:
    return list(
        await session.scalars(
            select(AdmissionRecord)
            .where(AdmissionRecord.contact_id == contact_id)
            .order_by(AdmissionRecord.occurred_on.desc(), AdmissionRecord.created_at.desc())
        )
    )


# --- The admissions upload ------------------------------------------------------------------

_COLUMNS = {
    "phone": (
        "phone",
        "mobile",
        "mobile number",
        "mobile no",
        "phone number",
        "phone no",
        "contact number",
        "contact no",
        "whatsapp",
        "whatsapp number",
        "parent mobile",
        "student mobile",
    ),
    "stage": ("stage", "status", "admission status", "admission stage", "result"),
    "date": ("date", "stage date", "status date", "on", "date of admission", "admission date", "updated on"),
    "application_no": (
        "application no",
        "application number",
        "application id",
        "app no",
        "reference",
        "ref",
        "external ref",
        "enrolment no",
        "enrollment no",
        "admission no",
    ),
    "lost_reason": ("lost reason", "reason", "reason lost", "remarks", "why lost"),
}
_STAGES = {
    "applied": ("applied", "application", "application submitted", "applicant", "app submitted"),
    "fee_paid": (
        "fee paid",
        "fees paid",
        "paid",
        "fee received",
        "admission confirmed",
        "seat confirmed",
        "confirmed",
        "booked seat",
    ),
    "joined": ("joined", "enrolled", "enrolment", "enrollment", "enroled", "started", "reported"),
    "lost": (
        "lost",
        "dropped",
        "withdrawn",
        "withdrew",
        "not joining",
        "cancelled",
        "canceled",
        "declined",
        "not interested",
    ),
}
_LOST_WORDS = (
    ("chose_other_institution", ("other", "another", "competitor", "elsewhere", "joined")),
    ("fees", ("fee", "cost", "afford", "expensive", "price")),
    ("distance", ("far", "distance", "transport", "travel", "bus", "hostel")),
    ("course_unavailable", ("course", "stream", "branch", "subject")),
    ("not_eligible", ("eligib", "marks", "cut", "age")),
    ("no_response", ("no response", "not respond", "unreachable", "not reachable", "no answer")),
)


def stage_of(text: str) -> str | None:
    words = normalize_header(text)
    for stage, spellings in _STAGES.items():
        if words in spellings or words == stage.replace("_", " "):
            return stage
    return None


def lost_reason_of(text: str) -> str:
    words = normalize_header(text)
    if words.replace(" ", "_") in LOST_REASONS:
        return words.replace(" ", "_")
    for reason, keys in _LOST_WORDS:
        if any(k in words for k in keys):
            return reason
    return "other"


@dataclass
class ImportReport:
    rows: int = 0
    recorded: int = 0
    already_recorded: int = 0
    unmatched: int = 0
    invalid: int = 0
    issues: list[dict[str, Any]] = field(default_factory=list)

    def issue(self, row: int, code: str, message: str) -> None:
        if len(self.issues) < MAX_IMPORT_ISSUES:
            self.issues.append({"row": row, "code": code, "message": message})


def _columns(headers: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for header in headers:
        key = normalize_header(header)
        for name, spellings in _COLUMNS.items():
            if name not in found and (key in spellings or key == name.replace("_", " ")):
                found[name] = header
    return found


async def import_admissions(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    filename: str,
    data: bytes,
    phone_hash_key: bytes,
    default_region: str,
    max_rows: int,
    max_bytes: int,
    now: datetime,
) -> ImportReport:
    """Record admission stages from a spreadsheet: one row per family and stage.

    Rows are matched to contacts by phone number; a row matching no contact is reported, never made
    into a new contact. The file itself is not kept.
    """
    if len(data) > max_bytes:
        raise ServiceError("file_too_large", f"The file is larger than {max_bytes // 2**20} MB.", status=413)
    try:
        sheet = await asyncio.to_thread(read_sheet, data, filename, max_rows=max_rows)
    except ImportFileError as exc:
        raise invalid(f"file_{exc.code}", str(exc)) from exc
    columns = _columns(sheet.headers)
    missing = [name for name in ("phone", "stage", "date") if name not in columns]
    if missing:
        raise invalid(
            "columns_missing",
            "The file needs phone, stage and date columns.",
            [f"no {name} column" for name in missing],
        )
    report = ImportReport(rows=len(sheet.rows))
    parsed: list[tuple[int, bytes, str, date, str | None, str | None]] = []
    for number, row in zip(sheet.row_numbers, sheet.rows, strict=True):
        try:
            phone = normalize_phone(row.get(columns["phone"]), default_region)
        except PhoneError as exc:
            report.invalid += 1
            report.issue(number, "phone_invalid", str(exc))
            continue
        stage_text = parse_text(row.get(columns["stage"])) if not blank(row.get(columns["stage"])) else ""
        stage = stage_of(stage_text)
        if stage is None:
            report.invalid += 1
            report.issue(
                number,
                "stage_unknown",
                f"Unknown stage {stage_text[:40]!r}: use Applied, Fee paid, Enrolled or Lost.",
            )
            continue
        try:
            when = parse_datetime(row.get(columns["date"]), IST).date()
        except (ValueError, TypeError):
            report.invalid += 1
            report.issue(number, "date_invalid", "The date is missing or not a date.")
            continue
        ref = columns.get("application_no")
        reason_column = columns.get("lost_reason")
        reason = None
        if stage == "lost":
            raw = row.get(reason_column) if reason_column else None
            reason = lost_reason_of(parse_text(raw)) if not blank(raw) else "other"
        parsed.append(
            (
                number,
                keyed_hash(phone.e164, phone_hash_key),
                stage,
                when,
                reason,
                parse_text(row.get(ref)) if ref and not blank(row.get(ref)) else None,
            )
        )
    contacts: dict[bytes, uuid.UUID] = {}
    hashes = list({p[1] for p in parsed})
    for start in range(0, len(hashes), 500):
        rows = await session.execute(
            select(Contact.phone_hash, Contact.id).where(Contact.phone_hash.in_(hashes[start : start + 500]))
        )
        contacts.update({h: cid for h, cid in rows.all()})
    for number, phone_hash, stage, when, reason, ref in parsed:
        contact_id = contacts.get(phone_hash)
        if contact_id is None:
            report.unmatched += 1
            report.issue(number, "no_contact", "No contact has this phone number.")
            continue
        try:
            _, created = await record_stage(
                session,
                actor,
                workspace_id,
                contact_id,
                stage=stage,
                occurred_on=when,
                via="import",
                now=now,
                lost_reason=reason,
                external_ref=ref,
            )
        except ServiceError as exc:
            report.invalid += 1
            report.issue(number, exc.code, exc.message)
            continue
        if created:
            report.recorded += 1
        else:
            report.already_recorded += 1
    audit(
        session,
        workspace_id,
        actor,
        "admission_import.committed",
        target_type="workspace",
        target_id=workspace_id,
        data={k: v for k, v in report.__dict__.items() if k != "issues"},
    )
    return report


def neutralise(value: str) -> str:
    """A cell a spreadsheet would run as a formula, made inert."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value
