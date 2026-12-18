"""Run due journey jobs: analyse finished calls and carry out playbook steps.

A worker leases due jobs with claim_journey_jobs(), then runs each inside its own workspace.
Handlers finish their job in the same transaction as their last write, so a crash either
leaves the job to run again or leaves it done, never half done. Two steps reach outside the
database and cannot share its transaction:

- Analysis calls the language model between two transactions. A second run finds the outcome
  already recorded and stops.
- A WhatsApp send stores the message as queued before calling the provider. If a run dies after
  that point, the next run cannot know whether the provider accepted the message, so it marks the
  delivery unknown for a person to check instead of risking a duplicate. Messages are at most once.

A whatsapp_reply job sends the conversation's answer to a person's own message (services/
conversations.py): one or more session messages, each at most once in the same way, and only
while the 24-hour service window that message opened is still open. Before its first message goes
out it marks the person's newest WhatsApp message read, so they see blue ticks; an assistant turn
does so as it starts, with "typing..." while the model writes (REACHLOOP_WHATSAPP_READ_RECEIPTS).

An assistant_turn job runs the WhatsApp assistant (services/assistant.py) in three steps: prepare
in one transaction, ask the model outside any transaction, apply in a second one. Its model usage is
recorded on its own as soon as the model answers, so a retry never loses what was spent. Every
analysed call and every template sent is also written to the contact's timeline, and an analysed
call queues an assistant turn so the conversation carries on from it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.analysis.call_analyser import UNANALYSED, Analysis, CallAnalyser, placeholder_outcome
from reachloop.channels.library import LibraryTemplate, message_library
from reachloop.channels.whatsapp import (
    SESSION_CONTENT,
    ButtonsReply,
    ChannelError,
    ListReply,
    ListRow,
    ReadReceipt,
    ReplyButton,
    SessionContent,
    SessionMessage,
    TemplateMessage,
    TextReply,
    WhatsAppCredentials,
    WhatsAppSender,
    clip,
    fit,
)
from reachloop.costs.rates import rate_card
from reachloop.db.models import (
    CallAttempt,
    ConsentRecord,
    Contact,
    ContactMemory,
    ConversationTurn,
    JourneyJob,
    Message,
    OptOut,
    Outcome,
    Task,
    VisitBooking,
    VisitSlot,
    WhatsAppAccount,
    WhatsAppTemplateRecord,
)
from reachloop.db.session import Database
from reachloop.domain.calls.promises import Promise, promises_made, unbacked_promises
from reachloop.domain.calls.transcript import Transcript
from reachloop.domain.campaigns.spec import NO_SUB_LABEL, CampaignSpec, PlaybookAction
from reachloop.domain.compliance.rules import IST
from reachloop.domain.compliance.windows import best_next_band
from reachloop.domain.followups import SendFacts, next_send_time, send_blocks
from reachloop.llm.registry import model_registry
from reachloop.llm.types import Attribution, ModelCall
from reachloop.observability import tracing
from reachloop.observability.logs import log_context
from reachloop.services.assistant import (
    MODEL_ATTEMPTS,
    MODEL_RETRY_DELAY,
    Settled,
    WhatsAppAssistant,
    enqueue_turn,
)
from reachloop.services.assistant import record_usage as record_assistant_usage
from reachloop.services.billing import charge
from reachloop.services.call_times import answer_rates, answered_bands
from reachloop.services.calls import CallService, campaign_link, load_spec, masked_from_last4
from reachloop.services.common import SYSTEM, Actor, KeyRing, audit
from reachloop.services.contact_memory import MemoryConflict, content_text, memory_row, record_turn
from reachloop.services.engagement import engaged_since
from reachloop.services.followup_plans import enqueue_playbook
from reachloop.services.holds import RECHECK_AFTER, Holds, holds
from reachloop.services.inbound import record_send
from reachloop.services.lead_scores import rescore
from reachloop.services.opt_outs import block_phone_hash
from reachloop.services.usage import CostOwner, message_line, model_call_lines
from reachloop.services.whatsapp_accounts import own_credentials

logger = logging.getLogger("reachloop.journeys")


def _since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


# Free-form replies are allowed for 24 hours after the person's last message.
SERVICE_WINDOW = timedelta(hours=24)
# A call waiting for review starts no follow-up, so someone must look at it: within the hour, or
# within 15 minutes when the agent promised the family something no tool recorded.
REVIEW_DUE = timedelta(hours=1)
PROMISE_DUE = timedelta(minutes=15)
# The next action that means a person must call the family. It may be any label's.
COUNSELLOR_CALLBACK = "counsellor_callback"
INBOUND_REF = "wa-in:"  # a person's WhatsApp message on the timeline: "wa-in:<provider id>"
# A playbook step goes out free only while the window has at least this long left, so a slow
# send never lands just after it closed.
FREE_SEND_MARGIN = timedelta(minutes=10)
LEASE_SECONDS = 600  # longer than the analyser's worst case: 4 tries of 60 s plus backoff
MAX_JOB_ATTEMPTS = 8
# An analysis that fails for a retryable reason (a provider outage) is retried this many times
# before the call goes to human review with no model answer.
ANALYSIS_ATTEMPTS = 5
AGENT_ACTOR = Actor("agent", "journey-runner", "owner")
# The {{contact_name}} of a template for a contact imported without a name.
UNNAMED_CONTACT = "Parent"


class RetryLater(Exception):
    def __init__(self, reason: str, delay: timedelta | None = None) -> None:
        super().__init__(reason)
        self.delay = delay


class Defer(Exception):
    """Run again at `run_at` without using an attempt, e.g. a message due outside daytime hours."""

    def __init__(self, run_at: datetime) -> None:
        super().__init__(run_at.isoformat())
        self.run_at = run_at


def _sends_whatsapp(job: JourneyJob) -> bool:
    if job.kind in ("whatsapp_reply", "assistant_turn"):
        return True
    action = (job.step or {}).get("action")
    return job.kind == "playbook_step" and action == PlaybookAction.SEND_WHATSAPP.value


def job_backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(30 * 2 ** max(attempts - 1, 0), 3600))


@dataclass(frozen=True)
class RunnerDeps:
    db: Database
    keyring: KeyRing
    calls: CallService
    analyser: CallAnalyser
    whatsapp: WhatsAppSender
    clock: Callable[[], datetime]
    # None: typed messages are not answered by the model, and calls queue no follow-up turn.
    assistant: WhatsAppAssistant | None = None
    # Tell WhatsApp we read a person's message when we answer it: blue ticks on their phone.
    read_receipts: bool = True


class JourneyRunner:
    def __init__(self, deps: RunnerDeps, *, concurrency: int = 5) -> None:
        self._d = deps
        self._concurrency = concurrency
        self._handlers: dict[str, Callable[[JourneyJob], Awaitable[None]]] = {
            "analyse_call": self._analyse_call,
            "playbook_step": self._playbook_step,
            "whatsapp_reply": self._whatsapp_reply,
            "assistant_turn": self._assistant_turn,
        }

    # --- Scheduling ---------------------------------------------------------------------------

    async def run_due(self, limit: int = 20) -> int:
        """Lease up to `limit` due jobs and run them; return how many were leased."""
        async with self._d.db.unscoped() as session:
            rows = (
                await session.execute(
                    text("SELECT job_id, job_workspace_id FROM claim_journey_jobs(:now, :limit, :lease)"),
                    {"now": self._d.clock(), "limit": limit, "lease": LEASE_SECONDS},
                )
            ).all()
        semaphore = asyncio.Semaphore(self._concurrency)

        async def run(job_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
            async with semaphore:
                await self._run(job_id, workspace_id)

        await asyncio.gather(*(run(job_id, workspace_id) for job_id, workspace_id in rows))
        return len(rows)

    async def run_until_idle(self, max_rounds: int = 100) -> int:
        total = 0
        for _ in range(max_rounds):
            ran = await self.run_due()
            total += ran
            if ran == 0:
                break
        return total

    async def _run(self, job_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
        async with self._d.db.tenant(workspace_id) as session:
            job = await session.get(JourneyJob, job_id)
            held = await holds(session, workspace_id)
        if job is None or job.status != "running":
            return
        with log_context(
            job_id=job.id,
            job_kind=job.kind,
            job_attempt=job.attempts,
            workspace_id=job.workspace_id,
            campaign_id=job.campaign_id,
            contact_id=job.contact_id,
            attempt_id=job.call_attempt_id,
        ):
            await self._run_job(job, held)

    async def _run_job(self, job: JourneyJob, held: Holds) -> None:
        started = time.perf_counter()
        # A platform admin's hold: a suspended workspace does nothing, and while WhatsApp is paused
        # platform-wide nothing is sent. The job waits without using an attempt.
        if held.suspended or (held.whatsapp_paused and _sends_whatsapp(job)):
            reason = "held: workspace suspended" if held.suspended else "held: WhatsApp paused"
            await self._reschedule(job, self._d.clock() + RECHECK_AFTER, reason, use_attempt=False)
            return
        try:
            await self._handlers[job.kind](job)
        except Defer as deferral:
            logger.info(
                "journey job %s (%s) deferred to %s: %s",
                job.id,
                job.kind,
                deferral.run_at.isoformat(),
                deferral,
                extra={"event": "job.deferred", "run_at": deferral.run_at, "reason": str(deferral)},
            )
            await self._reschedule(job, deferral.run_at, str(deferral), use_attempt=False)
        except RetryLater as retry:
            logger.warning(
                "journey job %s (%s) will retry: %s",
                job.id,
                job.kind,
                retry,
                extra={"event": "job.retry", "reason": str(retry), "duration_ms": _since(started)},
            )
            await self._retry_or_fail(job, str(retry), retry.delay)
        except Exception as exc:  # noqa: BLE001  any failure is retried, then dead-lettered
            logger.exception(
                "journey job %s (%s) failed",
                job.id,
                job.kind,
                extra={"event": "job.error", "duration_ms": _since(started)},
            )
            await self._retry_or_fail(job, f"{type(exc).__name__}: {exc}"[:500], None)
        else:
            logger.info(
                "journey job %s (%s) ran in %d ms",
                job.id,
                job.kind,
                _since(started),
                extra={"event": "job.ran", "duration_ms": _since(started)},
            )

    async def _reschedule(self, job: JourneyJob, run_at: datetime, reason: str, *, use_attempt: bool) -> None:
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await session.get(JourneyJob, job.id, with_for_update=True)
            if row is None or row.status != "running":
                return
            row.status = "scheduled"
            row.run_at = run_at
            row.locked_until = None
            row.last_error = reason[:500]
            if not use_attempt:
                row.attempts = max(row.attempts - 1, 0)

    async def _retry_or_fail(self, job: JourneyJob, reason: str, delay: timedelta | None) -> None:
        if job.attempts < MAX_JOB_ATTEMPTS:
            run_at = self._d.clock() + (delay or job_backoff(job.attempts))
            await self._reschedule(job, run_at, reason, use_attempt=True)
            return
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await session.get(JourneyJob, job.id, with_for_update=True)
            if row is None or row.status != "running":
                return
            self._finish(row, "failed", {"error": reason[:500]})
            logger.error(
                "journey job %s (%s) gave up after %d attempts: %s",
                job.id,
                job.kind,
                job.attempts,
                reason,
                extra={"event": "job.dead", "reason": reason[:500], "attempts": job.attempts},
            )
            audit(
                session,
                job.workspace_id,
                SYSTEM,
                "journey_job.failed",
                target_type="journey_job",
                target_id=job.id,
                reason=reason[:500],
                data={"kind": job.kind, "attempts": job.attempts},
            )

    def _finish(self, job: JourneyJob, status: str, result: dict[str, Any] | None = None) -> None:
        job.status = status
        job.result = result
        job.locked_until = None
        job.finished_at = self._d.clock()

    async def _job(self, session: AsyncSession, job: JourneyJob) -> JourneyJob:
        row = await session.get(JourneyJob, job.id, with_for_update=True)
        if row is None:
            raise RuntimeError("journey job vanished")
        return row

    # --- Analysis -----------------------------------------------------------------------------

    async def _analyse_call(self, job: JourneyJob) -> None:
        assert job.call_attempt_id is not None
        async with self._d.db.tenant(job.workspace_id) as session:
            if await _outcome_exists(session, job.call_attempt_id):
                self._finish(await self._job(session, job), "done", {"note": "outcome already recorded"})
                return
            attempt = await session.get(CallAttempt, job.call_attempt_id)
            contact = await session.get(Contact, job.contact_id)
            assert attempt is not None and contact is not None
            _, spec = await load_spec(session, job.campaign_version_id)
            transcript = await self._d.calls.load_transcript(session, attempt)
            contact_values = {"contact_name": contact.name, **contact.fields}

        with tracing.trace_attributes(
            user_id=job.contact_id,
            session_id=job.contact_id,
            tags=["call-analysis"],
            metadata=_trace_metadata(job, call_attempt_id=attempt.id),
        ):
            analysis = await self._d.analyser.analyse(
                spec, transcript, contact_values, Attribution(job.workspace_id, "call_attempt", attempt.id)
            )
        if analysis.status == "failed" and analysis.retryable and job.attempts < ANALYSIS_ATTEMPTS:
            async with self._d.db.tenant(job.workspace_id) as session:
                _record_model_usage(session, job, attempt.id, analysis.calls)
            raise RetryLater(analysis.failure or "analysis failed")

        now = self._d.clock()
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await self._job(session, job)
            _record_model_usage(session, job, attempt.id, analysis.calls)
            outcome_id = await _insert_outcome(session, job, analysis)
            if outcome_id is None:
                self._finish(row, "done", {"note": "outcome already recorded"})
                return
            values = _outcome_values(analysis)
            await self._remember_call(session, job, attempt, values, outcome_id, now)
            _call_tasks(session, job, outcome_id, transcript, analysis, values, now)
            link = await campaign_link(session, job.campaign_id, job.contact_id, for_update=True)
            if values["outcome"] != UNANALYSED:
                link.final_outcome = values["outcome"]
            actioned = analysis.status == "valid"
            if actioned:
                await enqueue_playbook(
                    session,
                    workspace_id=job.workspace_id,
                    contact_id=job.contact_id,
                    campaign_id=job.campaign_id,
                    campaign_version_id=job.campaign_version_id,
                    spec=spec,
                    outcome=values["outcome"],
                    sub_label=values["sub_label"],
                    fields=values["fields"],
                    recorded_at=now,
                    source_key=str(outcome_id),
                    outcome_id=outcome_id,
                    call_attempt_id=attempt.id,
                )
                await session.execute(update(Outcome).where(Outcome.id == outcome_id).values(actioned_at=now))
                if link.status == "in_progress":
                    link.status = "done"
            audit(
                session,
                job.workspace_id,
                SYSTEM,
                "outcome.recorded",
                target_type="outcome",
                target_id=outcome_id,
                data={
                    "label": values["outcome"],
                    "sub_label": values["sub_label"],
                    "status": analysis.status,
                    "confidence": analysis.confidence,
                },
            )
            self._finish(row, "done", {"outcome_id": str(outcome_id), "status": analysis.status})
            await rescore(session, job.workspace_id, job.contact_id, now)

    async def _remember_call(
        self,
        session: AsyncSession,
        job: JourneyJob,
        attempt: CallAttempt,
        values: dict[str, Any],
        outcome_id: uuid.UUID,
        now: datetime,
    ) -> None:
        """Write the call to the contact's timeline, and let the assistant carry on from it."""
        cipher = await self._d.keyring.cipher(session, job.workspace_id)
        await record_turn(
            session,
            cipher,
            workspace_id=job.workspace_id,
            contact_id=job.contact_id,
            campaign_id=job.campaign_id,
            channel="call",
            speaker="agent",
            kind="call",
            text=_call_turn_text(values),
            at=attempt.ended_at or now,
            source_ref=f"call:{attempt.id}",
        )
        if self._d.assistant is not None and values["outcome"] != UNANALYSED:
            await enqueue_turn(
                session,
                workspace_id=job.workspace_id,
                contact_id=job.contact_id,
                campaign_id=job.campaign_id,
                campaign_version_id=job.campaign_version_id,
                step={"trigger": "call"},
                key=f"assistant:call:{attempt.id}",
                run_at=now,
                call_attempt_id=attempt.id,
                outcome_id=outcome_id,
            )

    # --- Assistant turns ----------------------------------------------------------------------

    async def _assistant_turn(self, job: JourneyJob) -> None:
        trigger = (job.step or {}).get("trigger")
        with (
            tracing.trace_attributes(
                user_id=job.contact_id,
                session_id=job.contact_id,
                tags=["whatsapp-assistant", f"trigger:{trigger or 'unknown'}"],
                metadata=_trace_metadata(job, call_attempt_id=job.call_attempt_id),
            ),
            tracing.observe("handle-assistant-turn", as_type="agent", metadata={"trigger": trigger}) as turn,
        ):
            result, reply = await self._run_assistant_turn(job, turn)
            turn.update(
                output={
                    **{k: v for k, v in (result or {}).items() if k in _TURN_OUTPUT_KEYS},
                    "reply": tracing.content(reply),
                }
            )

    async def _run_assistant_turn(
        self, job: JourneyJob, turn: tracing.Observation
    ) -> tuple[dict[str, Any] | None, str | None]:
        """The turn's result, and the reply it sent (None when it sent none)."""
        assistant = self._d.assistant
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await self._job(session, job)
            if assistant is None:
                self._finish(row, "skipped", {"skipped": "assistant_off"})
                return row.result, None
            prepared = await assistant.prepare(session, job, self._d.clock())
            if isinstance(prepared, Settled):
                self._finish(row, prepared.status, prepared.result)
                return row.result, None
        if prepared.trigger == "message":
            # Blue ticks and "typing..." while the model writes the answer.
            await self._mark_read(job.workspace_id, job.contact_id, prepared.talk.own_number, typing=True)
        # What the person said, or how the call went: the input a reviewer reads first.
        turn.update(
            input=tracing.content(prepared.event),
            metadata={"trigger": prepared.trigger, "pending_messages": len(prepared.pending)},
        )

        asked = await assistant.ask(
            prepared, Attribution(job.workspace_id, "journey_job", job.id), self._d.clock()
        )
        if asked.calls:
            async with self._d.db.tenant(job.workspace_id) as session:
                record_assistant_usage(session, job, asked.calls)
        if asked.failure and asked.retryable and job.attempts < MODEL_ATTEMPTS:
            raise RetryLater(asked.failure, MODEL_RETRY_DELAY)
        try:
            async with self._d.db.tenant(job.workspace_id) as session:
                row = await self._job(session, job)
                result = await assistant.apply(session, job, prepared, asked, self._d.clock())
                self._finish(row, "done", result)
                return result, asked.reply if result.get("sent") else None
        except MemoryConflict as exc:
            # Another turn for this person saved its notes first: start again from them.
            raise RetryLater("memory_changed", timedelta(seconds=2)) from exc

    # --- Playbook steps -----------------------------------------------------------------------

    async def _playbook_step(self, job: JourneyJob) -> None:
        action = PlaybookAction(job.step["action"])
        if job.step.get("skip_if_engaged"):
            async with self._d.db.tenant(job.workspace_id) as session:
                if await engaged_since(session, job.contact_id, job.created_at):
                    # They are already talking to us since this was planned: no nudge or recall needed.
                    self._finish(await self._job(session, job), "skipped", {"skipped": "engaged"})
                    return
        if action is PlaybookAction.SEND_WHATSAPP:
            await self._send_whatsapp(job)
            return
        now = self._d.clock()
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await self._job(session, job)
            _, spec = await load_spec(session, job.campaign_version_id)
            link = await campaign_link(session, job.campaign_id, job.contact_id, for_update=True)
            result: dict[str, Any] = {}
            status = "done"

            if action in (PlaybookAction.CREATE_TASK, PlaybookAction.HUMAN_REVIEW):
                due = job.step.get("task_due_at")
                task = Task(
                    workspace_id=job.workspace_id,
                    contact_id=job.contact_id,
                    campaign_id=job.campaign_id,
                    outcome_id=job.outcome_id,
                    kind="review" if action is PlaybookAction.HUMAN_REVIEW else "follow_up",
                    reason=_task_reason(spec, job.step, review=action is PlaybookAction.HUMAN_REVIEW),
                    due_at=datetime.fromisoformat(due) if due else now,
                    created_at=now,
                )
                session.add(task)
                await session.flush()
                result = {"task_id": str(task.id)}
            elif action in (PlaybookAction.RETRY_CALL, PlaybookAction.RECALL):
                if link.status == "stopped":
                    status, result = "skipped", {"skipped": "contact_stopped"}
                elif link.attempts >= spec.calling.max_attempts:
                    link.status = "done"
                    status, result = "skipped", {"skipped": "no_attempts_left"}
                else:
                    exclude = link.tried_bands if action is PlaybookAction.RETRY_CALL else ()
                    next_try = best_next_band(
                        now,
                        spec.calling,
                        exclude=exclude,
                        answer_rates=await answer_rates(session, now),
                        answered_bands=await answered_bands(session, job.contact_id),
                    )
                    if next_try is None:
                        link.status = "done"
                        status, result = "skipped", {"skipped": "no_band_left"}
                    else:
                        link.status, link.next_eligible_at = "pending", next_try
                        result = {"next_eligible_at": next_try.isoformat()}
            elif action is PlaybookAction.STOP_CALLING:
                if link.status != "stopped":
                    link.status, link.next_eligible_at = "done", None
            elif action is PlaybookAction.MARK_INVALID:
                contact = await session.get(Contact, job.contact_id, with_for_update=True)
                assert contact is not None
                contact.invalid_reason = str(job.step.get("trigger"))[:100]
                if link.status != "stopped":
                    link.status, link.next_eligible_at = "done", None
            elif action is PlaybookAction.BLOCK_CONTACT:
                contact = await session.get(Contact, job.contact_id)
                assert contact is not None
                _, created = await block_phone_hash(
                    session,
                    AGENT_ACTOR,
                    job.workspace_id,
                    phone_hash=contact.phone_hash,
                    masked=masked_from_last4(contact.phone_last4),
                    source="call",
                    reason="Playbook: do not call",
                    now=now,
                )
                result = {"opt_out_created": created}
            self._finish(row, status, result)

    async def _send_whatsapp(self, job: JourneyJob) -> None:
        template_name = str(job.step["template"])
        key = f"whatsapp:{job.idempotency_key}"
        now = self._d.clock()
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await self._job(session, job)
            message = await session.scalar(select(Message).where(Message.idempotency_key == key))
            if message is not None:
                if message.status != "queued":
                    self._finish(row, "done", {"message_id": str(message.id), "status": message.status})
                    return
                if message.error is None:
                    # Stored as queued, then the run died during the send: the provider may have it.
                    message.status, message.error = "failed", "delivery_unknown"
                    self._finish(row, "failed", {"error": "delivery_unknown", "message_id": str(message.id)})
                    audit(
                        session,
                        job.workspace_id,
                        SYSTEM,
                        "message.delivery_unknown",
                        target_type="message",
                        target_id=message.id,
                    )
                    return

            _, spec = await load_spec(session, job.campaign_version_id)
            declared = next((t for t in spec.whatsapp_templates if t.name == template_name), None)
            contact = await session.get(Contact, job.contact_id)
            assert contact is not None
            if declared is None:
                self._finish(row, "failed", {"error": "template_not_declared"})
                return
            if not await _booking_still_holds(session, job.step):
                # A visit booked on WhatsApp was moved or cancelled after this step was planned.
                self._finish(row, "skipped", {"skipped": "visit_changed"})
                return
            blocks = send_blocks(
                await _send_facts(session, contact, declared.name, declared.language.value, key, now)
            )
            if blocks:
                self._finish(row, "skipped", {"blocks": [b.value for b in blocks]})
                return
            send_at = next_send_time(now)
            if send_at > now:
                raise Defer(send_at)

            cipher = await self._d.keyring.cipher(session, job.workspace_id)
            phone = cipher.decrypt_text(contact.phone_ciphertext, "contact.phone")
            phone_hash = contact.phone_hash
            # The workspace's own number when it connected one; otherwise the platform's.
            own = await own_credentials(session, self._d.keyring, job.workspace_id)
            # A step planned from a WhatsApp booking carries the visit time; a call's comes from its outcome.
            fields = dict(job.step.get("fields") or {})
            if job.outcome_id is not None:
                outcome = await session.get(Outcome, job.outcome_id)
                fields = (outcome.review or {}).get("fields", outcome.fields) if outcome else {}
            parameters = _template_parameters(spec, contact, fields)
            record = await session.scalar(
                select(WhatsAppTemplateRecord).where(
                    WhatsAppTemplateRecord.name == template_name,
                    WhatsAppTemplateRecord.language == declared.language.value,
                )
            )
            # The provider rejects a send whose variables differ from the approved body: use the
            # synced body's variables, else the library's for a template from the library.
            expected = record.body_parameters if record is not None else None
            if expected is None and (known := message_library().template(template_name, declared.language)):
                expected = known.variables
            if expected is not None:
                missing = [name for name in expected if name not in parameters]
                if missing:
                    self._finish(row, "failed", {"error": "template_parameter_missing", "missing": missing})
                    return
                parameters = {name: parameters[name] for name in expected}
            # Inside a service window the person's own message opened, the same words and buttons
            # go out as a free session message instead of a paid template.
            known = message_library().template(template_name, declared.language)
            free = None
            if (
                known is not None
                and all(name in parameters for name in known.variables)
                and free_window_open(await memory_row(session, contact.id), own, now)
            ):
                free = session_version(known, parameters)
            if message is None:
                message = Message(
                    workspace_id=job.workspace_id,
                    contact_id=job.contact_id,
                    campaign_id=job.campaign_id,
                    channel="whatsapp",
                    template_name=template_name,
                    template_language=declared.language.value,
                    idempotency_key=key,
                    created_at=now,
                )
                session.add(message)
            # A retry decides again: the window may have closed since the first try.
            message.kind = "session" if free is not None else "template"
            message.error = None
            await session.flush()
            message_id = message.id
            credentials = own[1] if own is not None else None
            outbound: TemplateMessage | SessionMessage
            if free is not None:
                outbound = SessionMessage(
                    to_e164=phone, content=free, idempotency_key=key, credentials=credentials
                )
            else:
                outbound = TemplateMessage(
                    to_e164=phone,
                    template=template_name,
                    language=declared.language.value,
                    category=declared.category,
                    parameters=parameters,
                    idempotency_key=key,
                    credentials=credentials,
                )
            from_platform = own is None

        try:
            if isinstance(outbound, SessionMessage):
                receipt = await self._d.whatsapp.send_session(outbound)
            else:
                receipt = await self._d.whatsapp.send_template(outbound)
        except ChannelError as exc:
            async with self._d.db.tenant(job.workspace_id) as session:
                stored = await session.get(Message, message_id, with_for_update=True)
                assert stored is not None
                stored.error = exc.code[:200]
                if not exc.retryable:
                    stored.status = "failed"
                    self._finish(await self._job(session, job), "failed", {"error": exc.code})
            if exc.retryable:
                raise RetryLater(exc.code) from exc
            return

        async with self._d.db.tenant(job.workspace_id) as session:
            stored = await session.get(Message, message_id, with_for_update=True)
            assert stored is not None
            stored.status, stored.provider_message_id = "sent", receipt.provider_message_id
            stored.cost_inr, stored.sent_at = receipt.cost_inr, now
            if from_platform:
                # Webhooks for the shared number name no workspace; this routes them back here.
                await record_send(session, job.workspace_id, receipt.provider_message_id, phone_hash, now)
            if isinstance(outbound, SessionMessage):
                turn_text = content_text(outbound.content)
            else:
                turn_text = known.render(parameters) if known is not None else f"[template {template_name}]"
            await record_turn(
                session,
                await self._d.keyring.cipher(session, job.workspace_id),
                workspace_id=job.workspace_id,
                contact_id=job.contact_id,
                campaign_id=job.campaign_id,
                channel="whatsapp",
                speaker="system",
                kind="template",
                text=turn_text,
                at=now,
                source_ref=f"wa-out:{message_id}",
            )
            if isinstance(outbound, SessionMessage):
                # Free inside the service window: no vendor line and nothing to charge.
                self._finish(
                    await self._job(session, job),
                    "done",
                    {"message_id": str(message_id), "sent_as": "session"},
                )
                return
            session.add(
                message_line(
                    CostOwner.job(job, source_type="message", source_id=message_id),
                    declared.category,
                    cost_inr=receipt.cost_inr,
                    card=rate_card(),
                )
            )
            await charge(
                session,
                job.workspace_id,
                amount=receipt.cost_inr,
                reason=f"whatsapp:{declared.category.value}",
                ref=f"message:{message_id}",
            )
            self._finish(await self._job(session, job), "done", {"message_id": str(message_id)})

    # --- Read receipts ------------------------------------------------------------------------

    async def _mark_read(
        self, workspace_id: uuid.UUID, contact_id: uuid.UUID, own_number: str | None, *, typing: bool
    ) -> None:
        """Blue ticks on the person's newest WhatsApp message, and so on every earlier one, from the
        number they wrote to. Best effort: nothing here stops the reply."""
        if not self._d.read_receipts:
            return
        async with self._d.db.tenant(workspace_id) as session:
            ref = await session.scalar(
                select(ConversationTurn.source_ref)
                .where(
                    ConversationTurn.contact_id == contact_id,
                    ConversationTurn.channel == "whatsapp",
                    ConversationTurn.speaker == "person",
                    ConversationTurn.source_ref.startswith(INBOUND_REF),
                )
                .order_by(ConversationTurn.at.desc(), ConversationTurn.created_at.desc())
                .limit(1)
            )
            if ref is None:
                return
            credentials = None
            if own_number is not None:
                own = await own_credentials(session, self._d.keyring, workspace_id)
                if own is None or own[0].phone_number_id != own_number:
                    return  # the number they wrote to is no longer connected
                credentials = own[1]
        await self._d.whatsapp.mark_read(
            ReadReceipt(ref.removeprefix(INBOUND_REF), typing=typing, credentials=credentials)
        )

    # --- Conversation replies -----------------------------------------------------------------

    async def _whatsapp_reply(self, job: JourneyJob) -> None:
        """Send the conversation's answer, one session message at a time, each at most once."""
        step = job.step
        contents = [SESSION_CONTENT.validate_python(c) for c in step["contents"]]
        window_ends = datetime.fromisoformat(step["received_at"]) + SERVICE_WINDOW
        own_number: str | None = step.get("own_number")
        sent = 0
        marked = False  # read receipt sent for this run
        for index, content in enumerate(contents):
            key = f"{job.idempotency_key}:{index}"
            now = self._d.clock()
            async with self._d.db.tenant(job.workspace_id) as session:
                row = await self._job(session, job)
                message = await session.scalar(select(Message).where(Message.idempotency_key == key))
                if message is not None and message.status != "queued":
                    sent += 1
                    continue
                if message is not None and message.error is None:
                    # Stored as queued, then the run died during the send: the provider may have it.
                    message.status, message.error = "failed", "delivery_unknown"
                    self._finish(row, "failed", {"error": "delivery_unknown", "message_id": str(message.id)})
                    return
                contact = await session.get(Contact, job.contact_id)
                assert contact is not None
                skip = None
                if now >= window_ends:
                    skip = "service_window_closed"
                elif contact.opted_out_at is not None or await session.scalar(
                    select(
                        exists().where(OptOut.phone_hash == contact.phone_hash, OptOut.reversed_at.is_(None))
                    )
                ):
                    skip = "opted_out"
                credentials = None
                if skip is None and own_number is not None:
                    own = await own_credentials(session, self._d.keyring, job.workspace_id)
                    if own is None or own[0].phone_number_id != own_number:
                        skip = "number_disconnected"  # the reply must come from the number they wrote to
                    else:
                        credentials = own[1]
                if skip is not None:
                    self._finish(row, "skipped" if sent == 0 else "done", {"skipped": skip, "sent": sent})
                    return
                cipher = await self._d.keyring.cipher(session, job.workspace_id)
                phone = cipher.decrypt_text(contact.phone_ciphertext, "contact.phone")
                phone_hash = contact.phone_hash
                if message is None:
                    message = Message(
                        workspace_id=job.workspace_id,
                        contact_id=job.contact_id,
                        campaign_id=job.campaign_id,
                        channel="whatsapp",
                        kind="session",
                        template_name=f"reply:{step.get('label', 'answer')}"[:100],
                        idempotency_key=key,
                        created_at=now,
                    )
                    session.add(message)
                message.error = None
                await session.flush()
                message_id = message.id

            outbound = SessionMessage(
                to_e164=phone, content=content, idempotency_key=key, credentials=credentials
            )
            if not marked:
                marked = True
                await self._mark_read(job.workspace_id, job.contact_id, own_number, typing=False)
            try:
                receipt = await self._d.whatsapp.send_session(outbound)
            except ChannelError as exc:
                async with self._d.db.tenant(job.workspace_id) as session:
                    stored = await session.get(Message, message_id, with_for_update=True)
                    assert stored is not None
                    stored.error = exc.code[:200]
                    if not exc.retryable:
                        stored.status = "failed"
                        self._finish(
                            await self._job(session, job), "failed", {"error": exc.code, "sent": sent}
                        )
                if exc.retryable:
                    raise RetryLater(exc.code) from exc
                return

            async with self._d.db.tenant(job.workspace_id) as session:
                stored = await session.get(Message, message_id, with_for_update=True)
                assert stored is not None
                stored.status, stored.provider_message_id = "sent", receipt.provider_message_id
                stored.cost_inr, stored.sent_at = receipt.cost_inr, now
                if own_number is None:
                    # A tap on this reply must route back here from the shared number.
                    await record_send(session, job.workspace_id, receipt.provider_message_id, phone_hash, now)
            sent += 1

        async with self._d.db.tenant(job.workspace_id) as session:
            self._finish(await self._job(session, job), "done", {"sent": sent})


