"""Incoming calls: people call one of our numbers and a campaign's agent answers.

An ordinary landline cannot call people for a campaign (the dial checks want a declared 140- or
1600-series number), but anyone may call it. A workspace switches on an inbound line from one of
its campaigns: the agent then answers calls to the platform's number with that campaign's
persona, knowledge, languages and tools.

* Switching on snapshots the campaign's draft into an archived "[inbound] <name>" copy, after
  every publish check except the calling number's (WAIVED_CHECKS). Calls run on the copy, so the
  dialler never dials it and the real campaign's versions and results stay untouched. Editing
  the campaign changes nothing until the line is switched on again.
* When someone calls, Sarvam's inbound deployment calls the on-start API before the agent speaks.
  start_call finds the line's workspace from the number dialled, opens an inbound attempt for the
  caller (a contact made on their first call), and returns the agent variables: the instructions
  from the voice_agent_inbound prompt, the opening line, and the attempt's token for the tools.
* When the call ends, Sarvam posts the result to the inbound webhook. The token comes back in the
  final agent variables and the result is recorded like an outbound call's: transcript, outcome,
  analysis, follow-ups and the per-minute charge.

A call that cannot be answered (no line on the number, credit too low, no caller ID) gets
variables that close it politely, and no attempt.
"""

from __future__ import annotations

import uuid
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.sarvam_voice import (
    API_URL,
    ATTEMPT_ID,
    CALL_INSTRUCTIONS,
    CONTACT_NAME,
    LANGUAGE_NAMES,
    OPENING_LANGUAGE,
    OPENING_LINE,
    TOKEN,
)
from reachloop.config import Settings
from reachloop.db.models import CallAttempt, Campaign, CampaignVersion, InboundLine
from reachloop.db.session import Database
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.languages import Language
from reachloop.domain.phone import PhoneError, normalize_phone
from reachloop.security.crypto import keyed_hash
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.billing import balance
from reachloop.services.calls import CallReport, CallService
from reachloop.services.campaign_copies import (
    archived_copy,
    campaign_contact,
    contact_for_phone,
    snapshot_version,
)
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import Actor, KeyRing, audit, conflict, invalid
from reachloop.services.dialler import STALE_AFTER
from reachloop.services.test_calls import TEST_PREFIX, WAIVED_CHECKS

INBOUND_PREFIX = "[inbound] "
RECEPTIONIST = Actor("system", "inbound-line", "owner")

CLOSED_OPENING = (
    "Thank you for calling. This line cannot take calls right now. Please try again later. Goodbye."
)
CLOSED_INSTRUCTIONS = (
    "This phone line cannot take calls right now. You have already told the caller so. If they "
    "say anything, say once, politely, that they can try again later, then call end_call with "
    "reason completed. Answer no questions and collect nothing."
)


@dataclass(frozen=True)
class LineStatus:
    number_e164: str | None  # the number people call; None until the platform has one
    calling_configured: bool  # Sarvam calling settings are complete
    line: InboundLine | None  # this workspace's line on the number, if it is on
    held_elsewhere: bool  # another workspace answers the number


def closed_variables(api_url: str) -> dict[str, str]:
    return {
        CALL_INSTRUCTIONS: CLOSED_INSTRUCTIONS,
        CONTACT_NAME: "",
        API_URL: api_url,
        ATTEMPT_ID: "",
        TOKEN: "",
        OPENING_LINE: CLOSED_OPENING,
        OPENING_LANGUAGE: LANGUAGE_NAMES[Language.ENGLISH],
    }


async def _line_workspace(session: AsyncSession, number: str) -> uuid.UUID | None:
    return await session.scalar(text("SELECT inbound_line_workspace(:n)"), {"n": number})


