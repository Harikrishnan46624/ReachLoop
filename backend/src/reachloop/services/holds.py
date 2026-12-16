"""Holds a platform admin places: a suspended workspace, the platform-wide pause switches, and
the switch for language-model tracing.

Read through platform_holds(), which any session may call, so the worker and the test-call route
can check before they spend money or send anything. The dialler reads the same holds through
dialler_runs().
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.observability import tracing

if TYPE_CHECKING:
    from reachloop.db.session import Database

logger = logging.getLogger("reachloop.holds")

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


# --- Language-model tracing --------------------------------------------------------------------

# How often each process looks at the platform admin's tracing switch.
TRACING_SWITCH_EVERY_SECONDS = 30.0


async def tracing_switch(session: AsyncSession) -> bool:
    """The platform admin's switch for Langfuse tracing (on unless an admin turned it off)."""
    return bool((await session.execute(text("SELECT platform_tracing_on()"))).scalar_one())


async def follow_tracing_switch(
    db: Database, stop: asyncio.Event, *, every: float = TRACING_SWITCH_EVERY_SECONDS
) -> None:
    """Keep this process's tracing in step with the admin's switch until `stop` is set.

    Does nothing in a process that did not start tracing. A failed read keeps the last state.
    """
    if not tracing.status().started:
        return
    while not stop.is_set():
        try:
            async with db.unscoped() as session:
                tracing.set_switch(await tracing_switch(session))
        except Exception:  # noqa: BLE001  tracing must never take a process down
            logger.warning("could not read the tracing switch; keeping it as it was", exc_info=True)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), every)
