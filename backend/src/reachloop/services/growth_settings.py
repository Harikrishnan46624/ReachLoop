"""A workspace's growth settings: the assumptions behind "hours saved" and the baseline it compares
against, and whether hot leads are given to a counsellor on their own. Kept in workspaces.settings."""

from __future__ import annotations

import uuid
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import Workspace
from reachloop.services.common import Actor, audit, not_found

KEY = "growth"


class GrowthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A counsellor's time for the same work, used for "hours saved". Notes and logging included.
    minutes_per_connected_call: float = Field(6, ge=0, le=60)
    minutes_per_unanswered_dial: float = Field(1, ge=0, le=10)
    minutes_per_whatsapp_conversation: float = Field(3, ge=0, le=60)
    # What a counsellor hour costs the institution, to turn hours into money.
    counsellor_hourly_cost_inr: Decimal = Field(Decimal("250"), ge=0, le=100000)
    # What one admission costs today without ReachLoop (counsellors and ads), if the college knows.
    baseline_cost_per_admission_inr: Decimal | None = Field(None, ge=0, le=10_000_000)
    # The average first-year fee one admission brings in, so campaign results can show the return.
    average_first_year_fee_inr: Decimal | None = Field(None, ge=0, le=100_000_000)
    # Give each new hot lead to the counsellor with the fewest open tasks.
    auto_assign_hot_leads: bool = True


async def load(session: AsyncSession, workspace_id: uuid.UUID) -> GrowthSettings:
    workspace = await session.get(Workspace, workspace_id)
    if workspace is None:
        raise not_found("Workspace")
    return GrowthSettings.model_validate((workspace.settings or {}).get(KEY, {}))


async def save(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, settings: GrowthSettings
) -> GrowthSettings:
    workspace = await session.get(Workspace, workspace_id, with_for_update=True)
    if workspace is None:
        raise not_found("Workspace")
    workspace.settings = {**(workspace.settings or {}), KEY: settings.model_dump(mode="json")}
    audit(
        session,
        workspace_id,
        actor,
        "growth_settings.updated",
        target_type="workspace",
        target_id=workspace_id,
    )
    return settings
