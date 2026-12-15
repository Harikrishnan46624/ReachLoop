"""Archived copies of a campaign that calls run on outside the dialler: test calls and inbound lines.

A copy is named "<prefix><campaign name>", is archived so the dialler never dials it, and holds a
version for each draft it was made from. The real campaign's versions, contacts and results stay
untouched. The contacts on a copy are the people its calls reached: team phones for a test call,
callers for an inbound line.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import Campaign, CampaignContact, CampaignVersion, Contact
from reachloop.services.campaigns import spec_digest
from reachloop.services.common import Actor, KeyRing


async def archived_copy(session: AsyncSession, source: Campaign, prefix: str) -> Campaign:
    """The copy of `source` named with `prefix`, made the first time it is asked for."""
    name = (prefix + source.name)[:200]
    copy = await session.scalar(
        select(Campaign)
        .where(
            Campaign.name == name,
            Campaign.template_key == source.template_key,
            Campaign.status == "archived",
        )
        .with_for_update()
    )
    if copy is None:
        copy = Campaign(
            id=uuid.uuid4(),
            workspace_id=source.workspace_id,
            name=name,
            campaign_type=source.campaign_type,
            template_key=source.template_key,
            template_version=source.template_version,
            status="archived",  # never edited, never dialled
            draft_spec=source.draft_spec,
            draft_revision=1,
        )
        session.add(copy)
        await session.flush()
    return copy


async def snapshot_version(
    session: AsyncSession, copy: Campaign, source: Campaign, spec_json: dict, actor: Actor
) -> int:
    """The copy's version holding `spec_json`, made current; a new version when the spec changed."""
    digest = spec_digest(spec_json)
    latest = await session.scalar(
        select(CampaignVersion)
        .where(CampaignVersion.campaign_id == copy.id)
        .order_by(CampaignVersion.version.desc())
        .limit(1)
    )
    if latest is not None and latest.spec_sha256 == digest:
        copy.current_version = latest.version
        return latest.version
    number = (latest.version if latest else 0) + 1
    session.add(
        CampaignVersion(
            workspace_id=copy.workspace_id,
            campaign_id=copy.id,
            version=number,
            spec=spec_json,
            spec_sha256=digest,
            template_key=source.template_key,
            template_version=source.template_version,
            published_by=actor.ref,
        )
    )
    copy.current_version = number
    copy.draft_spec = spec_json
    await session.flush()
    return number


async def contact_for_phone(
    session: AsyncSession,
    keyring: KeyRing,
    workspace_id: uuid.UUID,
    *,
    e164: str,
    last4: str,
    phone_hash: bytes,
    name: str | None,
) -> Contact:
    """The workspace's contact with this phone, made when there is none."""
    contact = await session.scalar(select(Contact).where(Contact.phone_hash == phone_hash))
    if contact is not None:
        if name and not contact.name:
            contact.name = name
        return contact
    cipher = await keyring.cipher(session, workspace_id)
    contact = Contact(
        id=uuid.uuid4(),
        workspace_id=workspace_id,
        phone_ciphertext=cipher.encrypt_text(e164, "contact.phone"),
        phone_hash=phone_hash,
        phone_last4=last4,
        name=name,
        subject_is_minor=False,
        fields={},
    )
    session.add(contact)
    await session.flush()
    return contact


async def campaign_contact(
    session: AsyncSession, workspace_id: uuid.UUID, campaign_id: uuid.UUID, contact_id: uuid.UUID
) -> CampaignContact:
    """The contact's link to the campaign, locked; made when there is none."""
    link = await session.scalar(
        select(CampaignContact)
        .where(CampaignContact.campaign_id == campaign_id, CampaignContact.contact_id == contact_id)
        .with_for_update()
    )
    if link is None:
        link = CampaignContact(workspace_id=workspace_id, campaign_id=campaign_id, contact_id=contact_id)
        session.add(link)
        await session.flush()
    return link
