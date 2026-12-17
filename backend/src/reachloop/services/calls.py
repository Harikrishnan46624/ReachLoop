"""Call attempts: open one for a dial, then record what happened and queue what comes next.

The dialler opens an attempt after evaluate_dial allows the call. At hang-up the agent (or the
dialler, for a failed dial) records the result: the transcript is stored encrypted in the
call_transcripts table, attempts and time bands are counted, and the contact's journey gets its
next job: analysis for a conversation, a retry in an unused band, a callback, or a block on every
channel.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    CallAttempt,
    CallerId,
    CallTranscript,
    Campaign,
    CampaignContact,
    CampaignRun,
    CampaignVersion,
    Contact,
    JourneyJob,
)
from reachloop.domain.calls.results import UNREACHED, USES_ATTEMPT, SystemOutcome
from reachloop.domain.calls.transcript import Transcript
from reachloop.domain.campaigns.spec import CampaignSpec, SystemTrigger
from reachloop.domain.compliance.windows import band_at, best_next_band
from reachloop.security.crypto import FieldCipher
from reachloop.services.call_times import answer_rates, answered_bands
from reachloop.services.common import Actor, KeyRing, audit, conflict, invalid, not_found
from reachloop.services.followup_plans import enqueue_playbook
from reachloop.services.opt_outs import block_phone_hash

MAX_CALLBACK_AHEAD = timedelta(days=14)
# SIP answers meaning the number does not exist: 404 not found, 484 address incomplete, 604 does
# not exist anywhere. Such a number is marked invalid at once instead of being tried again.
DEAD_NUMBER_SIP = frozenset({404, 484, 604})
INVALID_NUMBER = "number_not_in_service"
# A short wait before redialling after our own failure, so a broken trunk is not hammered.
FAILURE_RETRY_DELAY = timedelta(minutes=2)
# Results after which the team may ask for one more call from the Calls page: nobody spoke.
RETRYABLE = UNREACHED | {SystemOutcome.TRUNK_FAILURE, SystemOutcome.PLATFORM_FAILURE}


@dataclass(frozen=True, slots=True)
class RetryQueued:
    call_id: uuid.UUID
    campaign_id: uuid.UUID
    contact_id: uuid.UUID
    queued_at: datetime
    # The dialler calls only while a run is on; otherwise the call waits for the next run.
    campaign_running: bool


def transcript_context(attempt_id: uuid.UUID) -> str:
    """Bound to the ciphertext, so a transcript copied onto another call fails to decrypt."""
    return f"transcript:{attempt_id}"


def transcript_row(cipher: FieldCipher, workspace_id: uuid.UUID, transcript: Transcript) -> CallTranscript:
    """The call_transcripts row for a transcript: encrypted content, times and counts in clear."""
    content = transcript.model_dump_json().encode()
    return CallTranscript(
        workspace_id=workspace_id,
        call_attempt_id=transcript.call_attempt_id,
        schema_version=transcript.schema_version,
        started_at=transcript.started_at,
        ended_at=transcript.ended_at,
        opening_language=transcript.opening_language,
        end_reason=transcript.end_reason,
        turn_count=len(transcript.turns),
        caller_words=transcript.caller_words(),
        tool_call_count=len(transcript.tool_calls),
        tools_used=sorted({call.name.value for call in transcript.tool_calls if call.ok}),
        content_ciphertext=cipher.encrypt(content, transcript_context(transcript.call_attempt_id)),
        size_bytes=len(content),
    )


async def has_transcript(session: AsyncSession, attempt_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(CallTranscript.id).where(CallTranscript.call_attempt_id == attempt_id)
    )
    return found is not None


def masked_from_last4(last4: str) -> str:
    return f"******{last4}"


@dataclass(frozen=True)
class CallReport:
    """What the agent or dialler reports when a dial ends."""

    system_outcome: SystemOutcome
    ended_at: datetime
    answered_at: datetime | None = None
    sip_status: int | None = None
    amd_result: str | None = None
    transcript: Transcript | None = None
    callback_at: datetime | None = None
    turn_latency: dict[str, Any] | None = None
    # A sweep closing an attempt whose result never came: always a platform failure.
    swept: bool = False
    # The network said the number does not exist or is not in service.
    number_invalid: bool = False


def swept_placeholder(attempt: CallAttempt) -> bool:
    """The attempt holds only a sweep's platform failure, which the real result may replace."""
    return attempt.swept_at is not None and attempt.system_outcome == SystemOutcome.PLATFORM_FAILURE.value


def awaiting_result(attempt: CallAttempt) -> bool:
    """The call's real result has not been recorded yet."""
    return attempt.system_outcome is None or swept_placeholder(attempt)