# --- Helpers ---------------------------------------------------------------------------------


def free_window_open(
    row: ContactMemory | None, own: tuple[WhatsAppAccount, WhatsAppCredentials] | None, now: datetime
) -> bool:
    """Can a playbook step go out as a free session message instead of a paid template?

    Only while the service window the person's last message opened has a while left, and only
    from the number they wrote to: the window belongs to that number.
    """
    if row is None or row.last_inbound_at is None:
        return False
    if now + FREE_SEND_MARGIN >= row.last_inbound_at + SERVICE_WINDOW:
        return False
    sending_from = own[0].phone_number_id if own is not None else None
    return row.last_inbound_number == sending_from


def session_version(template: LibraryTemplate, values: dict[str, str]) -> SessionContent:
    """A library template as a session message: the same words, and its quick replies as reply
    buttons carrying the same ids, so a tap is answered exactly as a tap on the template."""
    body = template.render(values)
    if not template.buttons:
        parts = (f"*{template.header}*" if template.header else None, body, template.footer)
        return TextReply(body=clip("\n\n".join(p for p in parts if p), 4096))
    if len(template.buttons) <= 3:
        return ButtonsReply(
            header=template.header,
            body=clip(body, 1024),
            footer=template.footer,
            buttons=tuple(ReplyButton(id=b.payload, title=fit(b.text, 20)) for b in template.buttons),
        )
    # More than three quick replies: a template shows them behind "See all options"; a session
    # message shows them as a list.
    return ListReply(
        header=template.header,
        body=clip(body, 4096),
        footer=template.footer,
        button="See all options",
        rows=tuple(ListRow(id=b.payload, title=fit(b.text, 24)) for b in template.buttons),
    )


