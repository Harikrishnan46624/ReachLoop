"""The check every dial must pass, run by the dialler just before it places a call.

evaluate_dial collects every reason a call is blocked instead of stopping at the first,
so dashboards can show why contacts are not being called.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from reachloop.domain.compliance.calling_rules import CallingRules
from reachloop.domain.compliance.rules import (
    DND_MAX_AGE,
    ENQUIRY_CONTACT_PERIOD,
    REQUIRED_SERIES,
    CampaignType,
    ConsentBasis,
    Sector,
    dnd_blocks,
)
from reachloop.domain.compliance.windows import (
    band_at,
    campaign_window_allows,
    legal_window_allows,
    to_ist,
)


class Block(StrEnum):
    CONTACT_INVALID = "contact_invalid"
    OPTED_OUT = "opted_out"
    CALLER_ID_SERIES_MISMATCH = "caller_id_series_mismatch"
    CALLER_ID_NOT_DECLARED = "caller_id_not_declared"
    DND_NOT_CHECKED = "dnd_not_checked"
    DND_REGISTERED = "dnd_registered"
    NO_CONSENT = "no_consent_or_enquiry"
    ENQUIRY_PERIOD_EXPIRED = "enquiry_period_expired"
    NO_ATTEMPTS_LEFT = "no_attempts_left"
    OUTSIDE_LEGAL_WINDOW = "outside_legal_window"
    OUTSIDE_CAMPAIGN_WINDOW = "outside_campaign_window"
    BAND_ALREADY_TRIED = "band_already_tried"
    CALLED_ELSEWHERE_RECENTLY = "called_elsewhere_recently"
    NEVER_ANSWERS = "never_answers"


# Blocks that no amount of waiting will lift.
PERMANENT_BLOCKS = frozenset(
    {
        Block.CONTACT_INVALID,
        Block.OPTED_OUT,
        Block.DND_REGISTERED,
        Block.NO_CONSENT,
        Block.ENQUIRY_PERIOD_EXPIRED,
        Block.NO_ATTEMPTS_LEFT,
        Block.NEVER_ANSWERS,
    }
)


@dataclass(frozen=True, slots=True)
class DialFacts:
    """Everything the rules need to know about one contact in one campaign."""

    campaign_type: CampaignType
    sector: Sector
    calling: CallingRules
    caller_id_series: str | None
    caller_id_declared: bool
    contact_invalid: bool
    opted_out: bool
    dnd_categories: frozenset[str] | None  # None: never scrubbed
    dnd_checked_at: datetime | None
    enquiry_at: datetime | None
    consent_bases: frozenset[ConsentBasis]  # unexpired voice consents on record
    attempts_made: int
    tried_bands: frozenset[str]
    is_requested_callback: bool = False  # the person named this time; band rotation does not apply
    # Someone on the team asked for one more call after an unanswered one: like a callback, it may
    # go past the attempt limit and any time band; the legal, consent and DND checks still apply.
    is_manual_retry: bool = False
    caller_id_any_series: bool = False  # the number may call whatever its series
    # The last dial to this person from another of the workspace's campaigns.
    called_elsewhere_at: datetime | None = None
    # Dials in a row, across the workspace, that nobody answered since the last that someone did.
    unanswered_streak: int = 0


@dataclass(frozen=True, slots=True)
class DialDecision:
    allowed: bool
    blocks: tuple[Block, ...]
    band: str | None

    @property
    def permanently_blocked(self) -> bool:
        return any(block in PERMANENT_BLOCKS for block in self.blocks)


def _consent_blocks(facts: DialFacts, now: datetime, until: datetime) -> list[Block]:
    """Consent and enquiry checks for a call made between now and `until`."""
    if facts.campaign_type is CampaignType.SERVICE:
        if not facts.consent_bases & {ConsentBasis.EXISTING_CUSTOMER, ConsentBasis.EXPLICIT}:
            return [Block.NO_CONSENT]
        return []
    if ConsentBasis.EXPLICIT in facts.consent_bases:
        return []
    if facts.enquiry_at is None or ConsentBasis.ENQUIRY not in facts.consent_bases:
        return [Block.NO_CONSENT]
    if until >= facts.enquiry_at + ENQUIRY_CONTACT_PERIOD:
        return [Block.ENQUIRY_PERIOD_EXPIRED]
    return []


def _standing_blocks(facts: DialFacts, now: datetime) -> list[Block]:
    """Checks that do not depend on the time of day."""
    blocks: list[Block] = []
    if facts.contact_invalid:
        blocks.append(Block.CONTACT_INVALID)
    if facts.opted_out:
        blocks.append(Block.OPTED_OUT)
    if (
        not facts.caller_id_any_series
        and facts.caller_id_series != REQUIRED_SERIES[facts.campaign_type].value
    ):
        blocks.append(Block.CALLER_ID_SERIES_MISMATCH)
    if not facts.caller_id_declared:
        blocks.append(Block.CALLER_ID_NOT_DECLARED)
    if facts.campaign_type is CampaignType.PROMOTIONAL:
        if (
            facts.dnd_categories is None
            or facts.dnd_checked_at is None
            or now - facts.dnd_checked_at > DND_MAX_AGE
        ):
            blocks.append(Block.DND_NOT_CHECKED)
        elif dnd_blocks(facts.dnd_categories, facts.sector):
            blocks.append(Block.DND_REGISTERED)
    # A time the person asked for, or a retry the team asked for, is honoured even after the last
    # unanswered retry.
    asked = facts.is_requested_callback or facts.is_manual_retry
    if facts.attempts_made >= facts.calling.max_attempts and not asked:
        blocks.append(Block.NO_ATTEMPTS_LEFT)
    if facts.unanswered_streak >= facts.calling.give_up_after_unanswered and not asked:
        blocks.append(Block.NEVER_ANSWERS)
    return blocks


def evaluate_dial(facts: DialFacts, now: datetime) -> DialDecision:
    now = to_ist(now)
    blocks = _standing_blocks(facts, now)
    # The whole call, up to its hard stop, must fall inside the enquiry period.
    blocks += _consent_blocks(facts, now, now + facts.calling.hard_stop)

    gap = timedelta(hours=facts.calling.cross_campaign_gap_hours)
    if (
        gap
        and not facts.is_requested_callback
        and facts.called_elsewhere_at is not None
        and now - facts.called_elsewhere_at < gap
    ):
        blocks.append(Block.CALLED_ELSEWHERE_RECENTLY)

    band = None
    if not legal_window_allows(now, facts.calling.hard_stop):
        blocks.append(Block.OUTSIDE_LEGAL_WINDOW)
    if not campaign_window_allows(now, facts.calling):
        blocks.append(Block.OUTSIDE_CAMPAIGN_WINDOW)
    else:
        current = band_at(now, facts.calling)
        band = current.key if current else None
        all_bands_tried = len(facts.tried_bands) >= len(facts.calling.bands)
        if (
            not facts.is_requested_callback
            and not facts.is_manual_retry
            and band is not None
            and band in facts.tried_bands
            and not all_bands_tried
        ):
            blocks.append(Block.BAND_ALREADY_TRIED)

    return DialDecision(allowed=not blocks, blocks=tuple(blocks), band=band)


def callback_blocks(facts: DialFacts, slot: datetime, now: datetime) -> list[Block]:
    """Checks for a callback time the person asked for, run before the agent confirms it."""
    slot = to_ist(slot)
    # The person is on the line asking for the call, so attempt limits do not apply to it.
    blocks = [
        b for b in _standing_blocks(facts, now) if b not in (Block.NO_ATTEMPTS_LEFT, Block.NEVER_ANSWERS)
    ]
    if slot <= now:
        blocks.append(Block.OUTSIDE_CAMPAIGN_WINDOW)
    blocks += _consent_blocks(facts, now, slot + facts.calling.hard_stop)
    if not legal_window_allows(slot, facts.calling.hard_stop):
        blocks.append(Block.OUTSIDE_LEGAL_WINDOW)
    if not campaign_window_allows(slot, facts.calling) and Block.OUTSIDE_CAMPAIGN_WINDOW not in blocks:
        blocks.append(Block.OUTSIDE_CAMPAIGN_WINDOW)
    return blocks
