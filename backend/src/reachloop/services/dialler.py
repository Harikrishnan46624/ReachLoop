"""Campaign runs and the dialler.

A run is started by a person: that is the approval step before any call is placed. The dialler
then works through running campaigns in every workspace. Each tick it

* marks attempts whose agent never reported as platform failures, so no contact stays stuck;
* pauses a run when credits run low, when people ask not to be called more than usual, or when
  the calling provider refuses the platform's account;
* picks contacts due now, newest enquiries and requested callbacks first, runs the full dial
  check on each, opens an attempt for the ones allowed, builds the agent's context for it, and
  asks Sarvam Voice Agents to place the call.

New calls ramp up a few per tick (dial_starts_per_tick), within the campaign's, the platform's
and the provider's concurrency limits. Dispatch happens after the attempt is committed, so the
agent's tool calls and Sarvam's result always find it.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import exists, func, select, text, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.agent.behaviour import voices_for
from reachloop.agent.contract import AgentContext
from reachloop.channels.sarvam_voice import SarvamCallError, SarvamVoiceClient
from reachloop.config import Settings
from reachloop.db.models import (
    CallAttempt,
    Campaign,
    CampaignContact,
    CampaignRun,
    CampaignVersion,
    ConsentRecord,
    Contact,
    JourneyJob,
    KnowledgeSet,
    OptOut,
)
from reachloop.db.session import Database
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.campaigns.spec import CampaignSpec, FirstTouchMode
from reachloop.domain.compliance.eligibility import evaluate_dial
from reachloop.domain.compliance.windows import band_at, next_band_start
from reachloop.domain.experiments import variant_for
from reachloop.observability.logs import log_context
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.billing import balance
from reachloop.services.calls import CallReport, CallService
from reachloop.services.common import Actor, audit, conflict, not_found
from reachloop.services.dial_facts import dialing_number, load_dial_facts, platform_number
from reachloop.services.engagement import replied_since

logger = logging.getLogger("reachloop.dialler")

DIALLER = Actor("system", "dialler", "owner")
# An attempt with no result this long after it started lost its agent.
STALE_AFTER = timedelta(minutes=10)
RETRY_BLOCKED_AFTER = timedelta(hours=1)
FIRST_TOUCHES_PER_TICK = 100
# How long a call_only_if_asked run stays open after its last message, for "call me" taps.
ASK_WINDOW = timedelta(days=7)
SPIKE_MIN_ANSWERED = 50
SPIKE_RATE = Decimal("0.02")  # more than 2 in 100 answered calls ending in "do not call"


# --- Runs -------------------------------------------------------------------------------------


class RunService:
    def __init__(self, settings: Settings) -> None:
        self._min_balance = Decimal(settings.min_credit_balance_inr)
        self._platform_number = platform_number(settings)

    async def runs(self, session: AsyncSession, campaign_id: uuid.UUID) -> list[CampaignRun]:
        return list(
            await session.scalars(
                select(CampaignRun)
                .where(CampaignRun.campaign_id == campaign_id)
                .order_by(CampaignRun.started_at.desc())
            )
        )

    async def _active(self, session: AsyncSession, campaign_id: uuid.UUID) -> CampaignRun | None:
        return await session.scalar(
            select(CampaignRun)
            .where(CampaignRun.campaign_id == campaign_id, CampaignRun.status.in_(("running", "paused")))
            .with_for_update()
        )

    async def start(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        now: datetime,
    ) -> CampaignRun:
        """Start calling. Everything the calls depend on is checked first."""
        campaign = await session.scalar(select(Campaign).where(Campaign.id == campaign_id).with_for_update())
        if campaign is None:
            raise not_found("Campaign")
        if campaign.current_version is None:
            raise conflict("campaign_not_published", "Publish the campaign before starting calls.")
        if await self._active(session, campaign_id) is not None:
            raise conflict("run_active", "This campaign is already running or paused.")
        version = await session.scalar(
            select(CampaignVersion).where(
                CampaignVersion.campaign_id == campaign_id,
                CampaignVersion.version == campaign.current_version,
            )
        )
        assert version is not None
        spec = CampaignSpec.model_validate(version.spec)
        await self._check_ready(session, workspace_id, spec)

        run = CampaignRun(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            campaign_version_id=version.id,
            status="running",
            started_by=actor.ref,
            started_at=now,
        )
        session.add(run)
        campaign.status = "running"
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "campaign_run.started",
            target_type="campaign",
            target_id=campaign_id,
            data={"run_id": str(run.id), "version": campaign.current_version},
        )
        return run

    async def _check_ready(self, session: AsyncSession, workspace_id: uuid.UUID, spec: CampaignSpec) -> None:
        number = await dialing_number(session, spec, self._platform_number)
        if number is None or not number.declared:
            raise conflict(
                "caller_id_not_ready",
                "Attach an active, declared caller ID to the campaign, or attach none to call from "
                "the platform's number once it is set up and declared.",
            )
        if spec.knowledge.knowledge_set_id is not None:
            knowledge = await session.get(KnowledgeSet, spec.knowledge.knowledge_set_id)
            if knowledge is None or knowledge.status != "approved":
                raise conflict("knowledge_not_approved", "Approve the campaign's knowledge set first.")
        try:
            voices_for(spec)
        except LookupError as exc:
            raise conflict("voice_unknown", str(exc)) from exc
        if await balance(session, workspace_id) < self._min_balance:
            raise conflict("credits_low", f"Top up credits: calling needs at least ₹{self._min_balance}.")

    async def pause(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        reason: str,
        now: datetime,
    ) -> CampaignRun:
        run = await self._active(session, campaign_id)
        if run is None or run.status != "running":
            raise conflict("run_not_running", "This campaign is not running.")
        await pause_run(session, actor, run, reason=reason, now=now)
        return run

    async def resume(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        now: datetime,
    ) -> CampaignRun:
        run = await self._active(session, campaign_id)
        if run is None or run.status != "paused":
            raise conflict("run_not_paused", "This campaign is not paused.")
        _, spec = await _current_spec(session, campaign_id)
        await self._check_ready(session, workspace_id, spec)
        run.status, run.paused_at, run.pause_reason = "running", None, None
        await _set_campaign_status(session, campaign_id, "running")
        audit(
            session,
            workspace_id,
            actor,
            "campaign_run.resumed",
            target_type="campaign",
            target_id=campaign_id,
            data={"run_id": str(run.id)},
        )
        return run

    async def stop(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        now: datetime,
    ) -> CampaignRun:
        run = await self._active(session, campaign_id)
        if run is None:
            raise conflict("run_not_active", "This campaign is not running or paused.")
        run.status, run.completed_at = "stopped", now
        await _set_campaign_status(session, campaign_id, "published")
        audit(
            session,
            workspace_id,
            actor,
            "campaign_run.stopped",
            target_type="campaign",
            target_id=campaign_id,
            data={"run_id": str(run.id)},
        )
        return run


async def pause_run(
    session: AsyncSession, actor: Actor, run: CampaignRun, *, reason: str, now: datetime
) -> None:
    run.status, run.paused_at, run.pause_reason = "paused", now, reason[:200]
    await _set_campaign_status(session, run.campaign_id, "paused")
    audit(
        session,
        run.workspace_id,
        actor,
        "campaign_run.paused",
        target_type="campaign",
        target_id=run.campaign_id,
        data={"run_id": str(run.id), "reason": reason[:200]},
    )


async def _set_campaign_status(session: AsyncSession, campaign_id: uuid.UUID, status: str) -> None:
    campaign = await session.get(Campaign, campaign_id)
    if campaign is not None:
        campaign.status = status


async def _current_spec(
    session: AsyncSession, campaign_id: uuid.UUID
) -> tuple[CampaignVersion, CampaignSpec]:
    version = await session.scalar(
        select(CampaignVersion)
        .join(Campaign, Campaign.id == CampaignVersion.campaign_id)
        .where(Campaign.id == campaign_id, CampaignVersion.version == Campaign.current_version)
    )
    if version is None:
        raise conflict("campaign_not_published", "The campaign has no published version.")
    return version, CampaignSpec.model_validate(version.spec)


# --- Dispatch ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class DialJob:
    workspace_id: uuid.UUID
    attempt_id: uuid.UUID
    token: str  # lets the agent act on this attempt only; Sarvam's result carries it back
    context: AgentContext


class DispatchError(Exception):
    def __init__(self, message: str, *, account_refused: bool = False) -> None:
        super().__init__(message)
        self.account_refused = account_refused


class Dispatcher(Protocol):
    async def dispatch(self, job: DialJob) -> None:
        """Place the call for the attempt. Raises DispatchError if it was not placed."""
        ...


@dataclass
class RecordingDispatcher:
    """Development and test stand-in: records the jobs it would have started."""

    jobs: list[DialJob] = field(default_factory=list)
    fail: bool = False
    account_refused: bool = False

    async def dispatch(self, job: DialJob) -> None:
        if self.fail:
            raise DispatchError("dispatch refused", account_refused=self.account_refused)
        self.jobs.append(job)
        logger.info(
            "recorded dial job for attempt %s (no agent started)",
            job.attempt_id,
            extra={"event": "call.recorded_only"},
        )


class SarvamDispatcher:
    """Asks Sarvam Voice Agents to place each call from its agent app.

    Sarvam dials from the caller number on its telephony connection, runs the conversation,
    reaches the agent API for every tool call with the attempt's token, and posts the result to
    /v1/webhooks/sarvam/calls when the call ends.
    """

    def __init__(self, client: SarvamVoiceClient) -> None:
        self._client = client

    async def dispatch(self, job: DialJob) -> None:
        try:
            await self._client.place_call(job.context, job.token)
        except SarvamCallError as exc:
            raise DispatchError(str(exc), account_refused=exc.account_refused) from exc

    async def close(self) -> None:
        await self._client.aclose()


# --- The dialler ------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunRef:
    run_id: uuid.UUID
    workspace_id: uuid.UUID
    campaign_id: uuid.UUID
    status: str
    # The workspace is suspended or calls are paused platform-wide: sweep it, start nothing.
    held: bool = False


@dataclass
class TickReport:
    runs: int = 0
    dispatched: int = 0
    dispatch_failures: int = 0
    stale: int = 0
    paused: list[str] = field(default_factory=list)
    completed: int = 0
    closed_contacts: int = 0


def _run_context(run: RunRef) -> contextlib.AbstractContextManager[dict[str, Any]]:
    return log_context(run_id=run.run_id, workspace_id=run.workspace_id, campaign_id=run.campaign_id)


class Dialler:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        calls: CallService,
        agent_calls: AgentCallService,
        dispatcher: Dispatcher,
        clock: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._db = db
        self._calls = calls
        self._agent_calls = agent_calls
        self._dispatcher = dispatcher
        self._clock = clock
        self._min_balance = Decimal(settings.min_credit_balance_inr)
        self._platform_number = platform_number(settings)
        self._turn = 0

    async def _runs(self) -> list[RunRef]:
        async with self._db.unscoped() as session:
            rows = (await session.execute(text("SELECT * FROM dialler_runs()"))).all()
        return [
            RunRef(r.run_id, r.run_workspace_id, r.run_campaign_id, r.run_status, bool(r.run_held))
            for r in rows
        ]

    async def tick(self) -> TickReport:
        report = TickReport()
        runs = await self._runs()
        report.runs = len(runs)
        active_total = 0
        for run in runs:
            with _run_context(run):
                try:
                    active_total += await self._sweep(run, report)
                except Exception:  # noqa: BLE001  one broken campaign must not stop the others
                    logger.exception(
                        "sweeping run %s failed", run.run_id, extra={"event": "dialler.sweep_error"}
                    )

        budget = min(
            self._settings.dial_starts_per_tick, self._settings.platform_max_concurrent_calls - active_total
        )
        running = [run for run in runs if run.status == "running" and not run.held]
        if running:
            # Rotate the starting campaign so a large campaign cannot take every slot every tick.
            start = self._turn % len(running)
            running = running[start:] + running[:start]
            self._turn += 1
        for index, run in enumerate(running):
            if budget <= 0:
                break
            share = max(1, budget // (len(running) - index))
            with _run_context(run):
                try:
                    jobs = await self._plan(run, share, report)
                except Exception:  # noqa: BLE001
                    logger.exception(
                        "planning run %s failed", run.run_id, extra={"event": "dialler.plan_error"}
                    )
                    continue
                budget -= len(jobs)
                for position, job in enumerate(jobs):
                    if await self._dispatch(job, report):
                        await self._hold(run, jobs[position + 1 :], report)
                        break
        if report.dispatched or report.stale or report.paused or report.completed:
            logger.info("dialler tick: %s", report, extra={"event": "dialler.tick", **asdict(report)})
        return report

    async def _sweep(self, run: RunRef, report: TickReport) -> int:
        """Fail attempts whose agent went silent; return the attempts still live."""
        now = self._clock()
        async with self._db.tenant(run.workspace_id) as session:
            _, spec = await _current_spec(session, run.campaign_id)
            cutoff = now - (timedelta(seconds=spec.calling.hard_stop_seconds) + STALE_AFTER)
            stale = (
                await session.scalars(
                    select(CallAttempt.id).where(
                        CallAttempt.campaign_id == run.campaign_id,
                        CallAttempt.system_outcome.is_(None),
                        CallAttempt.started_at < cutoff,
                    )
                )
            ).all()
            for attempt_id in stale:
                await self._calls.record_result(
                    session,
                    DIALLER,
                    run.workspace_id,
                    attempt_id,
                    CallReport(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=now, swept=True),
                    now=now,
                )
            report.stale += len(stale)
            return await self._live(session, run.campaign_id)

    @staticmethod
    async def _live(session: AsyncSession, campaign_id: uuid.UUID) -> int:
        return (
            await session.scalar(
                select(func.count())
                .select_from(CallAttempt)
                .where(CallAttempt.campaign_id == campaign_id, CallAttempt.system_outcome.is_(None))
            )
            or 0
        )

    async def _plan(self, ref: RunRef, share: int, report: TickReport) -> list[DialJob]:
        now = self._clock()
        jobs: list[DialJob] = []
        async with self._db.tenant(ref.workspace_id) as session:
            run = await session.scalar(
                select(CampaignRun).where(CampaignRun.id == ref.run_id).with_for_update(skip_locked=True)
            )
            if run is None or run.status != "running":
                return []  # another dialler holds it, or a person just paused it
            _, spec = await _current_spec(session, run.campaign_id)

            if await balance(session, run.workspace_id) < self._min_balance:
                await pause_run(session, DIALLER, run, reason="credits_exhausted", now=now)
                report.paused.append("credits_exhausted")
                return []
            if await self._opt_out_spike(session, run):
                await pause_run(session, DIALLER, run, reason="opt_out_spike", now=now)
                report.paused.append("opt_out_spike")
                return []
            if spec.first_touch is not None:
                # WhatsApp before any call; it goes out in message hours, whatever the calling hours.
                await self._first_touches(session, run, spec, now)
            if band_at(now, spec.calling) is None:
                return []  # outside the campaign's calling hours

            free = min(share, spec.calling.max_concurrent_calls - await self._live(session, run.campaign_id))
            if free <= 0:
                return []
            # A person can be in several campaigns. A call of theirs that may still be going on,
            # in any of them, keeps them from being rung again until it has a result.
            live_since = now - (timedelta(seconds=spec.calling.hard_stop_seconds) + STALE_AFTER)
            on_a_call = (CallAttempt.system_outcome.is_(None), CallAttempt.started_at >= live_since)
            touched = (
                (CampaignContact.first_touch_at.is_not(None))
                | (CampaignContact.attempts > 0)
                | (CampaignContact.callback_at.is_not(None))
                if spec.first_touch is not None
                else true()
            )
            rows = (
                await session.execute(
                    select(CampaignContact, Contact)
                    .join(Contact, Contact.id == CampaignContact.contact_id)
                    .where(
                        CampaignContact.campaign_id == run.campaign_id,
                        CampaignContact.status == "pending",
                        (CampaignContact.next_eligible_at.is_(None))
                        | (CampaignContact.next_eligible_at <= now),
                        ~exists().where(CallAttempt.contact_id == Contact.id, *on_a_call),
                        touched,
                    )
                    .order_by(
                        # Times people asked for, then retries the team asked for, then the rest.
                        CampaignContact.callback_at.is_(None),
                        CampaignContact.retry_requested_at.is_(None),
                        Contact.enquiry_at.desc().nulls_last(),
                        CampaignContact.created_at,
                    )
                    .limit(free * 5)
                    .with_for_update(of=(CampaignContact, Contact), skip_locked=True, key_share=True)
                )
            ).all()
            if not rows:
                await self._complete_if_done(session, run, spec, now, report)
                return []
            # Asked again now that these people are locked: another dialler may have opened a
            # call for one of them while the query above ran.
            busy = set(
                await session.scalars(
                    select(CallAttempt.contact_id).where(
                        CallAttempt.contact_id.in_([contact.id for _, contact in rows]), *on_a_call
                    )
                )
            )
            rows = [row for row in rows if row[1].id not in busy]

            number = await dialing_number(session, spec, self._platform_number)
            requested = frozenset(
                contact.id
                for link, contact in rows
                if link.callback_at is not None and link.callback_at <= now
            )
            facts = await load_dial_facts(
                session, spec, [tuple(r) for r in rows], now=now, number=number, requested_callbacks=requested
            )
            for link, contact in rows:
                if (
                    spec.first_touch is not None
                    and link.first_touch_at is not None
                    and contact.id not in requested
                    and await replied_since(session, contact.id, link.first_touch_at)
                ):
                    # They answered the WhatsApp message: the conversation looks after them, no call.
                    link.status, link.final_outcome, link.next_eligible_at = (
                        "done",
                        "replied_on_whatsapp",
                        None,
                    )
                    report.closed_contacts += 1
                    continue
                decision = evaluate_dial(facts[contact.id], now)
                if decision.allowed:
                    if len(jobs) >= free:
                        continue
                    if spec.experiment is not None and link.variant is None:
                        link.variant = variant_for(spec.experiment, run.campaign_id, contact.id)
                    attempt = await self._calls.open_attempt(
                        session, run.workspace_id, campaign_id=run.campaign_id, contact_id=contact.id, now=now
                    )
                    token = self._agent_calls.token_for(attempt, spec, now=now)
                    context = await self._agent_calls.context(session, attempt.id, now=now)
                    jobs.append(DialJob(run.workspace_id, attempt.id, token, context))
                elif decision.permanently_blocked:
                    link.status = "stopped" if facts[contact.id].opted_out else "done"
                    link.final_outcome = f"blocked_{decision.blocks[0].value}"[:40]
                    link.next_eligible_at = link.retry_requested_at = None
                    report.closed_contacts += 1
                else:
                    asked = contact.id in requested or link.retry_requested_at is not None
                    exclude = () if asked else link.tried_bands
                    later = next_band_start(now + timedelta(minutes=1), spec.calling, exclude=exclude)
                    link.next_eligible_at = later or now + RETRY_BLOCKED_AFTER
        return jobs

    async def _first_touches(
        self, session: AsyncSession, run: CampaignRun, spec: CampaignSpec, now: datetime
    ) -> int:
        """Open with the campaign's WhatsApp template for people not yet contacted.

        People with a WhatsApp opt-in get the template; the call waits `wait_minutes`, and does not
        happen at all if they reply (call_if_no_reply), or happens only if they tap "call me"
        (call_only_if_asked). People without an opt-in are called as usual, or left out when the
        campaign calls only those who ask.
        """
        touch = spec.first_touch
        assert touch is not None
        version, _ = await _current_spec(session, run.campaign_id)
        rows = (
            await session.execute(
                select(CampaignContact, Contact)
                .join(Contact, Contact.id == CampaignContact.contact_id)
                .where(
                    CampaignContact.campaign_id == run.campaign_id,
                    CampaignContact.status == "pending",
                    CampaignContact.first_touch_at.is_(None),
                    CampaignContact.attempts == 0,
                    CampaignContact.callback_at.is_(None),
                )
                .order_by(Contact.enquiry_at.desc().nulls_last(), CampaignContact.created_at)
                .limit(FIRST_TOUCHES_PER_TICK)
                .with_for_update(of=CampaignContact, skip_locked=True)
            )
        ).all()
        if not rows:
            return 0
        reachable = await whatsapp_reachable(session, [contact for _, contact in rows], now)
        sent = 0
        for link, contact in rows:
            if spec.experiment is not None and link.variant is None:
                link.variant = variant_for(spec.experiment, run.campaign_id, contact.id)
            link.first_touch_at = now
            if contact.id in reachable:
                await queue_first_touch(session, run, version.id, link, touch.template, now)
                sent += 1
                if touch.mode is FirstTouchMode.CALL_IF_NO_REPLY:
                    link.next_eligible_at = now + timedelta(minutes=touch.wait_minutes)
                else:
                    link.status, link.final_outcome = "done", "whatsapp_first_touch"
            elif touch.mode is FirstTouchMode.CALL_ONLY_IF_ASKED:
                link.status, link.final_outcome = "done", "no_whatsapp_opt_in"
        return sent

    async def _opt_out_spike(self, session: AsyncSession, run: CampaignRun) -> bool:
        row = (
            await session.execute(
                select(
                    func.count().filter(CallAttempt.answered_at.is_not(None)),
                    func.count().filter(CallAttempt.system_outcome == SystemOutcome.DO_NOT_CALL.value),
                ).where(CallAttempt.campaign_id == run.campaign_id, CallAttempt.started_at >= run.started_at)
            )
        ).one()
        answered, do_not_call = int(row[0]), int(row[1])
        return answered >= SPIKE_MIN_ANSWERED and Decimal(do_not_call) / answered > SPIKE_RATE

    async def _complete_if_done(
        self, session: AsyncSession, run: CampaignRun, spec: CampaignSpec, now: datetime, report: TickReport
    ) -> None:
        open_links = await session.scalar(
            select(func.count())
            .select_from(CampaignContact)
            .where(
                CampaignContact.campaign_id == run.campaign_id,
                CampaignContact.status.in_(("pending", "in_progress")),
            )
        )
        if open_links:
            return
        if spec.first_touch is not None and spec.first_touch.mode is FirstTouchMode.CALL_ONLY_IF_ASKED:
            # People who got the message may still tap "call me": keep the run open while that tap
            # would still count as consent to be called.
            last_touch = await session.scalar(
                select(func.max(CampaignContact.first_touch_at)).where(
                    CampaignContact.campaign_id == run.campaign_id
                )
            )
            if last_touch is not None and now - last_touch < ASK_WINDOW:
                return
        run.status, run.completed_at = "completed", now
        await _set_campaign_status(session, run.campaign_id, "completed")
        audit(
            session,
            run.workspace_id,
            DIALLER,
            "campaign_run.completed",
            target_type="campaign",
            target_id=run.campaign_id,
            data={"run_id": str(run.id)},
        )
        report.completed += 1

    async def _hold(self, ref: RunRef, unsent: list[DialJob], report: TickReport) -> None:
        """Pause a run the provider will not place calls for; a person resumes it once that is fixed."""
        for job in unsent:
            await self._not_placed(job)
        now = self._clock()
        async with self._db.tenant(ref.workspace_id) as session:
            run = await session.scalar(
                select(CampaignRun).where(CampaignRun.id == ref.run_id).with_for_update()
            )
            if run is None or run.status != "running":
                return
            # The workspace sees this reason: it names neither the provider nor its own credits.
            await pause_run(session, DIALLER, run, reason="calling_service_unavailable", now=now)
        report.paused.append("calling_service_unavailable")
        logger.error(
            "run %s paused: the calling provider refused the account",
            ref.run_id,
            extra={"event": "dialler.account_refused"},
        )

    async def _not_placed(self, job: DialJob) -> None:
        """Close an attempt no call was placed for, without using one of the contact's attempts."""
        now = self._clock()
        async with self._db.tenant(job.workspace_id) as session:
            await self._calls.record_result(
                session,
                DIALLER,
                job.workspace_id,
                job.attempt_id,
                CallReport(system_outcome=SystemOutcome.PLATFORM_FAILURE, ended_at=now),
                now=now,
            )

    async def _dispatch(self, job: DialJob, report: TickReport) -> bool:
        """Place the call. True when the provider refused the account."""
        with log_context(attempt_id=job.attempt_id, workspace_id=job.workspace_id):
            return await self._dispatch_one(job, report)

    async def _dispatch_one(self, job: DialJob, report: TickReport) -> bool:
        try:
            await self._dispatcher.dispatch(job)
            report.dispatched += 1
            logger.info("call placed for attempt %s", job.attempt_id, extra={"event": "call.dispatched"})
        except DispatchError as exc:
            report.dispatch_failures += 1
            logger.error(
                "dispatch failed for attempt %s: %s",
                job.attempt_id,
                exc,
                extra={"event": "call.dispatch_failed", "reason": str(exc)},
            )
            await self._not_placed(job)
            return exc.account_refused
        return False