async def _booking_still_holds(session: AsyncSession, step: dict[str, Any]) -> bool:
    """For a step planned from a WhatsApp booking: is that visit still booked at the same time?"""
    booking_id = step.get("booking_id")
    if not booking_id:
        return True
    booking = await session.get(VisitBooking, uuid.UUID(str(booking_id)))
    if booking is None or booking.status != "booked":
        return False
    slot = await session.get(VisitSlot, booking.slot_id)
    planned_for = (step.get("fields") or {}).get("visit_slot")
    try:
        return slot is not None and datetime.fromisoformat(str(planned_for)) == slot.starts_at
    except ValueError:
        return False


async def _outcome_exists(session: AsyncSession, attempt_id: uuid.UUID) -> bool:
    return bool(await session.scalar(select(exists().where(Outcome.call_attempt_id == attempt_id))))


# What a finished assistant turn shows in its trace: codes and counts, never message text.
_TURN_OUTPUT_KEYS = frozenset(
    {"answer", "sent", "messages", "replaced_sentences", "skipped", "fallback", "task", "acknowledged"}
)


def _trace_metadata(job: JourneyJob, **extra: uuid.UUID | None) -> dict[str, Any]:
    """The ids a trace is filtered by. Every value is an id, so nothing personal leaves."""
    return {
        "workspace_id": job.workspace_id,
        "campaign_id": job.campaign_id,
        "contact_id": job.contact_id,
        "job_id": job.id,
        "job_kind": job.kind,
        **extra,
    }


