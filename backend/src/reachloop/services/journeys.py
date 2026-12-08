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
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.analysis.call_analyser import UNANALYSED, Analysis, CallAnalyser, placeholder_outcome
from reachloop.channels.whatsapp import ChannelError, TemplateMessage, WhatsAppCredentials, WhatsAppSender
from reachloop.db.models import (
    CallAttempt,
    ConsentRecord,
    Contact,
    JourneyJob,
    Message,
    OptOut,
    Outcome,
    Task,
    UsageRecord,
    WhatsAppAccount,
    WhatsAppTemplateRecord,
)
from reachloop.db.session import Database
from reachloop.domain.campaigns.spec import NO_SUB_LABEL, CampaignSpec, PlaybookAction
from reachloop.domain.compliance.rules import IST
from reachloop.domain.compliance.windows import next_band_start
from reachloop.domain.followups import SendFacts, next_send_time, send_blocks
from reachloop.llm.types import Attribution, ModelCall
from reachloop.services.billing import charge
from reachloop.services.calls import CallService, campaign_link, load_spec, masked_from_last4
from reachloop.services.common import SYSTEM, Actor, KeyRing, audit
from reachloop.services.followup_plans import enqueue_playbook
from reachloop.services.opt_outs import block_phone_hash

logger = logging.getLogger("reachloop.journeys")

LEASE_SECONDS = 600  # longer than the analyser's worst case: 4 tries of 60 s plus backoff
MAX_JOB_ATTEMPTS = 8
# An analysis that fails for a retryable reason (a provider outage) is retried this many times
# before the call goes to human review with no model answer.
ANALYSIS_ATTEMPTS = 5
AGENT_ACTOR = Actor("agent", "journey-runner", "owner")


class RetryLater(Exception):
    def __init__(self, reason: str, delay: timedelta | None = None) -> None:
        super().__init__(reason)
        self.delay = delay


class Defer(Exception):
    """Run again at `run_at` without using an attempt, e.g. a message due outside daytime hours."""

    def __init__(self, run_at: datetime) -> None:
        super().__init__(run_at.isoformat())
        self.run_at = run_at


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


class JourneyRunner:
    def __init__(self, deps: RunnerDeps, *, concurrency: int = 5) -> None:
        self._d = deps
        self._concurrency = concurrency
        self._handlers: dict[str, Callable[[JourneyJob], Awaitable[None]]] = {
            "analyse_call": self._analyse_call,
            "playbook_step": self._playbook_step,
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
        if job is None or job.status != "running":
            return
        try:
            await self._handlers[job.kind](job)
        except Defer as deferral:
            await self._reschedule(job, deferral.run_at, str(deferral), use_attempt=False)
        except RetryLater as retry:
            await self._retry_or_fail(job, str(retry), retry.delay)
        except Exception as exc:  # noqa: BLE001  any failure is retried, then dead-lettered
            logger.exception("journey job %s (%s) failed", job.id, job.kind)
            await self._retry_or_fail(job, f"{type(exc).__name__}: {exc}"[:500], None)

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

        analysis = await self._d.analyser.analyse(
            spec, transcript, contact_values, Attribution(job.workspace_id, "call_attempt", attempt.id)
        )
        if analysis.status == "failed" and analysis.retryable and job.attempts < ANALYSIS_ATTEMPTS:
            async with self._d.db.tenant(job.workspace_id) as session:
                _record_model_usage(session, job.workspace_id, attempt.id, analysis.calls)
            raise RetryLater(analysis.failure or "analysis failed")

        now = self._d.clock()
        async with self._d.db.tenant(job.workspace_id) as session:
            row = await self._job(session, job)
            _record_model_usage(session, job.workspace_id, attempt.id, analysis.calls)
            outcome_id = await _insert_outcome(session, job, analysis)
            if outcome_id is None:
                self._finish(row, "done", {"note": "outcome already recorded"})
                return
            values = _outcome_values(analysis)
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

    # --- Playbook steps -----------------------------------------------------------------------

    async def _playbook_step(self, job: JourneyJob) -> None:
        action = PlaybookAction(job.step["action"])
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
                    next_try = next_band_start(now, spec.calling, exclude=exclude)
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
            account = await session.scalar(select(WhatsAppAccount).where(WhatsAppAccount.status == "active"))
            credentials = (
                WhatsAppCredentials(
                    account.phone_number_id,
                    cipher.decrypt_text(account.access_token_ciphertext, "whatsapp.access_token"),
                )
                if account is not None
                else None
            )
            fields = {}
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
            if record is not None and record.body_parameters is not None:
                # The provider rejects a send whose variables differ from the approved body.
                missing = [name for name in record.body_parameters if name not in parameters]
                if missing:
                    self._finish(row, "failed", {"error": "template_parameter_missing", "missing": missing})
                    return
                parameters = {name: parameters[name] for name in record.body_parameters}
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
            message.error = None
            await session.flush()
            message_id = message.id
            outbound = TemplateMessage(
                to_e164=phone,
                template=template_name,
                language=declared.language.value,
                category=declared.category,
                parameters=parameters,
                idempotency_key=key,
                credentials=credentials,
            )

        try:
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
            session.add(
                UsageRecord(
                    workspace_id=job.workspace_id,
                    source_type="message",
                    source_id=message_id,
                    kind=f"whatsapp:{declared.category.value}",
                    quantity=Decimal(1),
                    cost_inr=receipt.cost_inr,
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


# --- Helpers ---------------------------------------------------------------------------------


async def _outcome_exists(session: AsyncSession, attempt_id: uuid.UUID) -> bool:
    return bool(await session.scalar(select(exists().where(Outcome.call_attempt_id == attempt_id))))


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
    session: AsyncSession, workspace_id: uuid.UUID, attempt_id: uuid.UUID, calls: tuple[ModelCall, ...]
) -> None:
    # The usage ledger holds what was billed; failed requests show in logs and traces instead.
    for call in calls:
        if call.usage.input_tokens == 0 and call.usage.output_tokens == 0:
            continue
        session.add(
            UsageRecord(
                workspace_id=workspace_id,
                source_type="call_attempt",
                source_id=attempt_id,
                kind="llm:call_analysis",
                quantity=Decimal(1),
                input_tokens=call.usage.input_tokens,
                cached_tokens=call.usage.cached_tokens,
                output_tokens=call.usage.output_tokens,
                model=call.model,
                cost_inr=call.cost_inr,
            )
        )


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
    """Only what a follow-up template can show: names, the institution and a booked visit time."""
    parameters = {"contact_name": contact.name, "institution_name": spec.institution_name}
    if student := contact.fields.get("student_name"):
        parameters["student_name"] = str(student)
    slot = fields.get("visit_slot")
    if isinstance(slot, str):
        with contextlib.suppress(ValueError):
            parameters["visit_time"] = (
                datetime.fromisoformat(slot).astimezone(IST).strftime("%a %d %b, %I:%M %p")
            )
    return parameters


def _task_reason(spec: CampaignSpec, step: dict[str, Any], *, review: bool) -> str:
    trigger, sub_label = str(step.get("trigger")), step.get("sub_label")
    label = spec.outcome.label(trigger)
    title = label.label if label else trigger.replace("_", " ").capitalize()
    if sub_label and sub_label != NO_SUB_LABEL:
        title = f"{title} ({sub_label})"
    return f"{title}: {'review the call' if review else 'follow up with the contact'}"[:200]
