"""Database sessions. Every tenant transaction starts by declaring its workspace to row-level security."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


class Database:
    def __init__(self, url: str, *, pool_size: int = 10) -> None:
        self.engine = create_async_engine(
            url, pool_pre_ping=True, pool_size=pool_size, max_overflow=pool_size
        )
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def tenant(self, workspace_id: UUID) -> AsyncIterator[AsyncSession]:
        """One transaction, confined to `workspace_id`. Commits on success, rolls back on error."""
        async with self._sessions() as session, session.begin():
            # is_local=true: the setting ends with the transaction, so a pooled connection
            # never carries one workspace's context into another request.
            await session.execute(select(func.set_config("app.workspace_id", str(workspace_id), True)))
            yield session

    @asynccontextmanager
    async def unscoped(self) -> AsyncIterator[AsyncSession]:
        """A transaction with no workspace set. Row-level security hides every tenant row."""
        async with self._sessions() as session, session.begin():
            yield session

    async def dispose(self) -> None:
        await self.engine.dispose()