def _call_tasks(
    session: AsyncSession,
    job: JourneyJob,
    outcome_id: uuid.UUID,
    transcript: Transcript,
    analysis: Analysis,
    values: dict[str, Any],
    now: datetime,
) -> None:
    """The tasks an analysed call needs whatever its playbook does: a call back when the family
    asked for a counsellor, a review when the analysis is not trusted, and a check when the agent
    promised something no tool recorded (first live calls, 16-18 December 2026: a family told
    their visit was booked, and a parent who asked for a counsellor "right now", both dropped)."""
    made = promises_made(transcript)
    unbacked = [p for p in unbacked_promises(transcript) if p is not Promise.COUNSELLOR]
    fields = values.get("fields") or {}
    wants_counsellor = (
        Promise.COUNSELLOR in made
        or values.get("next_action") == COUNSELLOR_CALLBACK
        or fields.get("counsellor_requested") is True
    )

    def task(kind: str, reason: str, due: datetime) -> None:
        session.add(
            Task(
                workspace_id=job.workspace_id,
                contact_id=job.contact_id,
                campaign_id=job.campaign_id,
                outcome_id=outcome_id,
                kind=kind,
                reason=reason[:200],
                due_at=due,
                created_at=now,
            )
        )

    promised = " and ".join(p.phrase for p in unbacked)
    if wants_counsellor:
        told = " The agent told them a counsellor would call." if Promise.COUNSELLOR in made else ""
        task("follow_up", f"Call the family back: they asked to speak to a counsellor.{told}", now)
    if analysis.status != "valid":
        reason = "Review the call: no follow-up starts until it is reviewed."
        if unbacked:
            reason += f" The agent promised {promised}, but nothing was recorded."
        task("review", reason, now + (PROMISE_DUE if unbacked else REVIEW_DUE))
    elif unbacked:
        task(
            "follow_up",
            f"Confirm with the family: the agent promised {promised} on the call, but nothing was recorded.",
            now + PROMISE_DUE,
        )


