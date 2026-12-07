"""Builders for test data."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any

from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.campaigns.templates import template_registry
from reachloop.domain.compliance.eligibility import DialFacts
from reachloop.domain.compliance.rules import IST, CampaignType, ConsentBasis, Sector


def ist(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


# Tuesday 8 December 2026, 11:00 IST: inside the legal window, the campaign window and the morning band.
NOW = ist(2026, 12, 8, 11, 0)


def admissions_spec(**changes: Any) -> CampaignSpec:
    spec = template_registry().get("admissions").spec
    if not changes:
        return spec
    return CampaignSpec.model_validate({**spec.model_dump(mode="json"), **changes})


def dial_facts(**changes: Any) -> DialFacts:
    base = DialFacts(
        campaign_type=CampaignType.PROMOTIONAL,
        sector=Sector.EDUCATION,
        calling=admissions_spec().calling,
        caller_id_series="140",
        caller_id_declared=True,
        contact_invalid=False,
        opted_out=False,
        dnd_categories=frozenset(),
        dnd_checked_at=ist(2026, 12, 8, 9, 0),
        enquiry_at=ist(2026, 12, 6, 15, 0),
        consent_bases=frozenset({ConsentBasis.ENQUIRY}),
        attempts_made=0,
        tried_bands=frozenset(),
    )
    return replace(base, **changes)
