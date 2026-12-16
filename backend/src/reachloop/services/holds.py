"""Holds a platform admin places: a suspended workspace, and the platform-wide pause switches.

Read through platform_holds(), which any session may call, so the worker and the test-call route
can check before they spend money or send anything. The dialler reads the same holds through
dialler_runs().
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# How long held work waits before it looks again.
RECHECK_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class Holds:
    suspended: bool = False
    calls_paused: bool = False
    whatsapp_paused: bool = False

    @property
    def no_calls(self) -> bool:
        return self.suspended or self.calls_paused

    @property
    def no_whatsapp(self) -> bool:
        return self.suspended or self.whatsapp_paused


async def holds(session: AsyncSession, workspace_id: uuid.UUID) -> Holds:
    row = (
        await session.execute(
            text("SELECT suspended, calls_paused, whatsapp_paused FROM platform_holds(:w)"),
            {"w": workspace_id},
        )
    ).one()
    return Holds(bool(row.suspended), bool(row.calls_paused), bool(row.whatsapp_paused))