class InboundCallService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        keyring: KeyRing,
        calls: CallService,
        agent_calls: AgentCallService,
        campaigns: CampaignService,
    ) -> None:
        self._settings = settings
        self._db = db
        self._keyring = keyring
        self._calls = calls
        self._agent_calls = agent_calls
        self._campaigns = campaigns

    @property
    def number(self) -> str | None:
        """The number inbound lines answer: the platform's number."""
        return self._settings.platform_caller_number

    # --- The console ------------------------------------------------------------------------

    async def status(self, session: AsyncSession, workspace_id: uuid.UUID) -> LineStatus:
        number = self.number
        line = holder = None
        if number:
            line = await session.scalar(select(InboundLine).where(InboundLine.number_e164 == number))
            holder = await _line_workspace(session, number)
        return LineStatus(
            number_e164=number,
            calling_configured=self._settings.sarvam_calling_configured,
            line=line,
            held_elsewhere=holder is not None and holder != workspace_id,
        )

    async def answer_with(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        now: datetime,
    ) -> InboundLine:
        """Answer calls to the platform's number with this campaign's agent, as its draft is now."""
        number = self.number
        if not number:
            raise conflict("no_platform_number", "ReachLoop has no phone number to answer yet.")
        source = await self._campaigns.get(session, campaign_id)
        if source.name.startswith((TEST_PREFIX, INBOUND_PREFIX)):
            raise invalid("copy_campaign", "Choose the real campaign, not one of its copies.")
        spec_json = CampaignSpec.model_validate(
            {**source.draft_spec, "caller_id_ids": []}  # an inbound call dials out from nothing
        ).model_dump(mode="json")
        spec = CampaignSpec.model_validate(spec_json)
        failures = [
            f
            for f in await self._campaigns.readiness(session, workspace_id, spec)
            if f.code not in WAIVED_CHECKS
        ]
        if failures:
            raise invalid(
                "campaign_not_ready",
                "Fix the campaign's draft first; incoming calls check everything but the calling number.",
                [{"code": f.code, "message": f.message} for f in failures],
            )
        holder = await _line_workspace(session, number)
        if holder is not None and holder != workspace_id:
            raise conflict("number_taken", "Another workspace answers calls to this number.")

        copy = await archived_copy(session, source, INBOUND_PREFIX)
        version = await snapshot_version(session, copy, source, spec_json, RECEPTIONIST)
        line = await session.scalar(
            select(InboundLine).where(InboundLine.number_e164 == number).with_for_update()
        )
        if line is None:
            line = InboundLine(workspace_id=workspace_id, number_e164=number)
            session.add(line)
        line.source_campaign_id = source.id
        line.answer_campaign_id = copy.id
        line.enabled_by = actor.ref
        try:
            await session.flush()
        except IntegrityError:  # another workspace switched on the same number a moment ago
            raise conflict("number_taken", "Another workspace answers calls to this number.") from None
        audit(
            session,
            workspace_id,
            actor,
            "inbound.line_enabled",
            target_type="campaign",
            target_id=source.id,
            data={"answer_campaign_id": str(copy.id), "version": version},
        )
        await session.refresh(line)
        return line

    async def switch_off(self, session: AsyncSession, actor: Actor, workspace_id: uuid.UUID) -> None:
        """Stop answering. Calls already in progress finish and are recorded."""
        number = self.number
        line = (
            await session.scalar(select(InboundLine).where(InboundLine.number_e164 == number))
            if number
            else None
        )
        if line is None:
            return
        await session.delete(line)
        audit(
            session,
            workspace_id,
            actor,
            "inbound.line_disabled",
            target_type="campaign",
            target_id=line.source_campaign_id,
            data={"answer_campaign_id": str(line.answer_campaign_id)},
        )

    # --- A call ---------------------------------------------------------------------------------

    async def start_call(self, caller: str | None, dialled: str | None, *, now: datetime) -> dict[str, str]:
        """The agent variables for an incoming call, for the on-start API."""
        settings = self._settings
        api_url = settings.public_api_url.rstrip("/")
        number = self.number
        if dialled:
            with suppress(PhoneError):  # else the platform's number, the only line yet
                number = normalize_phone(dialled, settings.default_phone_region).e164
        if not number or not caller:
            return closed_variables(api_url)
        try:
            phone = normalize_phone(caller, settings.default_phone_region)
        except PhoneError:
            return closed_variables(api_url)

        async with self._db.unscoped() as session:
            workspace_id = await _line_workspace(session, number)
        if workspace_id is None:
            return closed_variables(api_url)

        async with self._db.tenant(workspace_id) as session:
            line = await session.scalar(select(InboundLine).where(InboundLine.number_e164 == number))
            if line is None:
                return closed_variables(api_url)
            if await balance(session, workspace_id) < Decimal(settings.min_credit_balance_inr):
                audit(
                    session, workspace_id, RECEPTIONIST, "inbound.call_refused", data={"why": "credits_low"}
                )
                return closed_variables(api_url)
            copy = await session.get(Campaign, line.answer_campaign_id)
            assert copy is not None and copy.current_version is not None
            version = await session.scalar(
                select(CampaignVersion).where(
                    CampaignVersion.campaign_id == copy.id, CampaignVersion.version == copy.current_version
                )
            )
            assert version is not None
            spec = CampaignSpec.model_validate(version.spec)

            phone_hash = keyed_hash(phone.e164, settings.phone_hash_key_bytes)
            contact = await contact_for_phone(
                session,
                self._keyring,
                workspace_id,
                e164=phone.e164,
                last4=phone.last4,
                phone_hash=phone_hash,
                name=None,
            )
            await self._close_stale(session, workspace_id, copy.id, spec, now)
            link = await campaign_contact(session, workspace_id, copy.id, contact.id)
            link.status, link.next_eligible_at = "pending", None  # a caller may always call again

            attempt = await self._calls.open_attempt(
                session, workspace_id, campaign_id=copy.id, contact_id=contact.id, now=now
            )
            attempt.direction = "inbound"
            await session.flush()
            token = self._agent_calls.token_for(attempt, spec, now=now)
            context = await self._agent_calls.context(session, attempt.id, now=now)
            audit(
                session,
                workspace_id,
                RECEPTIONIST,
                "call.inbound_started",
                target_type="call_attempt",
                target_id=attempt.id,
                data={"campaign_id": str(line.source_campaign_id), "answer_campaign_id": str(copy.id)},
            )

        return {
            CALL_INSTRUCTIONS: context.instructions,
            CONTACT_NAME: context.contact_name or "",
            API_URL: api_url,
            ATTEMPT_ID: str(context.attempt_id),
            TOKEN: token,
            OPENING_LINE: context.opening_text,
            OPENING_LANGUAGE: LANGUAGE_NAMES.get(Language(context.opening_language), "English"),
        }

    async def _close_stale(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        spec: CampaignSpec,
        now: datetime,
    ) -> None:
        """No dialler sweeps the copy: close earlier calls on it whose result never came."""
        cutoff = now - (timedelta(seconds=spec.calling.hard_stop_seconds) + STALE_AFTER)
        stale = await session.scalars(
            select(CallAttempt.id).where(
                CallAttempt.campaign_id == campaign_id,
                CallAttempt.system_outcome.is_(None),
                CallAttempt.started_at < cutoff,
            )
        )
        for attempt_id in stale.all():
            await self._calls.record_result(
                session,
                RECEPTIONIST,
                workspace_id,
                attempt_id,
                CallReport(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=now, swept=True),
                now=now,
            )
