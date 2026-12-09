"""A workspace's own WhatsApp Business number, used instead of the platform's while connected.

Connecting is optional: a workspace without a number of its own sends from the platform's number.
A workspace has at most one active number. Disconnecting it, or connecting another, marks the old
one disconnected and erases its token; the row stays so that replies and STOP sent to that number
still reach the workspace.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.whatsapp import WhatsAppCredentials
from reachloop.db.models import WhatsAppAccount
from reachloop.services.common import Actor, KeyRing, audit, conflict, not_found

TOKEN_CONTEXT = "whatsapp.access_token"


async def active_account(session: AsyncSession, *, for_update: bool = False) -> WhatsAppAccount | None:
    """The workspace's connected number, or None when it sends from the platform's number."""
    query = select(WhatsAppAccount).where(WhatsAppAccount.status == "active")
    return await session.scalar(query.with_for_update() if for_update else query)


async def own_credentials(
    session: AsyncSession, keyring: KeyRing, workspace_id: uuid.UUID
) -> tuple[WhatsAppAccount, WhatsAppCredentials] | None:
    """The connected number and its decrypted token; None when the workspace uses the platform's."""
    account = await active_account(session)
    if account is None or account.access_token_ciphertext is None:
        return None
    cipher = await keyring.cipher(session, workspace_id)
    token = cipher.decrypt_text(account.access_token_ciphertext, TOKEN_CONTEXT)
    return account, WhatsAppCredentials(account.phone_number_id, token)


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
    platform_number_id: str | None,
) -> WhatsAppAccount:
    """Send from this number from now on. The token is stored encrypted and never returned."""
    if platform_number_id and phone_number_id == platform_number_id:
        raise conflict(
            "whatsapp_number_is_platform",
            "That is the platform's WhatsApp number, which you already use without connecting it.",
        )
    owner = await session.scalar(text("SELECT whatsapp_account_workspace(:p)"), {"p": phone_number_id})
    if owner is not None and owner != workspace_id:
        raise conflict("whatsapp_number_taken", "That WhatsApp number is connected to another workspace.")

    cipher = await keyring.cipher(session, workspace_id)
    token = cipher.encrypt_text(access_token, TOKEN_CONTEXT)
    current = await active_account(session, for_update=True)
    if current is not None and current.phone_number_id != phone_number_id:
        _disconnect(current)
        await session.flush()  # free the one active slot before the new number takes it
    account = await session.scalar(
        select(WhatsAppAccount).where(WhatsAppAccount.phone_number_id == phone_number_id).with_for_update()
    )
    if account is None:
        account = WhatsAppAccount(workspace_id=workspace_id, phone_number_id=phone_number_id)
        session.add(account)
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
        data={
            "phone_number_id": phone_number_id,
            "display_number": display_number,
            "replaced": current.phone_number_id if current is not None and current is not account else None,
        },
    )
    return account


async def disconnect_account(session: AsyncSession, actor: Actor, workspace_id: uuid.UUID) -> WhatsAppAccount:
    """Go back to the platform's number. The token is erased; replies to the old number still route."""
    account = await active_account(session, for_update=True)
    if account is None:
        raise not_found("Connected WhatsApp number")
    _disconnect(account)
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "whatsapp_account.disconnected",
        target_type="whatsapp_account",
        target_id=account.id,
        data={"phone_number_id": account.phone_number_id},
    )
    return account


def _disconnect(account: WhatsAppAccount) -> None:
    account.status = "disconnected"
    account.access_token_ciphertext = None