async def load_spec(session: AsyncSession, version_id: uuid.UUID) -> tuple[CampaignVersion, CampaignSpec]:
    version = await session.get(CampaignVersion, version_id)
    if version is None:
        raise not_found("Campaign version")
    return version, CampaignSpec.model_validate(version.spec)


async def campaign_link(
    session: AsyncSession, campaign_id: uuid.UUID, contact_id: uuid.UUID, *, for_update: bool = False
) -> CampaignContact:
    query = select(CampaignContact).where(
        CampaignContact.campaign_id == campaign_id, CampaignContact.contact_id == contact_id
    )
    link = await session.scalar(query.with_for_update() if for_update else query)
    if link is None:
        raise not_found("Campaign contact")
    return link


class CallService:
    def __init__(self, keyring: KeyRing) -> None:
        self._keyring = keyring

    async def load_transcript(self, session: AsyncSession, attempt: CallAttempt) -> Transcript:
        content = await session.scalar(
            select(CallTranscript.content_ciphertext).where(CallTranscript.call_attempt_id == attempt.id)
        )
        if content is None:
            raise not_found("Transcript")
        cipher = await self._keyring.cipher(session, attempt.workspace_id)
        return Transcript.model_validate_json(cipher.decrypt(content, transcript_context(attempt.id)))

    async def open_attempt(
        self,
        session: AsyncSession,
        workspace_id: uuid.UUID,
        *,
        campaign_id: uuid.UUID,
        contact_id: uuid.UUID,
        now: datetime,
    ) -> CallAttempt:
        """Record that a dial is starting. The caller has already run evaluate_dial."""
        campaign = await session.get(Campaign, campaign_id)
        if campaign is None:
            raise not_found("Campaign")
        if campaign.current_version is None:
            raise conflict("campaign_not_published", "Publish the campaign before calling.")
        version = await session.scalar(
            select(CampaignVersion).where(
                CampaignVersion.campaign_id == campaign_id,
                CampaignVersion.version == campaign.current_version,
            )
        )
        assert version is not None
        spec = CampaignSpec.model_validate(version.spec)
        link = await campaign_link(session, campaign_id, contact_id, for_update=True)
        if link.status in ("done", "stopped"):
            raise conflict("contact_closed", "This contact is finished in this campaign.")
        caller = await session.scalar(
            select(CallerId)
            .where(CallerId.id.in_(spec.caller_id_ids), CallerId.status == "active")
            .order_by(CallerId.created_at)
            .limit(1)
        )
        band = band_at(now, spec.calling)
        attempt_id = uuid.uuid4()
        attempt = CallAttempt(
            id=attempt_id,
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            campaign_version_id=version.id,
            contact_id=contact_id,
            caller_id_id=caller.id if caller else None,
            attempt_no=link.attempts + 1,
            band=band.key if band else None,
            room_name=f"call-{attempt_id}",
            started_at=now,
        )
        session.add(attempt)
        link.status = "in_progress"
        link.next_eligible_at = None
        await session.flush()
        return attempt

    async def record_result(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        attempt_id: uuid.UUID,
        report: CallReport,
        *,
        now: datetime,
    ) -> CallAttempt:
        attempt = await session.scalar(
            select(CallAttempt).where(CallAttempt.id == attempt_id).with_for_update()
        )
        if attempt is None:
            raise not_found("Call attempt")
        if report.swept and report.system_outcome is not SystemOutcome.PLATFORM_FAILURE:
            raise invalid("sweep_outcome", "A sweep records only a platform failure.")
        late = False
        if attempt.system_outcome is not None:
            if attempt.system_outcome == report.system_outcome.value:
                return attempt  # the same report again: nothing more to do
            if report.swept or not swept_placeholder(attempt):
                raise conflict("result_recorded", "This call attempt already has a different result.")
            late = True  # the real result, after a sweep gave up waiting for it

        outcome = report.system_outcome
        if outcome is SystemOutcome.CONNECTED and report.transcript is None:
            raise invalid("transcript_missing", "A connected call needs its transcript.")
        if outcome is SystemOutcome.CALL_BACK_LATER and (
            report.callback_at is None or not now < report.callback_at <= now + MAX_CALLBACK_AHEAD
        ):
            raise invalid("callback_time_invalid", "A callback needs a time within the next 14 days.")

        if report.transcript is not None:
            if report.transcript.call_attempt_id != attempt_id:
                raise invalid("transcript_mismatch", "The transcript belongs to another call attempt.")
            cipher = await self._keyring.cipher(session, workspace_id)
            session.add(transcript_row(cipher, workspace_id, report.transcript))

        attempt.system_outcome = outcome.value
        attempt.sip_status = report.sip_status
        attempt.amd_result = report.amd_result
        attempt.answered_at = report.answered_at
        attempt.ended_at = report.ended_at
        attempt.turn_latency = report.turn_latency
        if report.answered_at is not None:
            attempt.duration_seconds = max(int((report.ended_at - report.answered_at).total_seconds()), 0)
        if report.swept:
            attempt.swept_at = now

        # A late result schedules the person's next step only when no later call to them has
        # been placed since the sweep; otherwise that call's result decides it. What the person
        # said is kept either way: transcript, analysis, and a do-not-call block.
        reschedule = True
        if late:
            later = await session.scalar(
                select(CallAttempt.id)
                .where(
                    CallAttempt.campaign_id == attempt.campaign_id,
                    CallAttempt.contact_id == attempt.contact_id,
                    CallAttempt.created_at > attempt.created_at,
                )
                .limit(1)
            )
            reschedule = later is None
            audit(
                session,
                workspace_id,
                actor,
                "call.result_after_sweep",
                target_type="call_attempt",
                target_id=attempt.id,
                data={"system_outcome": outcome.value, "rescheduled": reschedule},
            )

        _, spec = await load_spec(session, attempt.campaign_version_id)
        link = await campaign_link(session, attempt.campaign_id, attempt.contact_id, for_update=True)
        if reschedule:
            link.last_attempt_at = report.ended_at
        manual_retry = link.retry_requested_at is not None
        if outcome in USES_ATTEMPT:
            # The call happened, so a requested callback time, or a retry the team asked for, is
            # used up. A trunk or platform failure keeps both: the retry is still the one asked for.
            if reschedule:
                link.callback_at = link.retry_requested_at = None
            link.attempts += 1
            if attempt.band and attempt.band not in link.tried_bands:
                link.tried_bands = [*link.tried_bands, attempt.band]

        playbook_trigger: str | None = None
        if outcome is SystemOutcome.CONNECTED:
            await _enqueue_analysis(session, attempt, now)
            if reschedule:
                _set_open(link, "in_progress", None)
        elif not reschedule and outcome is not SystemOutcome.DO_NOT_CALL:
            pass  # a later call to this person decides what happens next
        elif outcome in UNREACHED and (report.number_invalid or report.sip_status in DEAD_NUMBER_SIP):
            # Calling a number that does not exist again only costs money: stop, in every campaign.
            contact = await session.get(Contact, attempt.contact_id, with_for_update=True)
            assert contact is not None
            if contact.invalid_reason is None:
                contact.invalid_reason = INVALID_NUMBER
                audit(
                    session,
                    workspace_id,
                    actor,
                    "contact.number_invalid",
                    target_type="contact",
                    target_id=contact.id,
                    data={"sip_status": report.sip_status, "call_attempt_id": str(attempt.id)},
                )
            _set_closed(link, "done", "invalid_number")
        elif outcome in UNREACHED:
            next_try = None
            if link.attempts < spec.calling.max_attempts:
                next_try = best_next_band(
                    now,
                    spec.calling,
                    exclude=link.tried_bands,
                    answer_rates=await answer_rates(session, now),
                    answered_bands=await answered_bands(session, attempt.contact_id),
                )
            if next_try is None:
                _set_closed(link, "done", SystemTrigger.UNREACHED.value)
                # A retry the team asked for after the last attempt does not send the
                # "we could not reach you" follow-up a second time.
                if not (manual_retry and await _unreached_followup_queued(session, attempt)):
                    playbook_trigger = SystemTrigger.UNREACHED.value
            else:
                _set_open(link, "pending", next_try)
        elif outcome is SystemOutcome.CALL_BACK_LATER:
            _set_open(link, "pending", report.callback_at)
            if link.status == "pending":
                link.callback_at = report.callback_at
        elif outcome is SystemOutcome.DO_NOT_CALL:
            contact = await session.get(Contact, attempt.contact_id)
            assert contact is not None
            await block_phone_hash(
                session,
                actor,
                workspace_id,
                phone_hash=contact.phone_hash,
                masked=masked_from_last4(contact.phone_last4),
                source="call",
                reason="Asked not to be called during the call",
                now=now,
            )
            playbook_trigger = SystemTrigger.DO_NOT_CALL.value
        else:  # trunk or platform failure: ours, so retry soon without using an attempt
            _set_open(link, "pending", now + FAILURE_RETRY_DELAY)

        if playbook_trigger is not None:
            await enqueue_playbook(
                session,
                workspace_id=workspace_id,
                contact_id=attempt.contact_id,
                campaign_id=attempt.campaign_id,
                campaign_version_id=attempt.campaign_version_id,
                spec=spec,
                outcome=playbook_trigger,
                sub_label=None,
                fields={},
                recorded_at=now,
                source_key=f"{playbook_trigger}:{attempt.id}",
                call_attempt_id=attempt.id,
            )
        await session.flush()
        return attempt


