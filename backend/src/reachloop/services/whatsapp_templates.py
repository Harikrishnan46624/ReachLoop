"""WhatsApp template status, synced from the business account of the number the workspace uses.

A workspace that connected a number of its own syncs from that number's WhatsApp Business
account; any other workspace syncs from the platform's account, where the shared number's
templates live. A sync stores each template's status and named variables in the workspace that
asked for it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.whatsapp_cloud import LANGUAGE_CODES, ProviderTemplate
from reachloop.db.models import WhatsAppTemplateRecord
from reachloop.services.common import Actor, audit

_FROM_PROVIDER = {code: language for language, code in LANGUAGE_CODES.items()}


def our_language(provider_language: str) -> str:
    """The provider's language code ("en", "hi", "en_US") as the BCP-47 tag templates use."""
    return _FROM_PROVIDER.get(provider_language, provider_language.replace("_", "-"))


@dataclass
class SyncCounts:
    updated: int = 0
    added: int = 0
    skipped: int = 0


async def apply_template_sync(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, templates: list[ProviderTemplate]
) -> SyncCounts:
    """Store each template's status and named variables as the provider reports them."""
    counts = SyncCounts()
    for template in templates:
        if template.category not in ("utility", "marketing"):
            counts.skipped += 1  # authentication templates are not used for follow-ups
            continue
        language = our_language(template.language)
        record = await session.scalar(
            select(WhatsAppTemplateRecord)
            .where(WhatsAppTemplateRecord.name == template.name, WhatsAppTemplateRecord.language == language)
            .with_for_update()
        )
        if record is None:
            record = WhatsAppTemplateRecord(
                workspace_id=workspace_id, name=template.name[:100], language=language[:10]
            )
            session.add(record)
            counts.added += 1
        else:
            counts.updated += 1
        record.category = template.category
        record.status = template.status
        record.provider_template_id = template.provider_id[:100] or None
        record.body_parameters = template.body_parameters
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "whatsapp_templates.synced",
        target_type="workspace",
        target_id=workspace_id,
        data={"added": counts.added, "updated": counts.updated, "skipped": counts.skipped},
    )
    return counts
