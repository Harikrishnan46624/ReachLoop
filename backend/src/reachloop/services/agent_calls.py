"""The control plane's side of a live call: the agent's context, its tool calls and its report.

The agent job holds a token for one call attempt and nothing else. Everything it may know and
do goes through here: the context is built from the frozen campaign version, every tool call is
validated and recorded before it runs, and every write is idempotent on the attempt.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.agent.behaviour import (
    FAREWELL,
    build_instructions,
    call_context,
    keyterms,
    opening_language,
    render_opening,
    voices_for,
)
from reachloop.agent.contract import (
    AgentContext,
    CallLimits,
    CallResult,
    LlmSettings,
    SttSettings,
    ToolResponse,
)
from reachloop.agent.tools import (
    BookVisitArgs,
    ListVisitSlotsArgs,
    LookupKnowledgeArgs,
    ScheduleCallbackArgs,
    SwitchLanguageArgs,
    ToolArgumentError,
    parse_arguments,
    tool_specs,
)
from reachloop.config import Settings
from reachloop.db.models import (
    CallAttempt,
    CallerId,
    CampaignContact,
    ConsentRecord,
    Contact,
    KnowledgeSet,
    Task,
    ToolInvocation,
    UsageRecord,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.campaigns.spec import CampaignSpec, ToolName
from reachloop.domain.campaigns.templates import TemplateRegistry
from reachloop.domain.compliance.eligibility import Block, callback_blocks
from reachloop.domain.compliance.rules import IST
from reachloop.domain.languages import Language
from reachloop.llm.registry import model_registry
from reachloop.llm.types import TokenUsage
from reachloop.prompts import prompt_registry
from reachloop.security.agent_tokens import issue_agent_token
from reachloop.services.billing import call_charge, charge, voice_rate
from reachloop.services.calls import MAX_CALLBACK_AHEAD, CallReport, CallService, load_spec, masked_from_last4
from reachloop.services.common import Actor, KeyRing, audit, conflict, not_found
from reachloop.services.dial_facts import load_dial_facts
from reachloop.services.knowledge import KnowledgeService, knowledge_pack
from reachloop.services.opt_outs import block_phone_hash

logger = logging.getLogger("reachloop.agent")

AGENT = Actor("agent", "voice-agent", "campaign_manager")
TOKEN_GRACE = timedelta(minutes=15)
SLOT_LEAD_TIME = timedelta(hours=2)  # a slot starting sooner is not offered
MAX_SLOTS = 3
LOOKUP_EMBED_SECONDS = 0.8  # the query embedding; full-text search alone after that
LOOKUP_STATEMENT_MS = 1000  # each search query in the database
QUESTION_TASK_DUE = timedelta(hours=4)

# Vendor prices per unit before GST, from the technical design's cost model (7 Dec 2026).
STT_INR_PER_MINUTE = Decimal("0.49")
TTS_INR_PER_1000_CHARS = {"bulbul:v4-flash": Decimal("2.00"), "bulbul:v3": Decimal("3.00")}

_REFUSALS = {
    Block.OUTSIDE_LEGAL_WINDOW: "That time is outside the hours we may call (09:00 to 21:00).",
    Block.OUTSIDE_CAMPAIGN_WINDOW: "That time is outside the calling hours or days for this campaign.",
    Block.ENQUIRY_PERIOD_EXPIRED: "That is after the period we may call about this enquiry.",
    Block.NO_CONSENT: "We cannot call back without the person's consent.",
    Block.OPTED_OUT: "This number has asked not to be called.",
}


class ToolRefused(Exception):
    """The arguments are valid but the request cannot be met; the message goes to the model."""


def spoken_time(moment: datetime) -> str:
    local = moment.astimezone(IST)
    return local.strftime("%A %d %B, %I:%M %p").replace(" 0", " ")


class AgentCallService:
    def __init__(
        self,
        settings: Settings,
        keyring: KeyRing,
        calls: CallService,
        knowledge: KnowledgeService,
        templates: TemplateRegistry,
    ) -> None:
        self._settings = settings
        self._keyring = keyring
        self._calls = calls
        self._knowledge = knowledge
        self._templates = templates

    # --- Token -------------------------------------------------------------------------------

    def token_for(self, attempt: CallAttempt, spec: CampaignSpec, *, now: datetime) -> str:
        expires = now + timedelta(seconds=30 + spec.calling.hard_stop_seconds) + TOKEN_GRACE
        return issue_agent_token(
            self._settings.agent_token_key_bytes,
            workspace_id=attempt.workspace_id,
            attempt_id=attempt.id,
            expires_at=expires,
        )

    # --- Context -----------------------------------------------------------------------------

    async def _live_attempt(
        self, session: AsyncSession, attempt_id: uuid.UUID, *, lock: bool = False
    ) -> CallAttempt:
        query = select(CallAttempt).where(CallAttempt.id == attempt_id)
        attempt = await session.scalar(query.with_for_update() if lock else query)
        if attempt is None:
            raise not_found("Call attempt")
        if attempt.system_outcome is not None:
            raise conflict("call_finished", "This call already has its result.")
        return attempt

    async def context(self, session: AsyncSession, attempt_id: uuid.UUID, *, now: datetime) -> AgentContext:
        attempt = await self._live_attempt(session, attempt_id)
        version, spec = await load_spec(session, attempt.campaign_version_id)
        contact = await session.get(Contact, attempt.contact_id)
        assert contact is not None
        caller = await session.get(CallerId, attempt.caller_id_id) if attempt.caller_id_id else None
        cipher = await self._keyring.cipher(session, attempt.workspace_id)
        call_to = cipher.decrypt_text(contact.phone_ciphertext, "contact.phone")

        pack = ""
        if spec.knowledge.knowledge_set_id is not None:
            knowledge = await session.get(KnowledgeSet, spec.knowledge.knowledge_set_id)
            if knowledge is not None and knowledge.status == "approved":
                pack = knowledge_pack(knowledge, max_tokens=spec.knowledge.max_pack_tokens)

        template = self._templates.get(version.template_key, version.template_version)
        language = opening_language(spec, contact.language)
        opening = render_opening(spec, language, contact.name, contact.fields)
        context_text = call_context(
            spec,
            contact_name=contact.name,
            fields=contact.fields,
            subject_is_minor=contact.subject_is_minor,
            now=now,
        )
        prompt = prompt_registry().get("voice_agent", self._settings.agent_prompt_version)
        instructions = build_instructions(
            prompt,
            spec,
            template_title=template.meta.title,
            template_description=template.meta.description,
            knowledge_pack=pack,
            context=context_text,
        )
        route = model_registry().route("voice_agent")
        model = model_registry().models[route.models[0]]
        trunks = list(self._settings.sip_trunk_ids)
        if caller is not None and caller.trunk_ref:
            trunks = [caller.trunk_ref, *[t for t in trunks if t != caller.trunk_ref]]
        languages = [lang.value for lang in spec.persona.languages]

        audit(
            session,
            attempt.workspace_id,
            AGENT,
            "call.context_issued",
            target_type="call_attempt",
            target_id=attempt.id,
            data={"prompt": prompt.ref, "language": language.value},
        )
        return AgentContext(
            attempt_id=attempt.id,
            room_name=attempt.room_name or f"call-{attempt.id}",
            call_to=call_to,
            caller_number=caller.number_e164 if caller else None,
            sip_trunk_ids=trunks,
            opening_language=language.value,
            opening_text=opening,
            languages=languages,
            voices=voices_for(spec),
            instructions=instructions,
            prompt_ref=prompt.ref,
            prompt_sha256=prompt.sha256,
            tools=tool_specs(spec.tools, languages),
            stt=SttSettings(keyterms=keyterms(spec, contact.fields, pack)),
            llm=LlmSettings(
                model=model.name,
                max_output_tokens=route.max_output_tokens,
                temperature=route.temperature,
                request_timeout_seconds=route.timeout_seconds,
            ),
            limits=CallLimits(
                soft_wrap_seconds=spec.calling.soft_wrap_seconds,
                hard_stop_seconds=spec.calling.hard_stop_seconds,
            ),
            grounding_sources=[pack, context_text, opening],
            farewell={lang: FAREWELL.get(Language(lang), FAREWELL[Language.ENGLISH]) for lang in languages},
            subject_is_minor=contact.subject_is_minor,
            expires_at=now + timedelta(seconds=30 + spec.calling.hard_stop_seconds) + TOKEN_GRACE,
        )

    # --- Tools -------------------------------------------------------------------------------

    async def run_tool(
        self,
        session: AsyncSession,
        attempt_id: uuid.UUID,
        name: str,
        arguments: dict[str, Any],
        *,
        now: datetime,
    ) -> ToolResponse:
        started = time.perf_counter()
        attempt = await self._live_attempt(session, attempt_id, lock=True)
        _, spec = await load_spec(session, attempt.campaign_version_id)
        response: ToolResponse
        try:
            tool = ToolName(name) if name in ToolName._value2member_map_ else None
            if tool is None or tool not in spec.tools:
                raise ToolRefused(f"The tool {name} is not available on this call.")
            args = parse_arguments(tool, arguments)
            result = await self._handlers()[tool](session, attempt, spec, args, now)
            response = ToolResponse(ok=True, result=result)
        except (ToolArgumentError, ToolRefused) as exc:
            response = ToolResponse(ok=False, error=str(exc)[:500])
        session.add(
            ToolInvocation(
                workspace_id=attempt.workspace_id,
                call_attempt_id=attempt.id,
                name=name[:40],
                arguments=arguments,
                ok=response.ok,
                result=response.result,
                error=response.error,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        )
        await session.flush()
        return response

    def _handlers(self) -> dict[ToolName, Callable[..., Any]]:
        return {
            ToolName.LOOKUP_KNOWLEDGE: self._lookup_knowledge,
            ToolName.LIST_VISIT_SLOTS: self._list_visit_slots,
            ToolName.BOOK_VISIT: self._book_visit,
            ToolName.SCHEDULE_CALLBACK: self._schedule_callback,
            ToolName.SWITCH_LANGUAGE: self._switch_language,
            ToolName.MARK_DO_NOT_CALL: self._mark_do_not_call,
            ToolName.END_CALL: self._end_call,
            ToolName.RECORD_WHATSAPP_OPT_IN: self._record_whatsapp_opt_in,
        }

    async def _lookup_knowledge(
        self,
        session: AsyncSession,
        attempt: CallAttempt,
        spec: CampaignSpec,
        args: LookupKnowledgeArgs,
        now: datetime,
    ) -> dict[str, Any]:
        passages = []
        if spec.knowledge.knowledge_set_id is not None:
            # A slow search must not hold up the conversation. The savepoint undoes the timeout
            # setting, and leaves the transaction usable, if a query is cancelled.
            try:
                async with session.begin_nested():
                    await session.execute(
                        text("SELECT set_config('statement_timeout', :ms, true)"),
                        {"ms": str(LOOKUP_STATEMENT_MS)},
                    )
                    passages = await self._knowledge.search(
                        session,
                        spec.knowledge.knowledge_set_id,
                        args.query,
                        embed_timeout=LOOKUP_EMBED_SECONDS,
                    )
                    await session.execute(text("SET LOCAL statement_timeout TO DEFAULT"))
            except DBAPIError as exc:
                logger.warning("knowledge lookup failed: %s", type(exc.orig).__name__)
                passages = []
        if not passages:
            session.add(
                Task(
                    workspace_id=attempt.workspace_id,
                    contact_id=attempt.contact_id,
                    campaign_id=attempt.campaign_id,
                    kind="question",
                    reason=f"Unanswered question on a call: {args.query}"[:200],
                    due_at=now + QUESTION_TASK_DUE,
                    created_at=now,
                )
            )
            return {"answer_found": False, "passages": [], "note": "Say a counsellor will confirm this."}
        return {
            "answer_found": True,
            "passages": [{"source": p.section or p.document, "text": p.content[:800]} for p in passages],
        }

    async def _list_visit_slots(
        self,
        session: AsyncSession,
        attempt: CallAttempt,
        spec: CampaignSpec,
        args: ListVisitSlotsArgs,
        now: datetime,
    ) -> dict[str, Any]:
        start = max(datetime.combine(args.from_date, datetime.min.time(), IST), now + SLOT_LEAD_TIME)
        end = datetime.combine(args.to_date, datetime.max.time(), IST)
        slots = (
            await session.scalars(
                select(VisitSlot)
                .where(
                    VisitSlot.status == "open",
                    VisitSlot.starts_at >= start,
                    VisitSlot.starts_at <= end,
                    VisitSlot.booked < VisitSlot.capacity,
                    (VisitSlot.campaign_id.is_(None)) | (VisitSlot.campaign_id == attempt.campaign_id),
                )
                .order_by(VisitSlot.starts_at)
                .limit(MAX_SLOTS)
            )
        ).all()
        return {
            "slots": [
                {
                    "slot_id": str(slot.id),
                    "starts_at": slot.starts_at.astimezone(IST).isoformat(),
                    "spoken": spoken_time(slot.starts_at),
                    "places_left": slot.capacity - slot.booked,
                }
                for slot in slots
            ]
        }

    async def _offered_slots(self, session: AsyncSession, attempt: CallAttempt) -> set[str]:
        last = await session.scalar(
            select(ToolInvocation.result)
            .where(
                ToolInvocation.call_attempt_id == attempt.id,
                ToolInvocation.name == ToolName.LIST_VISIT_SLOTS.value,
                ToolInvocation.ok.is_(True),
            )
            .order_by(ToolInvocation.id.desc())
            .limit(1)
        )
        return {str(s["slot_id"]) for s in (last or {}).get("slots", [])}

    async def _book_visit(
        self,
        session: AsyncSession,
        attempt: CallAttempt,
        spec: CampaignSpec,
        args: BookVisitArgs,
        now: datetime,
    ) -> dict[str, Any]:
        existing = await session.scalar(
            select(VisitBooking).where(VisitBooking.call_attempt_id == attempt.id)
        )
        if existing is not None:
            slot = await session.get(VisitSlot, existing.slot_id)
            assert slot is not None
            if str(existing.slot_id) != args.slot_id:
                raise ToolRefused("A visit is already booked on this call; a counsellor can change it.")
            return self._booking_result(slot, existing.visitors)
        if args.slot_id not in await self._offered_slots(session, attempt):
            raise ToolRefused("Book only a slot_id from the last list_visit_slots result.")
        slot = await session.scalar(
            select(VisitSlot).where(VisitSlot.id == uuid.UUID(args.slot_id)).with_for_update()
        )
        if slot is None or slot.status != "open" or slot.starts_at < now + SLOT_LEAD_TIME:
            raise ToolRefused("That slot is no longer available; list the slots again.")
        if slot.booked + args.visitors > slot.capacity:
            raise ToolRefused(f"Only {slot.capacity - slot.booked} places are left in that slot.")
        slot.booked += args.visitors
        session.add(
            VisitBooking(
                workspace_id=attempt.workspace_id,
                slot_id=slot.id,
                contact_id=attempt.contact_id,
                campaign_id=attempt.campaign_id,
                call_attempt_id=attempt.id,
                visitors=args.visitors,
            )
        )
        await session.flush()
        audit(
            session,
            attempt.workspace_id,
            AGENT,
            "visit.booked",
            target_type="call_attempt",
            target_id=attempt.id,
            data={"slot_id": str(slot.id), "visitors": args.visitors},
        )
        return self._booking_result(slot, args.visitors)

    @staticmethod
    def _booking_result(slot: VisitSlot, visitors: int) -> dict[str, Any]:
        return {
            "slot_id": str(slot.id),
            "starts_at": slot.starts_at.astimezone(IST).isoformat(),
            "spoken": spoken_time(slot.starts_at),
            "visitors": visitors,
        }

    async def _schedule_callback(
        self,
        session: AsyncSession,
        attempt: CallAttempt,
        spec: CampaignSpec,
        args: ScheduleCallbackArgs,
        now: datetime,
    ) -> dict[str, Any]:
        hour, minute = map(int, args.time.split(":"))
        when = datetime.combine(args.date, datetime.min.time(), IST).replace(hour=hour, minute=minute)
        if not now < when <= now + MAX_CALLBACK_AHEAD:
            raise ToolRefused("Choose a time in the next 14 days.")
        row = (
            await session.execute(
                select(CampaignContact, Contact)
                .join(Contact, Contact.id == CampaignContact.contact_id)
                .where(CampaignContact.campaign_id == attempt.campaign_id, Contact.id == attempt.contact_id)
            )
        ).one()
        facts = await load_dial_facts(
            session, spec, [tuple(row)], now=now, requested_callbacks=frozenset({attempt.contact_id})
        )
        blocks = [b for b in callback_blocks(facts[attempt.contact_id], when, now) if b in _REFUSALS]
        if blocks:
            raise ToolRefused(_REFUSALS[blocks[0]])
        return {"callback_at": when.isoformat(), "spoken": spoken_time(when)}

    async def _switch_language(
        self,
        session: AsyncSession,
        attempt: CallAttempt,
        spec: CampaignSpec,
        args: SwitchLanguageArgs,
        now: datetime,
    ) -> dict[str, Any]:
        voices = voices_for(spec)
        if args.language not in voices:
            raise ToolRefused(f"This call can continue only in {', '.join(voices)}.")
        return {"language": args.language, "voice": voices[args.language].model_dump()}

    async def _mark_do_not_call(
        self, session: AsyncSession, attempt: CallAttempt, spec: CampaignSpec, args: Any, now: datetime
    ) -> dict[str, Any]:
        contact = await session.get(Contact, attempt.contact_id)
        assert contact is not None
        await block_phone_hash(
            session,
            AGENT,
            attempt.workspace_id,
            phone_hash=contact.phone_hash,
            masked=masked_from_last4(contact.phone_last4),
            source="call",
            reason=f"Asked during the call ({args.reason})",
            now=now,
        )
        return {"blocked": True}

    async def _end_call(
        self, session: AsyncSession, attempt: CallAttempt, spec: CampaignSpec, args: Any, now: datetime
    ) -> dict[str, Any]:
        return {"ending": True, "reason": args.reason}

    async def _record_whatsapp_opt_in(
        self, session: AsyncSession, attempt: CallAttempt, spec: CampaignSpec, args: Any, now: datetime
    ) -> dict[str, Any]:
        proof = f"call_attempt:{attempt.id}:whatsapp_opt_in"
        exists = await session.scalar(select(ConsentRecord.id).where(ConsentRecord.proof_ref == proof))
        if exists is None:
            session.add(
                ConsentRecord(
                    workspace_id=attempt.workspace_id,
                    contact_id=attempt.contact_id,
                    channel="whatsapp",
                    basis="explicit_consent",
                    source="Verbal consent during the call",
                    captured_at=now,
                    proof_ref=proof,
                )
            )
        return {"recorded": True}

    # --- Report ------------------------------------------------------------------------------

    async def report(
        self, session: AsyncSession, attempt_id: uuid.UUID, result: CallResult, *, now: datetime
    ) -> CallAttempt:
        attempt = await session.scalar(select(CallAttempt).where(CallAttempt.id == attempt_id))
        if attempt is None:
            raise not_found("Call attempt")
        report = CallReport(
            system_outcome=result.system_outcome,
            ended_at=result.ended_at,
            answered_at=result.answered_at,
            sip_status=result.sip_status,
            amd_result=result.amd_result,
            transcript=result.transcript,
            callback_at=result.callback_at,
            turn_latency=result.turn_latency,
        )
        attempt = await self._calls.record_result(
            session, AGENT, attempt.workspace_id, attempt_id, report, now=now
        )

        talked = result.system_outcome in (
            SystemOutcome.CONNECTED,
            SystemOutcome.CALL_BACK_LATER,
            SystemOutcome.DO_NOT_CALL,
        )
        if talked and result.answered_at is not None:
            seconds = max(0, int((result.ended_at - result.answered_at).total_seconds()))
            amount = call_charge(seconds, await voice_rate(session, attempt.workspace_id))
            attempt.cost_inr = amount
            await charge(
                session, attempt.workspace_id, amount=amount, reason="voice", ref=f"call:{attempt.id}"
            )
        if result.usage is not None:
            await self._record_usage(session, attempt, result)
        return attempt

    async def _record_usage(self, session: AsyncSession, attempt: CallAttempt, result: CallResult) -> None:
        usage = result.usage
        assert usage is not None
        known = await session.scalar(
            select(UsageRecord.id).where(UsageRecord.source_id == attempt.id, UsageRecord.kind == "voice:stt")
        )
        if known is not None:
            return  # the same report again
        rows: list[UsageRecord] = []
        if usage.stt_seconds:
            rows.append(
                UsageRecord(
                    workspace_id=attempt.workspace_id,
                    source_type="call_attempt",
                    source_id=attempt.id,
                    kind="voice:stt",
                    quantity=Decimal(str(round(usage.stt_seconds, 1))),
                    model="saaras:v4",
                    cost_inr=(STT_INR_PER_MINUTE * Decimal(str(usage.stt_seconds)) / 60).quantize(
                        Decimal("0.0001")
                    ),
                )
            )
        if usage.tts_characters:
            rows.append(
                UsageRecord(
                    workspace_id=attempt.workspace_id,
                    source_type="call_attempt",
                    source_id=attempt.id,
                    kind="voice:tts",
                    quantity=Decimal(usage.tts_characters),
                    model="bulbul",
                    cost_inr=(
                        TTS_INR_PER_1000_CHARS["bulbul:v4-flash"] * usage.tts_characters / 1000
                    ).quantize(Decimal("0.0001")),
                )
            )
        if usage.llm_input_tokens or usage.llm_output_tokens:
            registry = model_registry()
            model_key = registry.route("voice_agent").models[0]
            cost = registry.cost(
                model_key,
                TokenUsage(usage.llm_input_tokens, usage.llm_cached_tokens, usage.llm_output_tokens),
            )
            rows.append(
                UsageRecord(
                    workspace_id=attempt.workspace_id,
                    source_type="call_attempt",
                    source_id=attempt.id,
                    kind="llm:voice_agent",
                    quantity=Decimal(usage.llm_input_tokens + usage.llm_output_tokens),
                    input_tokens=usage.llm_input_tokens,
                    cached_tokens=usage.llm_cached_tokens,
                    output_tokens=usage.llm_output_tokens,
                    model=registry.models[model_key].name,
                    cost_inr=cost,
                )
            )
        session.add_all(rows)