async def request_retry(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, attempt_id: uuid.UUID, *, now: datetime
) -> RetryQueued:
    """Put the person called back at the front of the campaign's queue for one more call.

    Only the latest call to the person in that campaign, made by the agent and not answered, can
    be retried. The call may go past the campaign's attempt limit and its time-band rotation; the
    dialler still runs every legal, consent and do-not-disturb check before it dials.
    """
    attempt = await session.get(CallAttempt, attempt_id)
    if attempt is None:
        raise not_found("Call")
    if attempt.direction != "outbound":
        raise conflict("not_outbound", "This person called in; only calls the agent made can be retried.")
    if attempt.system_outcome is None:
        raise conflict("call_in_progress", "This call has no result yet.")
    if attempt.system_outcome not in RETRYABLE:
        raise conflict("call_answered", "This call was answered, so it is not retried from here.")
    later = await session.scalar(
        select(
            exists().where(
                CallAttempt.campaign_id == attempt.campaign_id,
                CallAttempt.contact_id == attempt.contact_id,
                CallAttempt.created_at > attempt.created_at,
            )
        )
    )
    if later:
        raise conflict("not_latest_call", "There is a later call to this person in this campaign.")
    contact = await session.get(Contact, attempt.contact_id)
    campaign = await session.get(Campaign, attempt.campaign_id)
    assert contact is not None and campaign is not None
    masked = masked_from_last4(contact.phone_last4)
    if contact.invalid_reason is not None:
        raise conflict("number_invalid", f"{masked} is not a working number, so it is not called again.")
    if contact.opted_out_at is not None:
        raise conflict("opted_out", f"{masked} asked not to be contacted.")
    if campaign.status == "archived":
        raise conflict("campaign_archived", "The campaign is archived; it makes no more calls.")
    link = await campaign_link(session, attempt.campaign_id, attempt.contact_id, for_update=True)
    if link.status == "stopped":
        raise conflict("contact_stopped", "This person was stopped in this campaign.")
    if link.status == "in_progress":
        raise conflict("already_reached", "This person has been reached in this campaign since.")

    link.status, link.final_outcome = "pending", None
    link.next_eligible_at = link.retry_requested_at = now
    running = bool(
        await session.scalar(
            select(exists().where(CampaignRun.campaign_id == campaign.id, CampaignRun.status == "running"))
        )
    )
    audit(
        session,
        workspace_id,
        actor,
        "call.retry_requested",
        target_type="call_attempt",
        target_id=attempt.id,
        data={
            "campaign_id": str(campaign.id),
            "contact_id": str(contact.id),
            "system_outcome": attempt.system_outcome,
            "attempts_used": link.attempts,
            "campaign_running": running,
        },
    )
    await session.flush()
    return RetryQueued(attempt.id, campaign.id, contact.id, now, running)


