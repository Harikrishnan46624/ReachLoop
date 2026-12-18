"""The control plane's side of a live call: the agent's context, its tool calls and its report.

The agent job holds a token for one call attempt and nothing else. Everything it may know and
do goes through here: the context is built from the frozen campaign version, every tool call is
validated and recorded before it runs, and every write is idempotent on the attempt.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.agent.behaviour import (
    FAREWELL,
    TranscriptRecorder,
    build_instructions,
    call_context,
    campaign_sources,
    conversation_outcome,
    keyterms,
    opening_language,
    render_inbound_opening,
    render_opening,
    voices_for,
)
from reachloop.agent.contract import (
    AgentContext,
    CallLimits,
    CallResult,
    ToolResponse,
    UsageReport,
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
from reachloop.channels.sarvam_voice import (
    SarvamCallResult,
    number_not_in_service,
    system_outcome_for_status,
)
from reachloop.config import Settings
from reachloop.costs.rates import rate_card
from reachloop.db.models import (
    CallAttempt,
    CampaignContact,
    CampaignVersion,
    ConsentRecord,
    Contact,
    KnowledgeSet,
    Task,
    ToolInvocation,
    VisitBooking,
    VisitSlot,
)
from reachloop.domain.calls.machine import machine_answered, nobody_spoke
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.calls.transcript import Speaker, ToolCall, Transcript
from reachloop.domain.campaigns.spec import CampaignSpec, ToolName
from reachloop.domain.campaigns.templates import TemplateRegistry
from reachloop.domain.compliance.eligibility import Block, callback_blocks
from reachloop.domain.compliance.rules import IST
from reachloop.domain.grounding import allowed_figures, figure_label, unsourced_statements
from reachloop.domain.languages import Language
from reachloop.llm.registry import model_registry
from reachloop.prompts import Prompt, prompt_registry
from reachloop.security.agent_tokens import issue_agent_token
from reachloop.services.billing import call_charge, charge, voice_rate
from reachloop.services.calls import (
    MAX_CALLBACK_AHEAD,
    CallReport,
    CallService,
    awaiting_result,
    load_spec,
    masked_from_last4,
)
from reachloop.services.common import Actor, KeyRing, audit, conflict, not_found
from reachloop.services.contact_memory import call_memory_text
from reachloop.services.dial_facts import attempt_number, dialing_number, load_dial_facts, platform_number
from reachloop.services.knowledge import KnowledgeService, knowledge_pack
from reachloop.services.opt_outs import block_phone_hash
from reachloop.services.usage import CostOwner, call_lines

logger = logging.getLogger("reachloop.agent")
# A call may run this much past its campaign's hard stop while the agent says goodbye.
MAX_CALL_GRACE_SECONDS = 30

AGENT = Actor("agent", "voice-agent", "campaign_manager")
TOKEN_GRACE = timedelta(minutes=15)
SLOT_LEAD_TIME = timedelta(hours=2)  # a slot starting sooner is not offered
MAX_SLOTS = 3
LOOKUP_EMBED_SECONDS = 0.8  # the query embedding; full-text search alone after that
LOOKUP_STATEMENT_MS = 1000  # each search query in the database
QUESTION_TASK_DUE = timedelta(hours=4)
# Prices characters the agent could not attribute to a voice model, when the campaign's own
# voices cannot be read.
DEFAULT_TTS_MODEL = "bulbul:v4-flash"

_REFUSALS = {
    Block.OUTSIDE_LEGAL_WINDOW: "That time is outside the hours we may call (09:00 to 21:00).",
    Block.OUTSIDE_CAMPAIGN_WINDOW: "That time is outside the calling hours or days for this campaign.",
    Block.ENQUIRY_PERIOD_EXPIRED: "That is after the period we may call about this enquiry.",
    Block.NO_CONSENT: "We cannot call back without the person's consent.",
    Block.OPTED_OUT: "This number has asked not to be called.",
}


_ISO_TIME = re.compile(r"(\d)T(\d)")


def _readable_times(text: str) -> str:
    """ "2026-12-12T10:30" as "2026-12-12 10:30", so the hour reads as a figure."""
    return _ISO_TIME.sub(r"\1 \2", text)


@dataclass(frozen=True)
class CallMaterial:
    pack: str
    language: Language
    opening: str
    context: str
    prompt: Prompt
    instructions: str
    # Where every figure the agent states must come from: the pack, the call context, the
    # opening and the campaign's own text, not the prompt's wording.
    sources: tuple[str, ...]


class ToolRefused(Exception):
    """The arguments are valid but the request cannot be met; the message goes to the model."""


def _offered_slot_id(reference: str, offered: list[dict[str, Any]]) -> str:
    """The slot a book_visit argument means, among those this call's list_visit_slots returned.

    Only an offered slot can be booked. The agent's model copies a long slot_id badly: on live calls
    it wrote "2026-12-21_10:30", "slot_20261219_1030" and "slot_12345". So a reference is accepted
    when it is an offered slot_id; or when its digits spell the start of exactly one offered slot
    (date and time, in any punctuation); or when only one slot was offered and the reference names
    no date and time, which is the slot the person was asked about. Anything else is refused, with the
    open slots.
    """
    ids = {str(slot["slot_id"]): slot for slot in offered}
    if reference in ids:
        return reference
    starts: dict[str, list[str]] = {}
    for slot_id, slot in ids.items():
        local = datetime.fromisoformat(str(slot["starts_at"])).astimezone(IST)
        for key in (local.isoformat(), local.strftime("%Y%m%d%H%M")):
            starts.setdefault(key, []).append(slot_id)
    digits = "".join(ch for ch in reference if ch.isdigit())
    matches = starts.get(reference.strip()) or starts.get(digits) or []
    if len(matches) == 1:
        return matches[0]
    if not offered:
        raise ToolRefused(
            "Nothing is booked. Call list_visit_slots first, wait for its answer, then book one of its slots."
        )
    if len(ids) == 1 and len(digits) < 12:  # a made-up id, not another date and time
        return next(iter(ids))
    open_slots = "; ".join(f"slot_id {slot['slot_id']} = {slot['spoken']}" for slot in offered)
    raise ToolRefused(
        f"Nothing is booked: {reference!r} is not a slot_id from list_visit_slots. Book one of these, "
        f"using its slot_id exactly: {open_slots}. Do not tell the person a visit is booked "
        "unless book_visit succeeds."
    )


def spoken_time(moment: datetime) -> str:
    local = moment.astimezone(IST)
    return local.strftime("%A %d %B, %I:%M %p").replace(" 0", " ")


def _primary_voice_model(spec: CampaignSpec) -> str:
    """The text-to-speech model of the campaign's first language. Never raises: a cost lookup
    must not stop a call's result from being recorded."""
    try:
        voices = voices_for(spec)
    except LookupError:
        return DEFAULT_TTS_MODEL
    primary = voices.get(spec.persona.languages[0].value) if spec.persona.languages else None
    voice = primary or next(iter(voices.values()), None)
    return voice.model if voice else DEFAULT_TTS_MODEL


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
        inbound = attempt.direction == "inbound"
        # A caller reached us on an inbound line: no number of ours dials out.
        number = (
            None if inbound else await attempt_number(session, attempt, spec, platform_number(self._settings))
        )
        cipher = await self._keyring.cipher(session, attempt.workspace_id)
        call_to = cipher.decrypt_text(contact.phone_ciphertext, "contact.phone")
        material = await self._material(session, attempt, version, spec, contact, now=now)
        pack, language, opening = material.pack, material.language, material.opening
        prompt, instructions = material.prompt, material.instructions
        # A caller ID on a Sarvam connection of its own (its trunk_ref) calls over that connection;
        # the platform's number and a caller ID without one use the platform's connection.
        connection = None
        if number is not None:
            connection = number.trunk_ref or self._settings.sarvam_connection_id
        languages = [lang.value for lang in spec.persona.languages]

        audit(
            session,
            attempt.workspace_id,
            AGENT,
            "call.context_issued",
            target_type="call_attempt",
            target_id=attempt.id,
            data={
                "prompt": prompt.ref,
                "language": language.value,
                "direction": attempt.direction,
                "number_source": number.source if number else None,
            },
        )
        return AgentContext(
            attempt_id=attempt.id,
            call_to=call_to,
            contact_name=(contact.name or "").strip() or None,
            caller_number=number.number_e164 if number else None,
            connection_id=connection,
            opening_language=language.value,
            opening_text=opening,
            languages=languages,
            instructions=instructions,
            prompt_ref=prompt.ref,
            prompt_sha256=prompt.sha256,
            tools=tool_specs(spec.tools, languages),
            keyterms=keyterms(spec, contact.fields, pack),
            limits=CallLimits(
                soft_wrap_seconds=spec.calling.soft_wrap_seconds,
                hard_stop_seconds=spec.calling.hard_stop_seconds,
            ),
            grounding_sources=list(material.sources),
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
            # setting, and leaves the transaction usable, if a query is cancelled. A question asked
            # on an earlier call (or on WhatsApp) comes from the shared cache without a search.
            cached = False
            try:
                async with session.begin_nested():
                    await session.execute(
                        text("SELECT set_config('statement_timeout', :ms, true)"),
                        {"ms": str(LOOKUP_STATEMENT_MS)},
                    )
                    found = await self._knowledge.search_cached(
                        session,
                        attempt.workspace_id,
                        spec.knowledge.knowledge_set_id,
                        args.query,
                        purpose="call",
                        embed_timeout=LOOKUP_EMBED_SECONDS,
                    )
                    passages, cached = found.passages, found.cached
                    await session.execute(text("SET LOCAL statement_timeout TO DEFAULT"))
            except DBAPIError as exc:
                logger.warning(
                    "knowledge lookup failed: %s",
                    type(exc.orig).__name__,
                    extra={"event": "agent.knowledge_lookup_failed", "reason": type(exc.orig).__name__},
                )
                passages = []
            # Outside the savepoint, so a cancelled search query does not undo the line.
            if not cached:
                await self._knowledge.record_query_embedding(
                    session,
                    CostOwner.call(attempt),
                    spec.knowledge.knowledge_set_id,
                    args.query,
                    kind="embedding:knowledge_query",
                )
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

    async def _offered_slots(self, session: AsyncSession, attempt: CallAttempt) -> list[dict[str, Any]]:
        """The slots of this call's latest successful list_visit_slots, as it returned them."""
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
        return [dict(slot) for slot in (last or {}).get("slots", [])]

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
        slot_id = _offered_slot_id(args.slot_id, await self._offered_slots(session, attempt))
        slot = await session.scalar(
            select(VisitSlot).where(VisitSlot.id == uuid.UUID(slot_id)).with_for_update()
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
        number = await dialing_number(session, spec, platform_number(self._settings))
        facts = await load_dial_facts(
            session,
            spec,
            [tuple(row)],
            now=now,
            number=number,
            requested_callbacks=frozenset({attempt.contact_id}),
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

    async def _material(
        self,
        session: AsyncSession,
        attempt: CallAttempt,
        version: CampaignVersion,
        spec: CampaignSpec,
        contact: Contact,
        *,
        now: datetime,
    ) -> CallMaterial:
        """What the agent is given for a call: its knowledge pack, opening and instructions."""
        if attempt.direction != "inbound" and spec.experiment is not None:
            # The A/B variant this person was given: its opening line and script note.
            variant = await session.scalar(
                select(CampaignContact.variant).where(
                    CampaignContact.campaign_id == attempt.campaign_id,
                    CampaignContact.contact_id == attempt.contact_id,
                )
            )
            spec = spec.for_variant(variant)
        pack = ""
        if spec.knowledge.knowledge_set_id is not None:
            knowledge = await session.get(KnowledgeSet, spec.knowledge.knowledge_set_id)
            if knowledge is not None and knowledge.status == "approved":
                pack = knowledge_pack(knowledge, max_tokens=spec.knowledge.max_pack_tokens)

        inbound = attempt.direction == "inbound"
        template = self._templates.get(version.template_key, version.template_version)
        language = opening_language(spec, contact.language)
        if inbound:
            language, opening = render_inbound_opening(spec, language)
        else:
            opening = render_opening(spec, language, contact.name, contact.fields)
        cipher = await self._keyring.cipher(session, attempt.workspace_id)
        context_text = call_context(
            spec,
            contact_name=contact.name,
            fields=contact.fields,
            subject_is_minor=contact.subject_is_minor,
            now=now,
            memory=await call_memory_text(session, cipher, contact.id, attempt.campaign_id, now=now),
        )
        prompt = (
            prompt_registry().get("voice_agent_inbound", self._settings.agent_inbound_prompt_version)
            if inbound
            else prompt_registry().get("voice_agent", self._settings.agent_prompt_version)
        )
        instructions = build_instructions(
            prompt,
            spec,
            template_title=template.meta.title,
            template_description=template.meta.description,
            knowledge_pack=pack,
            context=context_text,
        )
        sources = (
            pack,
            context_text,
            opening,
            *campaign_sources(
                spec, template_title=template.meta.title, template_description=template.meta.description
            ),
        )
        return CallMaterial(pack, language, opening, context_text, prompt, instructions, sources)

    # --- Figures check ------------------------------------------------------------------------

    async def _check_figures(
        self, session: AsyncSession, attempt: CallAttempt, transcript: Transcript, *, now: datetime
    ) -> int:
        """Flag a call on which the agent stated figures that none of its sources give.

        Sarvam runs the model, so a figure cannot be replaced before it is spoken. Instead the
        agent's turns are checked at hang-up against what it was given (rebuilt as at the call's
        start), the tool results and the person's own words, and a counsellor gets a review task
        to correct anything wrong with the person. Returns the number of sentences flagged.
        """
        version, spec = await load_spec(session, attempt.campaign_version_id)
        contact = await session.get(Contact, attempt.contact_id)
        if contact is None:
            return 0
        started = attempt.started_at or transcript.started_at
        material = await self._material(session, attempt, version, spec, contact, now=started)
        sources = [
            *material.sources,
            *(
                _readable_times(json.dumps(call.result, ensure_ascii=False, default=str))
                for call in transcript.tool_calls
                if call.result
            ),
            *(turn.text for turn in transcript.turns if turn.speaker is Speaker.CALLER),
        ]
        found = unsourced_statements(
            (turn.text for turn in transcript.turns if turn.speaker is Speaker.AGENT),
            allowed_figures(sources),
        )
        if not found:
            return 0
        values = sorted({value for statement in found for value in statement.figures})
        listed = ", ".join(figure_label(value) for value in values[:6])
        session.add(
            Task(
                workspace_id=attempt.workspace_id,
                contact_id=attempt.contact_id,
                campaign_id=attempt.campaign_id,
                kind="review",
                reason=f"Check the call: the agent said figures its sources do not give ({listed})"[:200],
                due_at=now + QUESTION_TASK_DUE,
                created_at=now,
            )
        )
        # Counts only: the figures themselves may be personal data.
        audit(
            session,
            attempt.workspace_id,
            AGENT,
            "call.unsourced_figures",
            target_type="call_attempt",
            target_id=attempt.id,
            data={"sentences": len(found), "figures": len(values)},
        )
        return len(found)

    # --- Sarvam's result ----------------------------------------------------------------------

    async def sarvam_result(
        self, session: AsyncSession, attempt_id: uuid.UUID, payload: SarvamCallResult, *, now: datetime
    ) -> CallAttempt:
        """Record the result Sarvam posted for a call it placed.

        A connected call's outcome comes from the tool calls recorded during it: do-not-call,
        else a callback unless a visit was booked, else the analyser decides. Sarvam reports no
        answering-machine result, so its app must not talk to voicemail (its Voicemail setting off).
        """
        attempt = await session.scalar(
            select(CallAttempt).where(CallAttempt.id == attempt_id).with_for_update()
        )
        if attempt is None:
            raise not_found("Call attempt")
        outcome = system_outcome_for_status(payload.status, payload.failure_reason)
        answered_at = transcript = callback_at = None
        spec_stop: int | None = None
        silent = False
        if outcome is SystemOutcome.CONNECTED:
            answered_at = now - timedelta(seconds=payload.duration or 0)
            tool_calls = await self._tool_calls(session, attempt.id)
            outcome, callback_at = conversation_outcome(tool_calls)
            if outcome is SystemOutcome.CALL_BACK_LATER and not (
                callback_at is not None and now < callback_at <= now + MAX_CALLBACK_AHEAD
            ):
                outcome, callback_at = SystemOutcome.CONNECTED, None
            _, spec = await load_spec(session, attempt.campaign_version_id)
            spec_stop = spec.calling.hard_stop_seconds
            contact = await session.get(Contact, attempt.contact_id)
            language = opening_language(spec, contact.language if contact else None)
            recorder = TranscriptRecorder(attempt.id, answered_at, language.value)
            for turn in payload.interaction_transcript or ():
                role = turn.role.strip().lower()
                if role in ("agent", "assistant", "user"):
                    # Sarvam sends each turn in English; the language spoken is not known per turn.
                    speaker = Speaker.CALLER if role == "user" else Speaker.AGENT
                    recorder.turn(speaker, turn.en_text, language=None)
            recorder.tool_calls = tool_calls[:100]
            transcript = recorder.build(ended_at=now, end_reason=f"sarvam:{payload.status}"[:100])
            # Sarvam reports no answering-machine result: a voicemail greeting or a network message
            # comes back as a connected call. Found from the transcript, it is recorded as voicemail,
            # retried in another band, not analysed, and not charged.
            if outcome is SystemOutcome.CONNECTED and machine_answered(transcript.turns, tool_calls):
                outcome = SystemOutcome.VOICEMAIL
            elif outcome is SystemOutcome.CONNECTED and nobody_spoke(transcript.turns, tool_calls):
                # Picked up, then silence: nobody to analyse, so it counts as unanswered.
                outcome, silent = SystemOutcome.NO_ANSWER, True

        # Only the Sarvam app's "Max call length" ends a call; the campaign's hard stop cannot be sent
        # with it. A longer call means that dashboard setting is missing or too long, and every
        # minute of it is billed.
        over_limit = bool(
            payload.duration
            and spec_stop is not None
            and payload.duration > spec_stop + MAX_CALL_GRACE_SECONDS
        )
        if over_limit:
            logger.warning(
                "call %s ran %.0f s, past its campaign's %d s hard stop; check the max call length "
                "in the Sarvam app",
                attempt.id,
                payload.duration,
                spec_stop,
                extra={
                    "event": "call.over_limit",
                    "attempt_id": attempt.id,
                    "duration_s": payload.duration,
                    "hard_stop_s": spec_stop,
                },
            )
        if awaiting_result(attempt):
            audit(
                session,
                attempt.workspace_id,
                AGENT,
                "call.provider_result",
                target_type="call_attempt",
                target_id=attempt.id,
                data={
                    "provider": "sarvam",
                    "provider_attempt_id": payload.attempt_id,
                    "interaction_id": payload.interaction_id,
                    "status": payload.status,
                    "duration": payload.duration,
                    "failure_reason": (payload.failure_reason or "")[:200] or None,
                    "over_max_length": over_limit,
                },
            )
        result = CallResult(
            system_outcome=outcome,
            ended_at=now,
            answered_at=answered_at,
            amd_result="silent" if silent else ("transcript" if outcome is SystemOutcome.VOICEMAIL else None),
            transcript=transcript,
            callback_at=callback_at,
            usage=UsageReport(),  # priced per connected minute: see _record_usage
            number_invalid=number_not_in_service(payload.status, payload.failure_reason),
        )
        return await self.report(session, attempt_id, result, now=now)

    async def _tool_calls(self, session: AsyncSession, attempt_id: uuid.UUID) -> list[ToolCall]:
        """The call's tool calls as the agent API recorded them, oldest first."""
        rows = await session.scalars(
            select(ToolInvocation)
            .where(ToolInvocation.call_attempt_id == attempt_id)
            .order_by(ToolInvocation.id)
            .limit(100)
        )
        return [
            ToolCall(
                name=ToolName(row.name),
                arguments=row.arguments or {},
                ok=row.ok,
                result=row.result,
                error=(row.error or None) and row.error[:500],
                at=row.created_at,
            )
            for row in rows
            if row.name in ToolName._value2member_map_
        ]

    # --- Report ------------------------------------------------------------------------------

    async def report(
        self, session: AsyncSession, attempt_id: uuid.UUID, result: CallResult, *, now: datetime
    ) -> CallAttempt:
        # Locked, so two copies of the same report cannot both see the attempt open and both
        # record its usage.
        attempt = await session.scalar(
            select(CallAttempt).where(CallAttempt.id == attempt_id).with_for_update()
        )
        if attempt is None:
            raise not_found("Call attempt")
        first_report = awaiting_result(attempt)
        report = CallReport(
            system_outcome=result.system_outcome,
            ended_at=result.ended_at,
            answered_at=result.answered_at,
            sip_status=result.sip_status,
            amd_result=result.amd_result,
            transcript=result.transcript,
            callback_at=result.callback_at,
            turn_latency=result.turn_latency,
            number_invalid=result.number_invalid,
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
        if first_report and result.usage is not None:
            await self._record_usage(session, attempt, result.usage)
        if first_report and talked and result.transcript is not None:
            try:
                async with session.begin_nested():  # a fault here never loses the call's result
                    await self._check_figures(session, attempt, result.transcript, now=now)
            except Exception:
                logger.exception(
                    "figure check failed for attempt %s",
                    attempt.id,
                    extra={"event": "call.figure_check_error", "attempt_id": attempt.id},
                )
        return attempt

    async def _record_usage(self, session: AsyncSession, attempt: CallAttempt, usage: UsageReport) -> None:
        """The dial's vendor lines: the Sarvam agent and telephony per connected minute, and any
        speech or model use the agent reported itself."""
        _, spec = await load_spec(session, attempt.campaign_version_id)
        session.add_all(
            call_lines(
                CostOwner.call(attempt),
                usage,
                connected_seconds=attempt.duration_seconds or 0,
                fallback_tts_model=_primary_voice_model(spec),
                card=rate_card(),
                registry=model_registry(),
            )
        )
