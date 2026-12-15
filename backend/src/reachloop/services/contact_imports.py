"""Upload a contact list, then commit it with a confirmed column mapping.

Upload stores the file encrypted and suggests a mapping. Commit re-reads the stored file,
cleans every row, de-duplicates against the workspace, skips opted-out numbers, records the
DND status and the enquiry as consent proof, and adds the contacts to the campaign.

A row without an enquiry date takes the date the uploader stated for the file, if any; the
consent proof says so. A row with neither is added without enquiry proof, so a promotional
campaign does not call it until consent is recorded.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections import Counter
from datetime import date, datetime, time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.config import Settings
from reachloop.db.models import Campaign, CampaignContact, ConsentRecord, Contact, ContactImport, OptOut
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.compliance.rules import ENQUIRY_CONTACT_PERIOD, IST, Sector, dnd_blocks
from reachloop.domain.imports.mapping import suggest_mapping, validate_mapping
from reachloop.domain.imports.reader import ImportFileError, extension_of, read_sheet
from reachloop.domain.imports.rows import FUTURE_TOLERANCE, CleanContact, RowIssue, clean_rows
from reachloop.security.crypto import keyed_hash
from reachloop.services.common import (
    Actor,
    KeyRing,
    ServiceError,
    audit,
    conflict,
    invalid,
    not_found,
    object_context,
)
from reachloop.services.workspaces import DndRegistry, chunked
from reachloop.storage.objects import ObjectStore

MAX_REPORTED_ISSUES = 500
MAX_LISTED_IMPORTS = 200


class ContactImportService:
    def __init__(self, settings: Settings, keyring: KeyRing, store: ObjectStore, dnd: DndRegistry) -> None:
        self._settings = settings
        self._keyring = keyring
        self._store = store
        self._dnd = dnd

    async def _campaign(self, session: AsyncSession, campaign_id: uuid.UUID) -> tuple[Campaign, CampaignSpec]:
        campaign = await session.get(Campaign, campaign_id)
        if campaign is None:
            raise not_found("Campaign")
        if campaign.status in ("completed", "archived"):
            raise conflict("campaign_closed", "Contacts cannot be added to a completed or archived campaign.")
        return campaign, CampaignSpec.model_validate(campaign.draft_spec)

    async def _read(self, data: bytes, filename: str):
        try:
            return await asyncio.to_thread(
                read_sheet, data, filename, max_rows=self._settings.max_import_rows
            )
        except ImportFileError as exc:
            raise invalid(f"file_{exc.code}", str(exc)) from exc

    # --- Upload ------------------------------------------------------------------------------

    async def upload(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        *,
        campaign_id: uuid.UUID,
        filename: str,
        data: bytes,
    ) -> tuple[ContactImport, CampaignSpec]:
        limit = self._settings.max_upload_bytes
        if len(data) > limit:
            raise ServiceError("file_too_large", f"The file is larger than {limit // 2**20} MB.", status=413)
        _, spec = await self._campaign(session, campaign_id)
        sheet = await self._read(data, filename)

        import_id = uuid.uuid4()
        key = f"{workspace_id}/imports/{import_id}/source{extension_of(filename)}"
        cipher = await self._keyring.cipher(session, workspace_id)
        await self._store.put(key, cipher.encrypt(data, object_context(key)))

        record = ContactImport(
            id=import_id,
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            filename=filename[:255],
            object_key=key,
            file_sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            headers=sheet.headers,
            row_count=len(sheet.rows),
            suggested_mapping=suggest_mapping(sheet.headers, spec.contact_fields),
            created_by=actor.ref,
        )
        session.add(record)
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "contact_import.uploaded",
            target_type="contact_import",
            target_id=import_id,
            data={"campaign_id": str(campaign_id), "rows": record.row_count},
        )
        return record, spec

    async def get(self, session: AsyncSession, import_id: uuid.UUID) -> ContactImport:
        record = await session.get(ContactImport, import_id)
        if record is None:
            raise not_found("Contact import")
        return record

    async def for_campaign(
        self, session: AsyncSession, campaign_id: uuid.UUID
    ) -> tuple[int, list[ContactImport]]:
        """The campaign's contact count and its uploads, newest first.

        Each upload adds to the campaign, so a list built over several days, from several
        sources, is several uploads into one campaign.
        """
        if await session.get(Campaign, campaign_id) is None:
            raise not_found("Campaign")
        total = await session.scalar(
            select(func.count())
            .select_from(CampaignContact)
            .where(CampaignContact.campaign_id == campaign_id)
        )
        records = await session.scalars(
            select(ContactImport)
            .where(ContactImport.campaign_id == campaign_id)
            .order_by(ContactImport.created_at.desc())
            .limit(MAX_LISTED_IMPORTS)
        )
        return int(total or 0), list(records)

    # --- Commit ------------------------------------------------------------------------------

    async def commit(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        import_id: uuid.UUID,
        *,
        mapping: dict[str, str | None],
        keep_unmapped: bool,
        now: datetime,
        stated_enquiry_date: date | None = None,
    ) -> ContactImport:
        """`stated_enquiry_date`: the uploader's enquiry date for rows that have none."""
        stated = stated_enquiry_date.isoformat() if stated_enquiry_date else None
        record = await session.scalar(
            select(ContactImport).where(ContactImport.id == import_id).with_for_update()
        )
        if record is None:
            raise not_found("Contact import")
        if record.status == "committed":
            # A retried request with the same body gets the same answer.
            if (
                record.mapping == mapping
                and record.keep_unmapped == keep_unmapped
                and (record.report or {}).get("stated_enquiry_date") == stated
            ):
                return record
            raise conflict(
                "import_already_committed", "This import was already committed with another mapping."
            )

        campaign, spec = await self._campaign(session, record.campaign_id)
        problems = validate_mapping(mapping, record.headers, spec.contact_fields)
        if problems:
            raise invalid("mapping_invalid", "The column mapping is not usable.", problems)
        stated_at = None
        if stated_enquiry_date is not None:
            stated_at = datetime.combine(stated_enquiry_date, time.min, tzinfo=IST)
            if stated_at > now + FUTURE_TOLERANCE:
                raise invalid(
                    "enquiry_date_in_future", "The enquiry date for rows without one is in the future."
                )

        cipher = await self._keyring.cipher(session, workspace_id)
        data = cipher.decrypt(await self._store.get(record.object_key), object_context(record.object_key))
        sheet = await self._read(data, record.filename)
        result = clean_rows(
            sheet,
            mapping,
            spec,
            now=now,
            default_region=self._settings.default_phone_region,
            keep_unmapped=keep_unmapped,
            stated_enquiry_at=stated_at,
        )

        counts = await self._store_contacts(
            session, workspace_id, campaign, spec, record, result.contacts, now
        )
        rejected_rows = {issue.row for issue in result.rejected}
        issues = (
            [_issue(i, "error") for i in result.rejected]
            + [_issue(i, "duplicate") for i in result.duplicates]
            + [_issue(i, "warning") for i in result.warnings]
        )
        issues.sort(key=lambda i: (i["row"], i["severity"]))
        warning_codes = Counter(i.code for i in result.warnings)
        record.report = {
            "rows": len(sheet.rows),
            "rejected": len(rejected_rows),
            "duplicates_in_file": len(result.duplicates),
            **counts,
            "enquiries_older_than_7_days": warning_codes.get("enquiry_older_than_7_days", 0),
            "stated_enquiry_date": stated,
            "issues": issues[:MAX_REPORTED_ISSUES],
            "issues_truncated": len(issues) > MAX_REPORTED_ISSUES,
        }
        record.mapping = mapping
        record.keep_unmapped = keep_unmapped
        record.status = "committed"
        record.committed_at = now
        audit(
            session,
            workspace_id,
            actor,
            "contact_import.committed",
            target_type="contact_import",
            target_id=import_id,
            data={k: v for k, v in record.report.items() if k not in ("issues",)},
        )
        return record

    async def _store_contacts(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        campaign: Campaign,
        spec: CampaignSpec,
        record: ContactImport,
        contacts: list[CleanContact],
        now: datetime,
    ) -> dict[str, int]:
        hash_key = self._settings.phone_hash_key_bytes
        hashes = {c.phone.e164: keyed_hash(c.phone.e164, hash_key) for c in contacts}
        all_hashes = list(hashes.values())

        existing: dict[bytes, Contact] = {}
        opted_out: set[bytes] = set()
        for batch in chunked(all_hashes):
            existing.update(
                {
                    c.phone_hash: c
                    for c in await session.scalars(select(Contact).where(Contact.phone_hash.in_(batch)))
                }
            )
            opted_out.update(
                await session.scalars(
                    select(OptOut.phone_hash).where(
                        OptOut.phone_hash.in_(batch), OptOut.reversed_at.is_(None)
                    )
                )
            )
        dnd = await self._dnd.lookup(session, all_hashes)

        in_campaign: set[uuid.UUID] = set()
        for batch in chunked([c.id for c in existing.values()]):
            in_campaign.update(
                await session.scalars(
                    select(CampaignContact.contact_id).where(
                        CampaignContact.campaign_id == campaign.id, CampaignContact.contact_id.in_(batch)
                    )
                )
            )

        cipher = await self._keyring.cipher(session, workspace_id)
        counts = Counter[str]()
        sector = Sector(spec.sector)
        accepted: list[tuple[CleanContact, Contact, bool]] = []
        for clean in contacts:
            phone_hash = hashes[clean.phone.e164]
            if phone_hash in opted_out:
                counts["skipped_opted_out"] += 1
                continue
            categories = dnd[phone_hash]
            if dnd_blocks(categories, sector):
                counts["dnd_registered"] += 1
            if clean.subject_is_minor:
                counts["minors"] += 1

            if clean.enquiry_at is None:
                counts["no_enquiry_date"] += 1
            elif clean.enquiry_date_stated:
                counts["enquiry_date_stated"] += 1

            contact = existing.get(phone_hash)
            fresh_enquiry = clean.enquiry_at is not None
            if contact is None:
                contact = Contact(
                    id=uuid.uuid4(),
                    workspace_id=workspace_id,
                    phone_ciphertext=cipher.encrypt_text(clean.phone.e164, "contact.phone"),
                    phone_hash=phone_hash,
                    phone_last4=clean.phone.last4,
                    name=clean.contact_name,
                    language=clean.language.value if clean.language else None,
                    subject_is_minor=clean.subject_is_minor,
                    enquiry_at=clean.enquiry_at,
                    enquiry_source=clean.enquiry_source,
                    fields=clean.fields,
                )
                session.add(contact)
                existing[phone_hash] = contact
                counts["created"] += 1
            elif clean.enquiry_at is not None and (
                contact.enquiry_at is None or clean.enquiry_at > contact.enquiry_at
            ):
                # A newer enquiry is new proof, and its details replace the old ones; a name
                # missing from it does not erase a name already known.
                contact.name = clean.contact_name or contact.name
                contact.language = clean.language.value if clean.language else contact.language
                contact.subject_is_minor = clean.subject_is_minor
                contact.enquiry_at = clean.enquiry_at
                contact.enquiry_source = clean.enquiry_source
                contact.fields = clean.fields
                counts["refreshed"] += 1
            else:
                fresh_enquiry = False
                if contact.name is None and clean.contact_name:
                    # Not new proof, but the name the agent greets the person by.
                    contact.name = clean.contact_name
                counts["unchanged"] += 1
            contact.dnd_categories = categories
            contact.dnd_checked_at = now
            accepted.append((clean, contact, fresh_enquiry))

        # Contacts first: the rows below reference them, and without ORM relationships the
        # unit of work does not order the inserts by foreign key.
        await session.flush()

        for clean, contact, fresh_enquiry in accepted:
            if fresh_enquiry:
                assert clean.enquiry_at is not None
                # A date the uploader stated for the file, not one read from the row, says so.
                stated = ":enquiry_date_stated_at_import" if clean.enquiry_date_stated else ""
                session.add(
                    ConsentRecord(
                        workspace_id=workspace_id,
                        contact_id=contact.id,
                        channel="voice",
                        basis="enquiry",
                        source=(clean.enquiry_source or "contact import")[:200],
                        captured_at=clean.enquiry_at,
                        proof_ref=f"contact_import:{record.id}:row:{clean.row}{stated}",
                        expires_at=clean.enquiry_at + ENQUIRY_CONTACT_PERIOD,
                    )
                )
            if clean.whatsapp_opt_in:
                session.add(
                    ConsentRecord(
                        workspace_id=workspace_id,
                        contact_id=contact.id,
                        channel="whatsapp",
                        basis="explicit_consent",
                        source=(clean.enquiry_source or "contact import")[:200],
                        captured_at=clean.enquiry_at or now,
                        proof_ref=f"contact_import:{record.id}:row:{clean.row}:whatsapp_opt_in",
                    )
                )
                counts["whatsapp_opt_ins"] += 1
            if contact.id in in_campaign:
                counts["already_in_campaign"] += 1
            else:
                session.add(
                    CampaignContact(
                        workspace_id=workspace_id,
                        campaign_id=campaign.id,
                        contact_id=contact.id,
                        import_id=record.id,
                    )
                )
                in_campaign.add(contact.id)
                counts["added_to_campaign"] += 1
        await session.flush()
        keys = (
            "created",
            "refreshed",
            "unchanged",
            "added_to_campaign",
            "already_in_campaign",
            "skipped_opted_out",
            "dnd_registered",
            "minors",
            "whatsapp_opt_ins",
            "no_enquiry_date",
            "enquiry_date_stated",
        )
        return {key: counts.get(key, 0) for key in keys}


def _issue(issue: RowIssue, severity: str) -> dict[str, Any]:
    return {
        "row": issue.row,
        "field": issue.field,
        "code": issue.code,
        "message": issue.message,
        "severity": severity,
    }