async def _unreached_followup_queued(session: AsyncSession, attempt: CallAttempt) -> bool:
    """Whether this campaign's unreached follow-up was already queued for this person."""
    found = await session.scalar(
        select(JourneyJob.id)
        .where(
            JourneyJob.campaign_id == attempt.campaign_id,
            JourneyJob.contact_id == attempt.contact_id,
            JourneyJob.idempotency_key.like(f"playbook:{SystemTrigger.UNREACHED.value}:%"),
        )
        .limit(1)
    )
    return found is not None


def _set_open(link: CampaignContact, status: str, next_eligible_at: datetime | None) -> None:
    if link.status != "stopped":
        link.status = status
        link.next_eligible_at = next_eligible_at


def _set_closed(link: CampaignContact, status: str, final_outcome: str) -> None:
    if link.status != "stopped":
        link.status = status
        link.final_outcome = final_outcome
        link.next_eligible_at = None


async def _enqueue_analysis(session: AsyncSession, attempt: CallAttempt, now: datetime) -> None:
    await session.execute(
        insert(JourneyJob)
        .values(
            workspace_id=attempt.workspace_id,
            contact_id=attempt.contact_id,
            campaign_id=attempt.campaign_id,
            campaign_version_id=attempt.campaign_version_id,
            call_attempt_id=attempt.id,
            kind="analyse_call",
            idempotency_key=f"analyse:{attempt.id}",
            run_at=now,
        )
        .on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
    )
