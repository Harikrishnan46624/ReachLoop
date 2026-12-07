"""Admin commands. They connect as the schema owner (REACHLOOP_ADMIN_DATABASE_URL).

python -m reachloop.cli create-workspace --name "Greenfield Academy"
python -m reachloop.cli create-api-key --workspace <id> --role campaign_manager --name "ops laptop"
python -m reachloop.cli set-dnd --phone 9876543210 --categories all
"""

from __future__ import annotations

import argparse
import asyncio
import uuid

from sqlalchemy.dialects.postgresql import insert

from reachloop.config import get_settings
from reachloop.db.models import ROLES, DndEntry
from reachloop.db.session import Database
from reachloop.domain.phone import normalize_phone
from reachloop.security.crypto import LocalKeyWrapper, keyed_hash
from reachloop.services.workspaces import create_workspace, issue_api_key


async def _create_workspace(args: argparse.Namespace) -> None:
    settings = get_settings()
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.unscoped() as session:
            workspace = await create_workspace(
                session,
                LocalKeyWrapper(settings.master_key_bytes),
                name=args.name,
                regulated_entity=args.regulated,
                a2p_declaration_ref=args.a2p_declaration,
            )
            key, _ = await issue_api_key(session, workspace.id, name="owner", role="owner")
    finally:
        await db.dispose()
    print(f"workspace_id: {workspace.id}")
    print(f"owner API key (shown once): {key}")


async def _create_api_key(args: argparse.Namespace) -> None:
    settings = get_settings()
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.unscoped() as session:
            key, row = await issue_api_key(session, uuid.UUID(args.workspace), name=args.name, role=args.role)
    finally:
        await db.dispose()
    print(f"api_key_id: {row.id}")
    print(f"API key (shown once): {key}")


async def _set_dnd(args: argparse.Namespace) -> None:
    """Development helper: record a DND registry result for a number."""
    settings = get_settings()
    phone = normalize_phone(args.phone, settings.default_phone_region)
    categories = [c.strip() for c in args.categories.split(",") if c.strip()]
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.unscoped() as session:
            statement = insert(DndEntry).values(
                phone_hash=keyed_hash(phone.e164, settings.phone_hash_key_bytes),
                categories=categories,
                source="manual",
            )
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[DndEntry.phone_hash],
                    set_={"categories": statement.excluded.categories, "source": "manual"},
                )
            )
    finally:
        await db.dispose()
    print(f"DND for {phone.masked}: {categories or 'not registered'}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="reachloop")
    commands = parser.add_subparsers(dest="command", required=True)

    workspace = commands.add_parser("create-workspace", help="Create a workspace and its owner API key")
    workspace.add_argument("--name", required=True)
    workspace.add_argument(
        "--regulated", action="store_true", help="RBI, SEBI, IRDAI or PFRDA regulated entity"
    )
    workspace.add_argument(
        "--a2p-declaration", help="Reference of the A2P declaration filed with the operator"
    )
    workspace.set_defaults(run=_create_workspace)

    api_key = commands.add_parser("create-api-key", help="Issue another API key for a workspace")
    api_key.add_argument("--workspace", required=True)
    api_key.add_argument("--role", required=True, choices=ROLES)
    api_key.add_argument("--name", required=True)
    api_key.set_defaults(run=_create_api_key)

    dnd = commands.add_parser("set-dnd", help="Development only: record a number's DND categories")
    dnd.add_argument("--phone", required=True)
    dnd.add_argument("--categories", default="", help="Comma-separated, e.g. all or education,real_estate")
    dnd.set_defaults(run=_set_dnd)

    args = parser.parse_args(argv)
    asyncio.run(args.run(args))


if __name__ == "__main__":
    main()