# --- First touch -------------------------------------------------------------------------------


async def whatsapp_reachable(session: AsyncSession, contacts: list[Contact], now: datetime) -> set[uuid.UUID]:
    """The contacts a WhatsApp template may go to: an unexpired opt-in, not opted out, valid."""
    ids = [c.id for c in contacts if c.invalid_reason is None and c.opted_out_at is None]
    if not ids:
        return set()
    opted_in = set(
        await session.scalars(
            select(ConsentRecord.contact_id).where(
                ConsentRecord.contact_id.in_(ids),
                ConsentRecord.channel == "whatsapp",
                (ConsentRecord.expires_at.is_(None)) | (ConsentRecord.expires_at > now),
            )
        )
    )
    hashes = {c.phone_hash: c.id for c in contacts if c.id in opted_in}
    blocked = set(
        await session.scalars(
            select(OptOut.phone_hash).where(OptOut.phone_hash.in_(list(hashes)), OptOut.reversed_at.is_(None))
        )
    )
    return {cid for h, cid in hashes.items() if h not in blocked}


async def queue_first_touch(
    session: AsyncSession,
    run: CampaignRun,
    version_id: uuid.UUID,
    link: CampaignContact,
    template: str,
    now: datetime,
) -> None:
    """The first-touch message, as a playbook WhatsApp step the journey worker sends."""
    await session.execute(
        insert(JourneyJob)
        .values(
            workspace_id=run.workspace_id,
            contact_id=link.contact_id,
            campaign_id=run.campaign_id,
            campaign_version_id=version_id,
            kind="playbook_step",
            step={
                "trigger": "first_touch",
                "sub_label": None,
                "index": 0,
                "action": "send_whatsapp",
                "template": template,
                "anchor": "outcome",
                "task_due_at": None,
            },
            idempotency_key=f"playbook:first_touch:{link.id}:0",
            run_at=now,
        )
        .on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
    )