def _outcome_values(analysis: Analysis) -> dict[str, Any]:
    if analysis.payload is not None and analysis.schema_valid:
        return analysis.payload
    return placeholder_outcome()


async def _insert_outcome(session: AsyncSession, job: JourneyJob, analysis: Analysis) -> uuid.UUID | None:
    values = _outcome_values(analysis)
    record = analysis.record()
    if analysis.payload is not None and not analysis.schema_valid:
        record["answer"] = analysis.payload  # keep the rejected answer for the reviewer
    statement = (
        insert(Outcome)
        .values(
            workspace_id=job.workspace_id,
            call_attempt_id=job.call_attempt_id,
            label=values["outcome"],
            sub_label=values["sub_label"],
            confidence=Decimal(str(analysis.confidence)),
            language=str(values.get("language") or "")[:10] or None,
            fields=values["fields"],
            summary=values["summary"],
            next_action=values["next_action"],
            validation_status="valid" if analysis.status == "valid" else "needs_review",
            model_id=analysis.model or "none",
            prompt_version=analysis.prompt_ref[:40],
            analysis=record,
        )
        .on_conflict_do_nothing(index_elements=["call_attempt_id"])
        .returning(Outcome.id)
    )
    return await session.scalar(statement)


def _record_model_usage(
    session: AsyncSession, job: JourneyJob, attempt_id: uuid.UUID, calls: tuple[ModelCall, ...]
) -> None:
    # The usage ledger holds what was billed; a request with no reply shows in logs and traces.
    owner = CostOwner.job(job, source_type="call_attempt", source_id=attempt_id)
    session.add_all(model_call_lines(owner, "llm:call_analysis", calls, model_registry()))


