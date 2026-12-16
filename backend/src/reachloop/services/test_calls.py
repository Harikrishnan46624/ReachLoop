"""Development only: one test call to a team phone, before the platform has a number campaigns may use.

The dial checks stop every call from a number outside the 140 and 1600 series and from an
undeclared one. That is right for the people a campaign calls, and it also means a team whose
platform number is an ordinary landline cannot hear its own agent at all. A test call sets aside
only those caller-ID checks (and WhatsApp template approval, see WAIVED_CHECKS), and only

* outside production (the settings refuse REACHLOOP_TEST_CALL_NUMBERS there),
* to a number on REACHLOOP_TEST_CALL_NUMBERS, the team's own phones,
* from the platform's number, one call per command, started by a person.

Everything else is the real path. The campaign's draft must pass every other publish check, so the
agent has approved knowledge. The call goes on a separate archived campaign, "[test] <name>", with
its own versions and contact, so the real campaign's versions, contacts and results stay
untouched. The agent gets the instructions, tools, token and result webhook of a real call, and a
number that asked not to be called is never rung, test or not.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.config import Settings
from reachloop.db.models import CallAttempt, OptOut
from reachloop.db.session import Database
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.phone import PhoneError, normalize_phone
from reachloop.security.crypto import keyed_hash
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.calls import CallReport, CallService
from reachloop.services.campaign_copies import (
    archived_copy,
    campaign_contact,
    contact_for_phone,
    snapshot_version,
)
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import Actor, KeyRing, audit, conflict, invalid
from reachloop.services.dialler import STALE_AFTER, DialJob, Dispatcher, DispatchError
from reachloop.services.holds import holds

TESTER = Actor("system", "test-call", "owner")
TEST_PREFIX = "[test] "

# What a test call sets aside: the platform number's series and declaration, the workspace's A2P
# declaration, and WhatsApp template approval (follow-ups come after the call; Meta refuses an
# unapproved template anyway). Every other publish check still applies.
WAIVED_CHECKS = frozenset(
    {
        "a2p_not_declared",
        "caller_id_not_declared",
        "caller_id_series_mismatch",
        "whatsapp_template_not_approved",
    }
)


@dataclass(frozen=True)
class TestCall:
    __test__ = False  # not a pytest test class

    attempt_id: uuid.UUID
    test_campaign_id: uuid.UUID
    version: int
    to_masked: str


def allowed_numbers(settings: Settings) -> frozenset[str]:
    """REACHLOOP_TEST_CALL_NUMBERS as E.164 numbers. Raises ValueError for one that is not a number."""
    raw = settings.test_call_numbers or ""
    try:
        return frozenset(
            normalize_phone(part.strip(), settings.default_phone_region).e164
            for part in raw.split(",")
            if part.strip()
        )
    except PhoneError as exc:
        raise ValueError(
            f"REACHLOOP_TEST_CALL_NUMBERS holds a value that is not a phone number: {exc}"
        ) from exc


class TestCallService:
    __test__ = False  # not a pytest test class

    def __init__(
        self,
        settings: Settings,
        db: Database,
        keyring: KeyRing,
        calls: CallService,
        agent_calls: AgentCallService,
        campaigns: CampaignService,
        dispatcher: Dispatcher,
    ) -> None:
        self._settings = settings
        self._db = db
        self._keyring = keyring
        self._calls = calls
        self._agent_calls = agent_calls
        self._campaigns = campaigns
        self._dispatcher = dispatcher

    async def place(
        self,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        phone: str,
        name: str | None,
        now: datetime,
    ) -> TestCall:
        settings = self._settings
        if settings.env == "prod":
            raise conflict("test_calls_disabled", "Test calls are for development only.")
        if not settings.platform_caller_number:
            raise conflict("no_platform_number", "Set REACHLOOP_PLATFORM_CALLER_NUMBER first.")
        try:
            to = normalize_phone(phone, settings.default_phone_region)
        except PhoneError as exc:
            raise invalid("phone_invalid", str(exc)) from exc
        if to.e164 not in allowed_numbers(settings):
            raise conflict(
                "number_not_allowed",
                f"{to.masked} is not in REACHLOOP_TEST_CALL_NUMBERS. "
                "Test calls ring only the team's own phones.",
            )

        async with self._db.tenant(workspace_id) as session:
            if (await holds(session, workspace_id)).no_calls:
                raise conflict("calls_held", "Calling is paused by the platform; a test call waits too.")
            source = await self._campaigns.get(session, campaign_id)
            if source.name.startswith(TEST_PREFIX):
                raise invalid("test_campaign", "Name the real campaign, not its test copy.")
            spec_json = CampaignSpec.model_validate(
                {**source.draft_spec, "caller_id_ids": []}  # always from the platform's number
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
                    "Fix the campaign's draft first; a test call checks everything but the calling number.",
                    [{"code": f.code, "message": f.message} for f in failures],
                )

            phone_hash = keyed_hash(to.e164, settings.phone_hash_key_bytes)
            if await session.scalar(
                select(exists().where(OptOut.phone_hash == phone_hash, OptOut.reversed_at.is_(None)))
            ):
                raise conflict(
                    "opted_out", f"{to.masked} asked not to be called; it is not rung, test or not."
                )

            test = await archived_copy(session, source, TEST_PREFIX)
            version = await snapshot_version(session, test, source, spec_json, TESTER)
            contact = await contact_for_phone(
                session,
                self._keyring,
                workspace_id,
                e164=to.e164,
                last4=to.last4,
                phone_hash=phone_hash,
                name=name,
            )
            await self._clear_stale(session, workspace_id, test.id, spec, now)
            link = await campaign_contact(session, workspace_id, test.id, contact.id)
            if link.status == "stopped":
                raise conflict("contact_stopped", f"{to.masked} is stopped in the test campaign.")
            link.status, link.next_eligible_at = "pending", None

            attempt = await self._calls.open_attempt(
                session, workspace_id, campaign_id=test.id, contact_id=contact.id, now=now
            )
            token = self._agent_calls.token_for(attempt, spec, now=now)
            context = await self._agent_calls.context(session, attempt.id, now=now)
            audit(
                session,
                workspace_id,
                TESTER,
                "call.test_call_started",
                target_type="call_attempt",
                target_id=attempt.id,
                data={"campaign_id": str(campaign_id), "test_campaign_id": str(test.id), "version": version},
            )
            job = DialJob(workspace_id, attempt.id, token, context)

        # Placed after the attempt is committed, so the agent's tools and Sarvam's result find it.
        try:
            await self._dispatcher.dispatch(job)
        except DispatchError:
            async with self._db.tenant(workspace_id) as session:
                await self._calls.record_result(
                    session,
                    TESTER,
                    workspace_id,
                    job.attempt_id,
                    CallReport(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=now),
                    now=now,
                )
            raise
        return TestCall(job.attempt_id, test.id, version, to.masked)

    async def _clear_stale(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        spec: CampaignSpec,
        now: datetime,
    ) -> None:
        """No dialler sweeps the test campaign: close earlier test calls that never reported, and
        refuse while one may still be ringing."""
        cutoff = now - (timedelta(seconds=spec.calling.hard_stop_seconds) + STALE_AFTER)
        live = select(CallAttempt.id).where(
            CallAttempt.campaign_id == campaign_id, CallAttempt.system_outcome.is_(None)
        )
        if await session.scalar(
            select(func.count()).select_from(live.where(CallAttempt.started_at >= cutoff).subquery())
        ):
            raise conflict(
                "test_call_in_progress",
                "A test call on this campaign has not reported yet. Wait for it to end and try again.",
            )
        for attempt_id in (await session.scalars(live)).all():
            await self._calls.record_result(
                session,
                TESTER,
                workspace_id,
                attempt_id,
                CallReport(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=now, swept=True),
                now=now,
            )
