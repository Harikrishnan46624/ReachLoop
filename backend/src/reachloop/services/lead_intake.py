"""New enquiries straight from website forms and Meta lead ads, called within minutes.

A lead source belongs to one campaign. A website form posts each enquiry to POST /v1/leads with
the source's token; a Meta lead ads form is read when Meta's webhook announces a lead. Either way
the lead goes through the same import as an uploaded list (one row: number checks, duplicates,
DND, opt-outs, consent from the enquiry itself), so every rule that guards an upload guards it too.

The enquiry is stamped with the time it arrived, so the dialler, which calls the newest enquiries
first, reaches it on its next tick inside calling hours; outside them it is first in line when they
open (the law allows no calls between 21:00 and 09:00). A repeat enquiry from someone already in
the campaign starts them afresh there, unless they asked not to be called.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import secrets
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.meta_leads import LeadFetcher, LeadNotice, MetaLeadError
from reachloop.db.models import Campaign, CampaignContact, Contact, LeadIntake, LeadSource
from reachloop.db.session import Database
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.compliance.rules import IST
from reachloop.domain.imports.mapping import suggest_mapping
from reachloop.domain.phone import PhoneError, normalize_phone
from reachloop.security.crypto import keyed_hash
from reachloop.services.common import Actor, KeyRing, ServiceError, audit, conflict, invalid, not_found
from reachloop.services.contact_imports import ContactImportService

logger = logging.getLogger("reachloop.leads")

TOKEN_PREFIX = "rllead"
SOURCE_CONTEXT = "lead_source.meta_token"
# Meta's standard questions, as the campaign's fields name them.
META_FIELDS = {
    "full_name": "contact_name",
    "first_name": "contact_name",
    "phone_number": "phone",
    "whatsapp_number": "phone",
}


def new_token() -> str:
    return f"{TOKEN_PREFIX}_{secrets.token_urlsafe(32)}"


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class LeadIn(BaseModel):
    """One enquiry, as a website form posts it."""

    model_config = ConfigDict(extra="forbid")

    phone: str = Field(min_length=6, max_length=30)
    name: str | None = Field(
        None, max_length=200, description="The parent or guardian, or the person enquiring"
    )
    student_name: str | None = Field(None, max_length=200)
    # Other answers, by the campaign's field keys or by column-like names ("Course of interest").
    fields: dict[str, str] = Field(default_factory=dict, max_length=30)
    whatsapp_opt_in: bool = Field(False, description="The form's WhatsApp consent box was ticked")
    external_id: str | None = Field(
        None, max_length=100, description="The form's own id: a resend is ignored"
    )


# --- Sources ----------------------------------------------------------------------------------


async def create_source(
    session: AsyncSession,
    keyring: KeyRing,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    campaign_id: uuid.UUID,
    name: str,
    kind: str,
    meta_page_id: str | None,
    meta_form_ids: list[str],
    meta_access_token: str | None,
) -> tuple[LeadSource, str]:
    """A new source and its token, shown once."""
    campaign = await session.get(Campaign, campaign_id)
    if campaign is None:
        raise not_found("Campaign")
    if campaign.status in ("completed", "archived"):
        raise conflict("campaign_closed", "Leads cannot go to a completed or archived campaign.")
    if kind == "meta_lead_ads" and not (meta_page_id and meta_access_token):
        raise invalid(
            "meta_details_missing", "A Meta lead ads source needs the page id and a page access token."
        )
    token = new_token()
    source = LeadSource(
        workspace_id=workspace_id,
        campaign_id=campaign_id,
        name=" ".join(name.split())[:100] or "Website form",
        kind=kind,
        token_prefix=token[:14],
        token_hash=token_hash(token),
        meta_page_id=meta_page_id,
        meta_form_ids=meta_form_ids,
        created_by=actor.ref[:100],
    )
    if meta_access_token:
        cipher = await keyring.cipher(session, workspace_id)
        source.meta_access_token_ciphertext = cipher.encrypt(meta_access_token.encode(), SOURCE_CONTEXT)
    session.add(source)
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "lead_source.created",
        target_type="lead_source",
        target_id=source.id,
        data={"kind": kind, "campaign_id": str(campaign_id)},
    )
    return source, token


async def update_source(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    source_id: uuid.UUID,
    *,
    status: str | None,
    rotate_token: bool,
) -> tuple[LeadSource, str | None]:
    source = await session.get(LeadSource, source_id, with_for_update=True)
    if source is None:
        raise not_found("Lead source")
    token = None
    if status is not None:
        source.status = status
    if rotate_token:
        token = new_token()
        source.token_prefix, source.token_hash = token[:14], token_hash(token)
    audit(
        session,
        workspace_id,
        actor,
        "lead_source.updated",
        target_type="lead_source",
        target_id=source.id,
        data={"status": source.status, "token_rotated": rotate_token},
    )
    return source, token


async def recent_intakes(session: AsyncSession, source_id: uuid.UUID | None, limit: int) -> list[LeadIntake]:
    query = select(LeadIntake).order_by(LeadIntake.received_at.desc()).limit(limit)
    if source_id is not None:
        query = query.where(LeadIntake.source_id == source_id)
    return list(await session.scalars(query))


# --- Intake -----------------------------------------------------------------------------------


def _row(
    spec: CampaignSpec, lead: LeadIn, received_at: datetime
) -> tuple[list[str], list[str], dict[str, str | None]]:
    """The lead as a one-row sheet and its column mapping for the import."""
    keys = {f.key for f in spec.contact_fields}
    values: dict[str, str] = {"phone": lead.phone}
    if lead.name and "contact_name" in keys:
        values["contact_name"] = lead.name
    if "student_name" in keys and (lead.student_name or lead.name):
        # Forms that ask one name (most ad forms) are usually filled in by the student, so the
        # enquirer's name stands in for the student's, which every campaign needs.
        values["student_name"] = lead.student_name or lead.name or ""
    if "enquiry_date" in keys:
        values["enquiry_date"] = received_at.astimezone(IST).isoformat(timespec="seconds")
    if lead.whatsapp_opt_in and "whatsapp_opt_in" in keys:
        values["whatsapp_opt_in"] = "yes"
    extra = {k.strip()[:100]: v.strip()[:500] for k, v in lead.fields.items() if k.strip() and v.strip()}
    mapping: dict[str, str | None] = {key: key for key in values}
    by_key = {k: v for k, v in extra.items() if k in keys and k not in values}
    values.update(by_key)
    mapping.update({k: k for k in by_key})
    # Answers named like columns ("Course of interest") go where an upload's column would.
    loose = {k: v for k, v in extra.items() if k not in keys}
    for key, header in suggest_mapping(
        list(loose), [f for f in spec.contact_fields if f.key not in mapping]
    ).items():
        if header is not None:
            values[header] = loose[header]
            mapping[key] = header
    headers = list(values)
    return headers, [values[h] for h in headers], mapping


class LeadIntakeService:
    def __init__(
        self,
        db: Database,
        keyring: KeyRing,
        imports: ContactImportService,
        *,
        phone_hash_key: bytes,
        default_region: str,
        fetcher: LeadFetcher | None = None,
    ) -> None:
        self._db = db
        self._keyring = keyring
        self._imports = imports
        self._hash_key = phone_hash_key
        self._region = default_region
        self._fetcher = fetcher

    async def aclose(self) -> None:
        close = getattr(self._fetcher, "aclose", None)
        if close is not None:
            await close()

    async def source_for_token(self, token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
        """(source id, workspace id) for an active source's token."""
        if not token.startswith(f"{TOKEN_PREFIX}_") or len(token) > 200:
            return None
        async with self._db.unscoped() as session:
            row = (
                await session.execute(
                    text("SELECT source_id, workspace_id FROM lead_source_by_token(:h)"),
                    {"h": token_hash(token)},
                )
            ).first()
        return (row.source_id, row.workspace_id) if row else None

    async def receive(
        self, workspace_id: uuid.UUID, source_id: uuid.UUID, lead: LeadIn, *, now: datetime
    ) -> LeadIntake:
        """Add the lead to its source's campaign, ready to be called first. A failure is recorded
        as the intake's status, not raised, so the sender is not asked to send it again."""
        async with self._db.tenant(workspace_id) as session:
            source = await session.get(LeadSource, source_id, with_for_update=True)
            if source is None or source.status != "active":
                raise not_found("Lead source")
            if lead.external_id:
                seen = await session.scalar(
                    select(LeadIntake).where(
                        LeadIntake.source_id == source_id, LeadIntake.external_id == lead.external_id
                    )
                )
                if seen is not None:
                    return seen
            intake = LeadIntake(
                workspace_id=workspace_id,
                source_id=source_id,
                external_id=lead.external_id,
                status="accepted",
                received_at=now,
            )
            try:
                async with session.begin_nested():
                    contact_id, import_id = await self._add(session, source, lead, now)
                intake.contact_id, intake.import_id = contact_id, import_id
                if contact_id is None:
                    intake.status, intake.error = (
                        "rejected",
                        "The phone number or another answer is not usable.",
                    )
            except ServiceError as exc:
                intake.status, intake.error = (
                    ("rejected" if exc.status < 500 else "failed"),
                    exc.message[:200],
                )
            source.lead_count += 1
            source.last_lead_at = now
            session.add(intake)
            await session.flush()
            audit(
                session,
                workspace_id,
                Actor("system", f"lead-source:{source_id}", "campaign_manager"),
                "lead.received",
                target_type="lead_source",
                target_id=source_id,
                data={"status": intake.status, "intake_id": str(intake.id)},
            )
            return intake

    async def _add(
        self, session: AsyncSession, source: LeadSource, lead: LeadIn, now: datetime
    ) -> tuple[uuid.UUID | None, uuid.UUID]:
        try:
            phone = normalize_phone(lead.phone, self._region)
        except PhoneError as exc:
            raise invalid("phone_invalid", str(exc)) from exc
        campaign = await session.get(Campaign, source.campaign_id)
        if campaign is None:
            raise not_found("Campaign")
        spec = CampaignSpec.model_validate(campaign.draft_spec)
        headers, values, mapping = _row(spec, lead, now)
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(headers)
        writer.writerow(values)
        actor = Actor("system", f"lead-source:{source.id}", "campaign_manager")
        record, _ = await self._imports.upload(
            session,
            actor,
            source.workspace_id,
            campaign_id=source.campaign_id,
            filename=f"lead-{source.kind}.csv",
            data=out.getvalue().encode(),
        )
        await self._imports.commit(
            session, actor, source.workspace_id, record.id, mapping=mapping, keep_unmapped=True, now=now
        )
        contact = await session.scalar(
            select(Contact).where(Contact.phone_hash == keyed_hash(phone.e164, self._hash_key))
        )
        if contact is None:
            return None, record.id
        link = await session.scalar(
            select(CampaignContact)
            .where(
                CampaignContact.campaign_id == source.campaign_id, CampaignContact.contact_id == contact.id
            )
            .with_for_update()
        )
        if link is not None and link.status in ("pending", "done"):
            # A new enquiry: call them first, afresh, even if an earlier enquiry was worked through.
            link.status, link.next_eligible_at, link.final_outcome = "pending", None, None
            link.attempts, link.tried_bands, link.first_touch_at = 0, [], None
        if contact.enquiry_at is None or contact.enquiry_at < now:
            contact.enquiry_at = now
        return contact.id, record.id

    # --- Meta lead ads ----------------------------------------------------------------------

    async def receive_meta(self, notice: LeadNotice, *, now: datetime) -> list[LeadIntake]:
        """Read an announced Meta lead and take it into every source listening to its page."""
        if self._fetcher is None:
            logger.warning("Meta lead %s announced but no lead fetcher is configured", notice.leadgen_id)
            return []
        async with self._db.unscoped() as session:
            sources = (
                await session.execute(
                    text("SELECT source_id, workspace_id FROM lead_sources_for_meta_page(:p)"),
                    {"p": notice.page_id},
                )
            ).all()
        taken: list[LeadIntake] = []
        for source_id, workspace_id in sources:
            async with self._db.tenant(workspace_id) as session:
                source = await session.get(LeadSource, source_id)
                if source is None or (source.meta_form_ids and notice.form_id not in source.meta_form_ids):
                    continue
                assert source.meta_access_token_ciphertext is not None
                cipher = await self._keyring.cipher(session, workspace_id)
                access_token = cipher.decrypt(source.meta_access_token_ciphertext, SOURCE_CONTEXT).decode()
            try:
                answers = await self._fetcher.fetch(notice.leadgen_id, access_token)
            except MetaLeadError as exc:
                logger.error("could not read Meta lead %s: %s", notice.leadgen_id, exc)
                continue
            lead = meta_lead(answers, notice.leadgen_id)
            if lead is None:
                continue
            taken.append(await self.receive(workspace_id, source_id, lead, now=now))
        return taken


def meta_lead(answers: dict[str, str], leadgen_id: str) -> LeadIn | None:
    """A Meta lead's answers as an enquiry; None without a phone number."""
    phone = answers.get("phone_number") or answers.get("whatsapp_number")
    if not phone:
        return None
    name = answers.get("full_name") or " ".join(
        part for part in (answers.get("first_name"), answers.get("last_name")) if part
    )
    rest: dict[str, Any] = {
        k: v for k, v in answers.items() if k not in META_FIELDS and k not in ("last_name", "email")
    }
    opt_in = str(rest.pop("whatsapp_opt_in", "")).strip().casefold() in ("yes", "true", "1", "y")
    return LeadIn(
        phone=phone[:30],
        name=(name or None) and name[:200],
        student_name=(rest.pop("student_name", None) or None),
        fields={k.replace("_", " ")[:100]: str(v)[:500] for k, v in list(rest.items())[:30]},
        whatsapp_opt_in=opt_in,
        external_id=f"meta:{leadgen_id}"[:100],
    )