async def _send_facts(
    session: AsyncSession, contact: Contact, template: str, language: str, key: str, now: datetime
) -> SendFacts:
    opted_out = await session.scalar(
        select(exists().where(OptOut.phone_hash == contact.phone_hash, OptOut.reversed_at.is_(None)))
    )
    opt_in = await session.scalar(
        select(
            exists().where(
                ConsentRecord.contact_id == contact.id,
                ConsentRecord.channel == "whatsapp",
                (ConsentRecord.expires_at.is_(None)) | (ConsentRecord.expires_at > now),
            )
        )
    )
    approved = await session.scalar(
        select(
            exists().where(
                WhatsAppTemplateRecord.name == template,
                WhatsAppTemplateRecord.language == language,
                WhatsAppTemplateRecord.status == "approved",
            )
        )
    )
    recent = await session.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.contact_id == contact.id,
            # Free replies to a person's own message do not count; a playbook step sent free inside
            # the service window does, as it is still a follow-up we started.
            or_(Message.kind == "template", ~Message.template_name.startswith("reply:")),
            Message.created_at > now - timedelta(hours=24),
            Message.status != "failed",
            Message.idempotency_key != key,
        )
    )
    return SendFacts(
        opted_out=bool(opted_out) or contact.opted_out_at is not None,
        contact_invalid=contact.invalid_reason is not None,
        has_opt_in=bool(opt_in),
        template_approved=bool(approved),
        messages_last_24h=int(recent or 0),
    )


