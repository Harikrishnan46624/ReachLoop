"""Bring people the workspace already knows into a campaign: last year's enquiries who never
applied, families lost to fees before a scholarship opened, warm leads gone quiet.

Contacts are chosen by the People filters and added as they are: no new upload, no new consent.
The campaign's own rules then decide who may be called. An enquiry older than the 7-day
enquiry period can only be called with explicit consent, which is why the reactivation template
writes first on WhatsApp and calls only those who ask for it.
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import AdmissionRecord, Campaign, CampaignContact, Contact, VisitBooking
from reachloop.services.common import Actor, audit, conflict, invalid, not_found

MAX_ADDED = 20_000


class PeopleFilter(BaseModel):
    """Who to add. Every condition given must hold; at least one must be given."""

    model_config = ConfigDict(extra="forbid")

    from_campaign_id: uuid.UUID | None = Field(None, description="Only people who were in this campaign")
    lead_tiers: list[str] = Field(default_factory=list, max_length=3)
    admission_stages: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="applied, fee_paid, joined, lost, or none for families with no stage recorded",
    )
    lost_reasons: list[str] = Field(default_factory=list, max_length=10)
    never_visited: bool = Field(False, description="Only people who never came to a campus visit")
    min_score: int | None = Field(None, ge=0, le=100)


def _conditions(spec: PeopleFilter, campaign_id: uuid.UUID) -> list[Any]:
    where: list[Any] = [
        Contact.opted_out_at.is_(None),
        Contact.invalid_reason.is_(None),
        ~exists().where(CampaignContact.contact_id == Contact.id, CampaignContact.campaign_id == campaign_id),
    ]
    if spec.from_campaign_id is not None:
        where.append(
            exists().where(
                CampaignContact.contact_id == Contact.id, CampaignContact.campaign_id == spec.from_campaign_id
            )
        )
    if spec.lead_tiers:
        where.append(Contact.lead_tier.in_(spec.lead_tiers))
    if spec.admission_stages:
        stages = [s for s in spec.admission_stages if s != "none"]
        if "none" in spec.admission_stages:
            where.append(Contact.admission_stage.is_(None) | Contact.admission_stage.in_(stages))
        else:
            where.append(Contact.admission_stage.in_(stages))
    if spec.lost_reasons:
        where.append(
            exists().where(
                AdmissionRecord.contact_id == Contact.id,
                AdmissionRecord.stage == "lost",
                AdmissionRecord.voided_at.is_(None),
                AdmissionRecord.lost_reason.in_(spec.lost_reasons),
            )
        )
    if spec.never_visited:
        where.append(
            ~exists().where(VisitBooking.contact_id == Contact.id, VisitBooking.status == "attended")
        )
    if spec.min_score is not None:
        where.append(Contact.lead_score >= spec.min_score)
    return where


def _check(spec: PeopleFilter) -> None:
    if not (
        spec.from_campaign_id
        or spec.lead_tiers
        or spec.admission_stages
        or spec.lost_reasons
        or spec.never_visited
        or spec.min_score is not None
    ):
        raise invalid("filter_required", "Choose who to add: at least one condition.")


async def preview(session: AsyncSession, campaign_id: uuid.UUID, spec: PeopleFilter) -> int:
    """How many people the filter would add."""
    _check(spec)
    if await session.get(Campaign, campaign_id) is None:
        raise not_found("Campaign")
    return int(
        await session.scalar(select(func.count()).select_from(Contact).where(*_conditions(spec, campaign_id)))
        or 0
    )


async def add_people(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, campaign_id: uuid.UUID, spec: PeopleFilter
) -> int:
    """Add everyone the filter matches who is not already in the campaign; returns how many."""
    _check(spec)
    campaign = await session.get(Campaign, campaign_id, with_for_update=True)
    if campaign is None:
        raise not_found("Campaign")
    if campaign.status in ("completed", "archived"):
        raise conflict("campaign_closed", "Contacts cannot be added to a completed or archived campaign.")
    if spec.from_campaign_id == campaign_id:
        raise invalid("same_campaign", "Choose a different campaign to bring people from.")
    ids = list(
        await session.scalars(
            select(Contact.id)
            .where(*_conditions(spec, campaign_id))
            .order_by(Contact.id)
            .limit(MAX_ADDED + 1)
        )
    )
    if len(ids) > MAX_ADDED:
        raise invalid("too_many", f"That matches more than {MAX_ADDED} people; narrow the filter.")
    for contact_id in ids:
        session.add(
            CampaignContact(workspace_id=workspace_id, campaign_id=campaign_id, contact_id=contact_id)
        )
    await session.flush()
    audit(
        session,
        workspace_id,
        actor,
        "campaign.people_added",
        target_type="campaign",
        target_id=campaign_id,
        data={"added": len(ids), "filter": spec.model_dump(mode="json", exclude_defaults=True)},
    )
    return len(ids)
