"""Turn an outcome into playbook jobs. Planning the same outcome twice inserts nothing new."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import JourneyJob
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.followups import plan_steps


async def enqueue_playbook(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    campaign_id: uuid.UUID,
    campaign_version_id: uuid.UUID,
    spec: CampaignSpec,
    outcome: str,
    sub_label: str | None,
    fields: Mapping[str, Any],
    recorded_at: datetime,
    source_key: str,
    outcome_id: uuid.UUID | None = None,
    call_attempt_id: uuid.UUID | None = None,
) -> int:
    """Insert one job per playbook step; return how many steps the matching rule has."""
    steps = plan_steps(spec, outcome, sub_label, fields, recorded_at)
    if not steps:
        return 0
    rows = [
        {
            "workspace_id": workspace_id,
            "contact_id": contact_id,
            "campaign_id": campaign_id,
            "campaign_version_id": campaign_version_id,
            "call_attempt_id": call_attempt_id,
            "outcome_id": outcome_id,
            "kind": "playbook_step",
            "step": {
                "trigger": outcome,
                "sub_label": sub_label,
                "index": step.index,
                "action": step.action.value,
                "template": step.template,
                "anchor": step.anchor.value,
                "task_due_at": step.task_due_at.isoformat() if step.task_due_at else None,
                "skip_if_engaged": step.skip_if_engaged,
            },
            "idempotency_key": f"playbook:{source_key}:{step.index}",
            "status": "skipped" if step.skip_reason else "scheduled",
            "result": {"skipped": step.skip_reason} if step.skip_reason else None,
            "finished_at": recorded_at if step.skip_reason else None,
            "run_at": step.run_at,
        }
        for step in steps
    ]
    await session.execute(
        insert(JourneyJob)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
    )
    return len(steps)