def _template_parameters(spec: CampaignSpec, contact: Contact, fields: dict[str, Any]) -> dict[str, str]:
    """Only what a follow-up template can show: names, the institution and a booked visit time.

    WhatsApp refuses an empty variable, so a contact imported without a name is greeted as
    "Parent" ("Hi Parent, ...").
    """
    parameters = {
        "contact_name": (contact.name or "").strip() or UNNAMED_CONTACT,
        "institution_name": spec.institution_name,
    }
    if student := contact.fields.get("student_name"):
        parameters["student_name"] = str(student)
    slot = fields.get("visit_slot")
    if isinstance(slot, str):
        with contextlib.suppress(ValueError):
            parameters["visit_time"] = (
                datetime.fromisoformat(slot).astimezone(IST).strftime("%a %d %b, %I:%M %p")
            )
    return parameters


def _call_turn_text(values: dict[str, Any]) -> str:
    """An analysed call as one line of the timeline: its outcome, summary and what it recorded."""
    if values["outcome"] == UNANALYSED:
        return "The call connected; it is waiting for a reviewer, so no summary yet."
    sub = values.get("sub_label")
    label = values["outcome"] if sub in (None, "", NO_SUB_LABEL) else f"{values['outcome']} ({sub})"
    recorded = {k: v for k, v in (values.get("fields") or {}).items() if v not in (None, "", [], False)}
    text = f"Outcome: {label}. {values.get('summary') or 'No summary.'}"
    if recorded:
        text += " Recorded: " + "; ".join(f"{k}: {v}" for k, v in recorded.items())
    return text


def _task_reason(spec: CampaignSpec, step: dict[str, Any], *, review: bool) -> str:
    trigger, sub_label = str(step.get("trigger")), step.get("sub_label")
    label = spec.outcome.label(trigger)
    title = label.label if label else trigger.replace("_", " ").capitalize()
    if sub_label and sub_label != NO_SUB_LABEL:
        title = f"{title} ({sub_label})"
    return f"{title}: {'review the call' if review else 'follow up with the contact'}"[:200]
