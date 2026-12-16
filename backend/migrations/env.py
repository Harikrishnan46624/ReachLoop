"""Alembic environment. Migrations run as the schema owner (REACHLOOP_ADMIN_DATABASE_URL)."""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from reachloop.db.models import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
    url = config.attributes.get("url") or os.environ.get("REACHLOOP_ADMIN_DATABASE_URL")
    if url:
        return url
    from reachloop.config import get_settings

    return get_settings().admin_database_url


# Tables the models do not describe, so autogenerate leaves them alone: app_logs and its daily
# partitions (migration 0016) are written and read through SQL only, and partitions come and go.
UNMODELLED_TABLES = ("app_logs",)


def _include_name(name: str | None, type_: str, parent_names: dict) -> bool:
    if type_ == "table" and name is not None:
        return not any(name == t or name.startswith(f"{t}_") for t in UNMODELLED_TABLES)
    return True


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_server_default=True,
        include_name=_include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    engine = create_async_engine(_url())
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(_run_online())
