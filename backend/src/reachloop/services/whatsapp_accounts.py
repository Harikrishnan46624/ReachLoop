"""A workspace's WhatsApp Business number, and template status sync from the provider."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.whatsapp import WhatsAppCredentials
from reachloop.channels.whatsapp_cloud import LANGUAGE_CODES, ProviderTemplate
from reachloop.db.models import WhatsAppAccount, WhatsAppTemplateRecord
from reachloop.services.common import Actor, KeyRing, audit, not_found

TOKEN_CONTEXT = "whatsapp.access_token"
_FROM_PROVIDER = {code: language for language, code in LANGUAGE_CODES.items()}


def our_language(provider_language: str) -> str:
    """The provider's language code ("en", "hi", "en_US") as the BCP-47 tag templates use."""
    return _FROM_PROVIDER.get(provider_language, provider_language.replace("_", "-"))


async def connect_account(
    session: AsyncSession,
    keyring: KeyRing,
    actor: Actor,
    workspace_id: uuid.UUID,
    *,
    phone_number_id: str,
    waba_id: str,
    display_number: str,
    access_token: str,
) -> WhatsAppAccount:
    """Add or replace the workspace's number. The token is stored encrypted and never returned."""
    cipher = await keyring.cipher(session, workspace_id)
    token = cipher.encrypt_text(access_token, TOKEN_CONTEXT)
    account = await session.scalar(select(WhatsAppAccount).with_for_update())
    if account is None:
        account = WhatsAppAccount(workspace_id=workspace_id, phone_number_id=phone_number_id)
        session.add(account)
    account.phone_number_id = phone_number_id
    account.waba_id = waba_id
    account.display_number = display_number
    account.access_token_ciphertext = token
    account.status = "active"
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "whatsapp_account.connected",
        target_type="whatsapp_account",
        target_id=account.id,
        data={"phone_number_id": phone_number_id, "display_number": display_number},
    )
    return account


async def account_credentials(
    session: AsyncSession, keyring: KeyRing, workspace_id: uuid.UUID
) -> tuple[WhatsAppAccount, WhatsAppCredentials]:
    account = await session.scalar(select(WhatsAppAccount).where(WhatsAppAccount.status == "active"))
    if account is None:
        raise not_found("WhatsApp account")
    cipher = await keyring.cipher(session, workspace_id)
    token = cipher.decrypt_text(account.access_token_ciphertext, TOKEN_CONTEXT)
    return account, WhatsAppCredentials(account.phone_number_id, token)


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
