"""The WhatsApp assistant: AI to understand and talk, rules to decide and act.

Rules run first, in the inbox (services/inbound.py): STOP, button taps, list choices, finished
Flows and a bare greeting are answered by the rule-based conversation (services/conversations.py)
with no model. A typed message is written to the contact's timeline and queued as an
assistant_turn job, a few seconds later so that a burst of messages gets one answer; every
analysed call queues one too. The journey worker runs the job in three steps:

1. prepare (one transaction): the campaign, the knowledge pack plus passages retrieved for the
   messages, the contact's notes and recent timeline, and the facts on record;
2. ask (no transaction): one strict JSON answer from the model gateway, holding the reply, one
   action from a fixed list and the updated notes. An answer that breaks the schema or a rule is sent
   back once with its problems (domain/assistant.py). Every figure in the reply must come from a source;
3. apply (one transaction): carry out the action with the code the buttons use (visit times,
   brochure, directions), or schedule the call after the calling-hours, consent and opt-out checks
   and confirm it with fixed text naming the time actually booked; queue the reply; save the notes.

When the model is down, its answer stays invalid or its confidence is low, the person gets the
rule-based acknowledgement and a counsellor gets a task, as before the assistant existed. A
counsellor can pause the assistant for one contact; that contact's typed messages become tasks.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.analysis.call_analyser import prompt_fields
from reachloop.channels.whatsapp import ButtonsReply, ReplyButton, SessionContent, TextReply, clip
from reachloop.config import Settings
from reachloop.db.models import (
    CampaignContact,
    CampaignRun,
    ConsentRecord,
    Contact,
    ContactMemory,
    ConversationTurn,
    JourneyJob,
    KnowledgeSet,
    OptOut,
    Outcome,
    Task,
)
from reachloop.domain.assistant import (
    MIN_CONFIDENCE,
    Action,
    Answer,
    CallTime,
    Trigger,
    answer_json_schema,
    calling_hours,
    check_answer,
    grounded_reply,
    repeats,
    unsourced_problem,
)
from reachloop.domain.campaigns.spec import CampaignSpec, PlaybookAction
from reachloop.domain.compliance.eligibility import Block, callback_blocks
from reachloop.domain.compliance.rules import IST
from reachloop.domain.compliance.windows import next_band_start
from reachloop.domain.memory import (
    Memory,
    OnRecord,
    TimelineEntry,
    render_memory,
    render_on_record,
    render_timeline,
    short_moment,
)
from reachloop.domain.replies import Intent
from reachloop.knowledge.search import Passage
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.registry import model_registry
from reachloop.llm.types import (
    Attribution,
    BudgetExceeded,
    ChatMessage,
    JsonSchemaFormat,
    ModelCall,
    ModelError,
)
from reachloop.observability import tracing
from reachloop.prompts import Prompt
from reachloop.security.crypto import FieldCipher
from reachloop.services.calls import MAX_CALLBACK_AHEAD, masked_from_last4
from reachloop.services.common import Actor, KeyRing, audit
from reachloop.services.contact_memory import (
    TIMELINE_LIMIT,
    memory_row,
    on_record,
    read_memory,
    save_memory,
    timeline,
    window_open,
)
from reachloop.services.conversations import (
    ACK_EVERY,
    Conversation,
    Talk,
    acknowledgement,
    long_time,
    short_time,
)
from reachloop.services.conversations import Answer as RuleAnswer
from reachloop.services.dial_facts import dialing_number, load_dial_facts, platform_number
from reachloop.services.knowledge import KnowledgeService, knowledge_pack
from reachloop.services.usage import CostOwner, model_call_lines

logger = logging.getLogger("reachloop.assistant")

PURPOSE = "whatsapp_assistant"
SCHEMA_NAME = "whatsapp_answer"
MAX_ROUNDS = 2  # the first answer and one repair
PENDING_LIMIT = 6  # typed messages answered at once
TIMELINE_CHARS = 4000  # recent turns; the memory summary carries what is older
PASSAGE_LIMIT = 4
EMBED_TIMEOUT_SECONDS = 2.0
# A model outage is retried this many job attempts before the rule-based answer goes out.
MODEL_ATTEMPTS = 2
MODEL_RETRY_DELAY = timedelta(seconds=15)
REPLY_TASK_DUE = timedelta(hours=1)
HANDOFF_TASK_DUE = timedelta(minutes=30)
CALLBACK_CONSENT_DAYS = 7
ASAP_LEAD = timedelta(minutes=2)

ASSISTANT = Actor("agent", "whatsapp-assistant", "owner")

# Actions that the rule-based conversation answers, as if the person had tapped the button.
RULE_INTENTS = {
    Action.OFFER_VISIT_TIMES: Intent.BOOK_VISIT,
    Action.SHOW_MY_VISIT: Intent.MY_VISIT,
    Action.SEND_BROCHURE: Intent.BROCHURE,
    Action.SEND_DIRECTIONS: Intent.DIRECTIONS,
}
_WINDOW_BLOCKS = {Block.OUTSIDE_CAMPAIGN_WINDOW, Block.OUTSIDE_LEGAL_WINDOW}


async def enqueue_turn(
    session: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    contact_id: uuid.UUID,
    campaign_id: uuid.UUID,
    campaign_version_id: uuid.UUID,
    step: dict[str, Any],
    key: str,
    run_at: datetime,
    call_attempt_id: uuid.UUID | None = None,
    outcome_id: uuid.UUID | None = None,
) -> None:
    await session.execute(
        insert(JourneyJob)
        .values(
            workspace_id=workspace_id,
            contact_id=contact_id,
            campaign_id=campaign_id,
            campaign_version_id=campaign_version_id,
            call_attempt_id=call_attempt_id,
            outcome_id=outcome_id,
            kind="assistant_turn",
            step=step,
            idempotency_key=key[:200],
            run_at=run_at,
        )
        .on_conflict_do_nothing(index_elements=["workspace_id", "idempotency_key"])
    )


# --- What a turn works from ------------------------------------------------------------------


@dataclass
class Prepared:
    trigger: Trigger
    talk: Talk
    memory: Memory
    version: int
    record: OnRecord
    history: list[TimelineEntry]  # the timeline before the messages being answered
    pending: list[TimelineEntry]  # the typed messages being answered (message turns only)
    pending_refs: list[str]
    pack: str
    passages: list[Passage]
    event: str
    values: dict[str, Any]  # the prompt's variables
    sources: list[str]  # what a figure in the reply may come from
    # A message turn always answers; after a call, only inside the service window and while no
    # counsellor has paused the assistant.
    may_send: bool = True


@dataclass
class Settled:
    """The turn ended in prepare: nothing for the model to do."""

    status: str  # "done" or "skipped"
    result: dict[str, Any]


@dataclass(frozen=True)
class Asked:
    answer: Answer | None
    reply: str = ""  # the grounded reply
    replaced: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    model: str | None = None
    rounds: int = 0
    calls: tuple[ModelCall, ...] = field(default=())
    failure: str | None = None
    retryable: bool = False

    @property
    def usable(self) -> bool:
        return self.answer is not None and not self.errors and self.failure is None


class WhatsAppAssistant:
    def __init__(
        self,
        settings: Settings,
        keyring: KeyRing,
        gateway: ModelGateway,
        prompt: Prompt,
        knowledge: KnowledgeService | None,
        conversation: Conversation,
    ) -> None:
        if prompt.repair is None:
            raise ValueError("the WhatsApp assistant prompt needs a repair message")
        self._settings = settings
        self._keyring = keyring
        self._gateway = gateway
        self.prompt = prompt
        self._knowledge = knowledge
        self._conversation = conversation

    # --- 1. Prepare --------------------------------------------------------------------------

    async def prepare(self, session: AsyncSession, job: JourneyJob, now: datetime) -> Prepared | Settled:
        trigger: Trigger = "call" if job.step.get("trigger") == "call" else "message"
        contact = await session.get(Contact, job.contact_id)
        if contact is None or contact.invalid_reason is not None:
            return Settled("skipped", {"skipped": "contact_unavailable"})
        if contact.opted_out_at is not None or await _opted_out(session, contact):
            return Settled("skipped", {"skipped": "opted_out"})
        cipher = await self._keyring.cipher(session, job.workspace_id)
        row = await memory_row(session, contact.id)

        pending: list[ConversationTurn] = []
        if trigger == "message":
            if await _superseded(session, job):
                return Settled("skipped", {"skipped": "superseded"})  # a later job answers them all
            pending = await _pending_messages(session, contact.id, now)
            if not pending:
                return Settled("skipped", {"skipped": "already_answered"})
            if row is not None and row.assistant_paused_at is not None:
                return Settled("done", await self._paused(session, job, contact, pending, cipher, now))
            received_at = datetime.fromisoformat(job.step["received_at"])
            own_number = job.step.get("own_number")
            ref = str(job.step.get("message_id") or job.id)
        else:
            received_at = row.last_inbound_at if row and row.last_inbound_at else now
            own_number = row.last_inbound_number if row else None
            ref = f"call:{job.call_attempt_id}"

        talk = await self._conversation.talk_for(
            session,
            job.workspace_id,
            contact,
            ref=ref,
            received_at=received_at,
            own_number=own_number,
            campaign_id=job.campaign_id,
            now=now,
            cipher=cipher,
        )
        if talk is None:
            return Settled("skipped", {"skipped": "no_campaign"})

        entries = await timeline(session, cipher, contact.id, limit=TIMELINE_LIMIT)
        pending_refs = [p.source_ref for p in pending]
        history = [e for e in entries if e.ref not in pending_refs]
        pending_entries = [
            TimelineEntry(
                at=p.at,
                channel="whatsapp",
                speaker="person",
                kind=p.kind,
                text=_decrypt(cipher, p),
                ref=p.source_ref,
            )
            for p in pending
        ]
        record = await on_record(session, contact.id, talk.campaign_id, row, now, cipher)
        memory = read_memory(row, cipher)
        pack = await _pack(session, talk.spec)
        query = " ".join(e.text for e in pending_entries)[-600:]
        if trigger == "call":
            query = ""
        passages = await self._passages(session, job, talk.spec, query)
        event = (
            message_event(pending_entries)
            if trigger == "message"
            else await _call_event(session, job, talk.spec, record)
        )
        values = self.prompt_values(talk, contact, record, memory, history, passages, pack, event, now)
        sources = [
            pack,
            values["now"],
            values["contact"],
            values["on_record"],
            values["calling_hours"],
            *(p.content for p in passages),
            # What we already sent on WhatsApp: grounded when it went, or the system's own
            # confirmations ("We will call you on ..."). Never the person's words, the memory or a
            # call summary: those may hold figures no source gives.
            *_sent_by_us(history),
        ]
        return Prepared(
            trigger=trigger,
            talk=talk,
            memory=memory,
            version=row.version if row else 0,
            record=record,
            history=history,
            pending=pending_entries,
            pending_refs=pending_refs,
            pack=pack,
            passages=passages,
            event=event,
            values=values,
            sources=sources,
            may_send=trigger == "message"
            or (record.whatsapp_window_open and (row is None or row.assistant_paused_at is None)),
        )

    async def _passages(
        self, session: AsyncSession, job: JourneyJob, spec: CampaignSpec, query: str
    ) -> list[Passage]:
        set_id = spec.knowledge.knowledge_set_id
        if not query.strip() or set_id is None or self._knowledge is None:
            return []
        knowledge = await session.get(KnowledgeSet, set_id)
        if knowledge is None or knowledge.status != "approved":
            return []
        cached = False
        with tracing.observe(
            "retrieve-knowledge",
            as_type="retriever",
            input=tracing.content({"query": query}),
            metadata={"knowledge_set_id": str(set_id), "limit": PASSAGE_LIMIT},
        ) as retrieval:
            try:
                async with session.begin_nested():
                    found = await self._knowledge.search_cached(
                        session,
                        job.workspace_id,
                        set_id,
                        query,
                        purpose="whatsapp",
                        limit=PASSAGE_LIMIT,
                        embed_timeout=EMBED_TIMEOUT_SECONDS,
                    )
                    passages, cached = found.passages, found.cached
            except Exception as exc:  # noqa: BLE001  the pack still answers most questions
                logger.warning("knowledge search failed for an assistant turn", exc_info=True)
                passages = []
                retrieval.update(level="WARNING", status_message=f"search failed: {type(exc).__name__}")
            retrieval.update(
                output=tracing.content(
                    [{"document": p.document, "section": p.section, "content": p.content} for p in passages]
                ),
                metadata={
                    "cached": cached,
                    "passages": len(passages),
                    "chunk_ids": [str(p.chunk_id) for p in passages],
                    "scores": [round(p.score, 4) for p in passages],
                },
            )
        if not cached:
            await self._knowledge.record_query_embedding(
                session,
                CostOwner.job(job, source_type="journey_job", source_id=job.id),
                set_id,
                query,
                kind="embedding:assistant_query",
            )
        return passages

    def prompt_values(
        self,
        talk: Talk,
        contact: Contact,
        record: OnRecord,
        memory: Memory,
        history: list[TimelineEntry],
        passages: list[Passage],
        pack: str,
        event: str,
        now: datetime,
    ) -> dict[str, Any]:
        spec = talk.spec
        local = now.astimezone(IST)
        contact_lines = [
            f"Name: {contact.name.strip()}" if contact.name and contact.name.strip() else "Name: not given",
            *(
                f"{spec.field(k).label if spec.field(k) else k}: {v}"
                for k, v in prompt_fields(spec, contact.fields).items()
            ),
        ]
        if contact.subject_is_minor:
            contact_lines.append("The student is a minor: talk with the parent or guardian.")
        return {
            "persona_name": spec.persona.name,
            "institution_name": talk.institution,
            "languages": ", ".join(lang.value for lang in spec.persona.languages),
            "goal": spec.goal.description,
            "success_definition": spec.goal.success_definition,
            "script_steps": "\n".join(f"{n}. {q}" for n, q in enumerate(spec.script.questions, 1)) or "-",
            "campaign_rules": "\n".join(f"- {g}" for g in spec.script.guardrails) or "-",
            "knowledge_pack": pack or "(empty: say a counsellor will confirm any detail)",
            "calling_hours": _hours(spec),
            "now": f"{local:%A %d %B %Y, %H:%M} India time",
            "contact": "\n".join(contact_lines),
            "on_record": render_on_record(record),
            "memory": render_memory(memory),
            "timeline": render_timeline(history, max_chars=TIMELINE_CHARS),
            "passages": "\n".join(
                f"[{n}] {p.section or p.document}: {' '.join(p.content.split())[:800]}"
                for n, p in enumerate(passages, 1)
            )
            or "(none found)",
            "event": event,
        }

    async def _paused(
        self,
        session: AsyncSession,
        job: JourneyJob,
        contact: Contact,
        pending: list[ConversationTurn],
        cipher: FieldCipher,
        now: datetime,
    ) -> dict[str, Any]:
        """A counsellor is handling this person: their messages become one task, as before."""
        texts = " / ".join(_decrypt(cipher, p) for p in pending)
        session.add(
            Task(
                workspace_id=job.workspace_id,
                contact_id=contact.id,
                campaign_id=job.campaign_id,
                kind="reply",
                reason=f"WhatsApp reply from {masked_from_last4(contact.phone_last4)}: {texts}"[:200],
                due_at=now + REPLY_TASK_DUE,
                created_at=now,
            )
        )
        return {"answer": "paused", "task": True, "messages": len(pending)}

    # --- 2. Ask ------------------------------------------------------------------------------

    async def ask(self, prepared: Prepared, attribution: Attribution, now: datetime) -> Asked:
        languages = [lang.value for lang in prepared.talk.spec.persona.languages]
        messages: list[ChatMessage] = self.prompt.render(**prepared.values)
        response_format = JsonSchemaFormat(SCHEMA_NAME, answer_json_schema(languages))
        calls: list[ModelCall] = []
        payload: dict[str, Any] | None = None
        model: str | None = None
        errors: tuple[str, ...] = ()
        answer: Answer | None = None
        # The last answer that passed every check, kept in case the rewrite asked for an unsourced
        # figure comes back worse.
        passed: tuple[Answer, dict[str, Any] | None, str | None] | None = None
        round_number = 0
        with tracing.observe(
            "ask-assistant",
            as_type="chain",
            version=self.prompt.ref,
            metadata={
                "trigger": prepared.trigger,
                "prompt": self.prompt.ref,
                "prompt_sha256": self.prompt.sha256,
            },
        ) as step:
            for round_number in range(1, MAX_ROUNDS + 1):
                try:
                    result = await self._gateway.structured(PURPOSE, messages, response_format, attribution)
                except ModelError as exc:
                    calls.extend(exc.calls)
                    if passed is not None:
                        # Only the rewrite failed: the first answer stands, its unsourced
                        # sentences replaced.
                        errors = ()
                        break
                    step.update(
                        level="ERROR",
                        status_message=f"{type(exc).__name__}: {exc}",
                        metadata={"rounds": round_number},
                    )
                    return Asked(
                        None,
                        errors=errors,
                        model=model,
                        rounds=round_number,
                        calls=tuple(calls),
                        failure=str(exc)[:300],
                        retryable=not isinstance(exc, BudgetExceeded) and payload is None,
                    )
                calls.extend(result.calls)
                payload, model = result.data, result.model
                checked = check_answer(
                    payload,
                    languages,
                    trigger=prepared.trigger,
                    now=now,
                    written=" ".join(entry.text for entry in prepared.pending),
                )
                answer, errors = checked.answer, checked.errors
                problems = list(errors)
                if not errors and answer is not None:
                    passed = (answer, payload, model)
                    unsourced = grounded_reply(answer, prepared.sources)
                    if not unsourced.changed or round_number == MAX_ROUNDS:
                        break
                    # A reply with an unsourced figure is rewritten once rather than patched: a
                    # patched sentence can leave the rest of the reply not making sense.
                    problems = [unsourced_problem(unsourced, prepared.sources)]
                if round_number < MAX_ROUNDS:
                    messages = [
                        *messages,
                        ChatMessage("assistant", json.dumps(payload, ensure_ascii=False)),
                        self.prompt.render_repair(problems),
                    ]
            if errors and passed is not None:
                # The rewrite came back invalid: keep the answer that passed.
                answer, payload, model = passed
                errors = ()
            if errors or answer is None:
                step.update(
                    level="WARNING",
                    status_message="invalid_answer",
                    output=tracing.content(payload),
                    metadata={"rounds": round_number, "errors": len(errors), "model": model},
                )
                return Asked(
                    None,
                    errors=errors,
                    model=model,
                    rounds=round_number,
                    calls=tuple(calls),
                    failure="invalid_answer",
                )
            grounded = grounded_reply(answer, prepared.sources)
            step.update(
                output=tracing.content({"reply": grounded.text, "answer": payload}),
                metadata={
                    "rounds": round_number,
                    "model": model,
                    "action": answer.action.value,
                    "replaced_sentences": len(grounded.replaced),
                },
            )
        return Asked(
            answer,
            reply=grounded.text,
            replaced=grounded.replaced,
            model=model,
            rounds=round_number,
            calls=tuple(calls),
        )

    # --- 3. Apply ----------------------------------------------------------------------------

    async def apply(
        self, session: AsyncSession, job: JourneyJob, prepared: Prepared, asked: Asked, now: datetime
    ) -> dict[str, Any]:
        """Carry out the answer. Raises MemoryConflict when another turn saved the notes first."""
        contact = await session.get(Contact, job.contact_id, with_for_update=True)
        assert contact is not None
        cipher = await self._keyring.cipher(session, job.workspace_id)
        row = await memory_row(session, contact.id, lock=True)
        talk = prepared.talk
        talk.contact, talk.cipher, talk.now = contact, cipher, now
        if prepared.trigger == "message" and await _answered_since(
            session, contact.id, prepared.pending_refs
        ):
            return {"answer": "none", "skipped": "answered_meanwhile"}

        answer = asked.answer if asked.usable else None
        if answer is None or (prepared.trigger == "message" and answer.confidence < MIN_CONFIDENCE):
            result = await self._fallback(session, job, prepared, asked)
            if answer is not None:  # low confidence: the notes may still be kept
                await self._save(session, cipher, prepared, answer, asked, row)
            return result

        contents: list[SessionContent] = []
        note: dict[str, Any] = {}
        reply = asked.reply.strip()
        if reply and _repeated(reply, prepared, now):
            note["repeat_dropped"] = True
            reply = ""
        if reply:
            contents.append(TextReply(body=clip(reply, 4096)))
        action = answer.action
        if action is Action.SCHEDULE_CALL:
            confirmation, note = await self._schedule_call(session, talk, contact, answer.call_at, now)
            contents.append(confirmation)
        elif action in RULE_INTENTS:
            rule: RuleAnswer = await self._conversation.run_intent(session, talk, RULE_INTENTS[action])
            contents.extend(rule.contents)
            note = {"rule": rule.label, **rule.note}
        elif action is Action.HANDOFF:
            last = prepared.pending[-1].text if prepared.pending else "after a call"
            self._task(
                session,
                talk,
                "reply",
                f"WhatsApp: {answer.handoff_reason or 'needs a counsellor'}. Last message: {last}",
                HANDOFF_TASK_DUE,
            )
            note = {"task": True}
        elif action is Action.CONFIRM_NOT_INTERESTED:
            contents.append(
                ButtonsReply(
                    body="Shall we stop calling you about admissions?",
                    buttons=(
                        ReplyButton(id=Intent.NOT_INTERESTED.value, title="Yes, stop calls"),
                        ReplyButton(id=Intent.MENU.value, title="No, keep in touch"),
                    ),
                )
            )
        elif action is Action.CONFIRM_STOP:
            contents.append(
                ButtonsReply(
                    body="Do you want us to stop all messages and calls?",
                    buttons=(
                        ReplyButton(id="stop", title="Yes, stop all"),
                        ReplyButton(id=Intent.MENU.value, title="No, keep them"),
                    ),
                )
            )

        sent = False
        if contents and prepared.may_send and (prepared.trigger == "message" or window_open(row, now)):
            await self._conversation.queue(
                session,
                talk,
                RuleAnswer(f"assistant:{action.value}", contents, {}),
                key=f"wa-assist:{job.id}",
            )
            sent = True
        await self._save(session, cipher, prepared, answer, asked, row)
        audit(
            session,
            job.workspace_id,
            ASSISTANT,
            "assistant.answered",
            target_type="contact",
            target_id=contact.id,
            data={
                "trigger": prepared.trigger,
                "action": action.value,
                "sent": sent,
                "messages": len(contents),
                "model": asked.model,
                "prompt": self.prompt.ref,
                "rounds": asked.rounds,
                "confidence": answer.confidence,
                "replaced_sentences": len(asked.replaced),
            },
        )
        logger.info(
            "assistant turn job=%s trigger=%s action=%s sent=%s rounds=%d replaced=%d",
            job.id,
            prepared.trigger,
            action.value,
            sent,
            asked.rounds,
            len(asked.replaced),
            extra={
                "event": "assistant.turn",
                "trigger": prepared.trigger,
                "action": action.value,
                "sent": sent,
                "rounds": asked.rounds,
                "replaced_sentences": len(asked.replaced),
                "confidence": answer.confidence,
            },
        )
        return {
            "answer": action.value,
            "sent": sent,
            "messages": len(contents) if sent else 0,
            "replaced_sentences": len(asked.replaced),
            **note,
        }

    async def _save(
        self,
        session: AsyncSession,
        cipher: FieldCipher,
        prepared: Prepared,
        answer: Answer,
        asked: Asked,
        row: ContactMemory | None,
    ) -> None:
        await save_memory(
            session,
            cipher,
            workspace_id=prepared.talk.workspace_id,
            contact_id=prepared.talk.contact.id,
            memory=answer.memory,
            read_version=prepared.version,
            model=asked.model,
            prompt_ref=self.prompt.ref,
        )

    async def _fallback(
        self, session: AsyncSession, job: JourneyJob, prepared: Prepared, asked: Asked
    ) -> dict[str, Any]:
        """No usable answer: a counsellor takes the messages, and the person hears so."""
        reason = asked.failure or ("low_confidence" if asked.answer else "invalid_answer")
        if prepared.trigger == "call":
            return {"answer": "none", "fallback": reason}
        talk = prepared.talk
        texts = " / ".join(e.text for e in prepared.pending)
        self._task(
            session,
            talk,
            "reply",
            f"WhatsApp reply from {masked_from_last4(talk.contact.phone_last4)}: {texts}",
            REPLY_TASK_DUE,
        )
        acked = await session.scalar(
            select(
                exists().where(
                    JourneyJob.contact_id == talk.contact.id,
                    JourneyJob.kind.in_(("whatsapp_reply",)),
                    JourneyJob.step["label"].astext.in_(("free_text", "assistant:fallback")),
                    JourneyJob.run_at > talk.now - ACK_EVERY,
                )
            )
        )
        if not acked:
            await self._conversation.queue(
                session,
                talk,
                RuleAnswer("assistant:fallback", [acknowledgement(talk.institution)], {}),
                key=f"wa-assist:{job.id}",
            )
        logger.warning(
            "assistant turn job=%s fell back to the rule-based answer: %s",
            job.id,
            reason,
            extra={"event": "assistant.fallback", "reason": reason},
        )
        return {"answer": "fallback", "fallback": reason, "task": True, "acknowledged": not acked}

    async def _schedule_call(
        self,
        session: AsyncSession,
        talk: Talk,
        contact: Contact,
        call_at: CallTime | None,
        now: datetime,
    ) -> tuple[SessionContent, dict[str, Any]]:
        """Book the call the person asked for, after the same checks a call-back on a call gets.
        The confirmation is fixed text that names the time actually booked."""
        spec = talk.spec
        link = await session.scalar(
            select(CampaignContact)
            .where(CampaignContact.campaign_id == talk.campaign_id, CampaignContact.contact_id == contact.id)
            .with_for_update()
        )
        later = TextReply(
            body=f"Thank you! A counsellor from {talk.institution} will get in touch with you soon. 📞"
        )
        if link is None or link.status == "stopped" or contact.opted_out_at is not None:
            self._task(
                session,
                talk,
                "reply",
                "Asked on WhatsApp to be called; calls to them have stopped",
                REPLY_TASK_DUE,
            )
            return later, {"call": False, "reason": "calls_stopped"}

        # Asking to be called is the person's consent to the call, kept for a week with the message
        # as proof, as for the "call me back" button.
        session.add(
            ConsentRecord(
                workspace_id=talk.workspace_id,
                contact_id=contact.id,
                channel="voice",
                basis="explicit_consent",
                source="Asked for a call on WhatsApp",
                captured_at=talk.received_at,
                proof_ref=f"whatsapp_message:{talk.ref}"[:300],
                expires_at=talk.received_at + timedelta(days=CALLBACK_CONSENT_DAYS),
            )
        )
        await session.flush()

        asked_for = call_at.moment() if call_at is not None else None
        when = asked_for or next_band_start(now + ASAP_LEAD, spec.calling)
        moved = False
        blocks: list[Block] = []
        if when is not None:
            number = await dialing_number(session, spec, platform_number(self._settings))
            facts = (
                await load_dial_facts(
                    session,
                    spec,
                    [(link, contact)],
                    now=now,
                    number=number,
                    requested_callbacks=frozenset({contact.id}),
                )
            )[contact.id]
            blocks = callback_blocks(facts, when, now)
            if blocks and set(blocks) <= _WINDOW_BLOCKS:
                # Outside calling hours: the first time we may call after the one they asked for.
                nearest = next_band_start(max(when, now + ASAP_LEAD), spec.calling)
                if nearest is not None and nearest <= now + MAX_CALLBACK_AHEAD:
                    when, moved = nearest, asked_for is not None
                    blocks = callback_blocks(facts, when, now)
        if when is None or blocks:
            why = blocks[0].value if blocks else "no_calling_time"
            when_text = f" at {short_time(asked_for)}" if asked_for else ""
            self._task(
                session,
                talk,
                "reply",
                f"Asked on WhatsApp to be called{when_text}; not scheduled ({why})",
                REPLY_TASK_DUE,
            )
            return later, {"call": False, "reason": why}

        link.status, link.final_outcome = "pending", None
        link.callback_at = link.next_eligible_at = when
        running = await session.scalar(
            select(
                exists().where(CampaignRun.campaign_id == talk.campaign_id, CampaignRun.status == "running")
            )
        )
        if not running:
            # The dialler calls only while a run is on: a counsellor makes this call instead.
            self._task(
                session,
                talk,
                "follow_up",
                f"Asked on WhatsApp to be called on {short_time(when)}; calling is not running, call them",
                max(when - now, timedelta(minutes=1)),
            )
        audit(
            session,
            talk.workspace_id,
            ASSISTANT,
            "callback.requested",
            target_type="contact",
            target_id=contact.id,
            data={
                "campaign_id": str(talk.campaign_id),
                "at": when.isoformat(),
                "asked_for": asked_for.isoformat() if asked_for else None,
                "moved": moved,
                "source": "whatsapp_assistant",
            },
        )
        # The dialler's call comes from the AI assistant, not a counsellor; the person must not
        # expect a counsellor (seen live, 16 December 2026, after a reply offered "a counsellor call").
        who = (
            f"{spec.persona.name}, our AI assistant," if running else f"A counsellor from {talk.institution}"
        )
        body = f"Done! 📞 {who} will call you on {long_time(when)}."
        if moved:
            body += f"\n\nWe call {_hours(spec, short=True)}, so that is the earliest time we can."
        return TextReply(body=body), {
            "call": True,
            "at": when.isoformat(),
            "moved": moved,
            "dialler": bool(running),
        }

    def _task(self, session: AsyncSession, talk: Talk, kind: str, reason: str, due: timedelta) -> None:
        session.add(
            Task(
                workspace_id=talk.workspace_id,
                contact_id=talk.contact.id,
                campaign_id=talk.campaign_id,
                kind=kind,
                reason=reason[:200],
                due_at=talk.now + due,
                created_at=talk.now,
            )
        )


# How far back a reply counts as already sent. After a call the assistant once sent its message
# from 4 minutes earlier again, word for word.
REPEAT_WINDOW = timedelta(hours=24)


def _sent_by_us(history: list[TimelineEntry]) -> list[str]:
    return [e.text for e in history if e.channel == "whatsapp" and e.speaker in ("assistant", "system")]


def _repeated(reply: str, prepared: Prepared, now: datetime) -> bool:
    """After a call, a reply that repeats anything we sent in the last day; after a message, one
    that repeats our last message. A person who asks the same question twice may get the same
    answer twice, but not a copy of what they just read."""
    ours = [
        e
        for e in prepared.history
        if e.channel == "whatsapp" and e.speaker in ("assistant", "system") and e.at >= now - REPEAT_WINDOW
    ]
    if prepared.trigger == "message":
        ours = ours[-1:]
    return repeats(reply, [e.text for e in ours])


def record_usage(session: AsyncSession, job: JourneyJob, calls: tuple[ModelCall, ...]) -> None:
    owner = CostOwner.job(job, source_type="journey_job", source_id=job.id)
    session.add_all(model_call_lines(owner, f"llm:{PURPOSE}", calls, model_registry()))


# --- Helpers ---------------------------------------------------------------------------------


def _hours(spec: CampaignSpec, *, short: bool = False) -> str:
    calling = spec.calling
    text = calling_hours([d.value for d in calling.days], calling.window_start, calling.window_end)
    return text.replace(" India time", "") if short else text


def _decrypt(cipher: FieldCipher, turn: ConversationTurn) -> str:
    return cipher.decrypt_text(turn.content_ciphertext, f"turn:{turn.source_ref}")


async def _opted_out(session: AsyncSession, contact: Contact) -> bool:
    return bool(
        await session.scalar(
            select(exists().where(OptOut.phone_hash == contact.phone_hash, OptOut.reversed_at.is_(None)))
        )
    )


async def _superseded(session: AsyncSession, job: JourneyJob) -> bool:
    """A later message's turn is waiting: it will answer this message too."""
    return bool(
        await session.scalar(
            select(
                exists().where(
                    JourneyJob.contact_id == job.contact_id,
                    JourneyJob.kind == "assistant_turn",
                    JourneyJob.id != job.id,
                    JourneyJob.status.in_(("scheduled", "running")),
                    JourneyJob.step["trigger"].astext == "message",
                    JourneyJob.created_at > job.created_at,
                )
            )
        )
    )


async def _pending_messages(
    session: AsyncSession, contact_id: uuid.UUID, now: datetime
) -> list[ConversationTurn]:
    """Typed messages since our last WhatsApp reply, inside the service window, oldest first.

    Ordered by when they were recorded, not by the provider's timestamps, so a webhook that arrives
    late is still answered."""
    last_reply = await session.scalar(
        select(func.max(ConversationTurn.created_at)).where(
            ConversationTurn.contact_id == contact_id,
            ConversationTurn.channel == "whatsapp",
            ConversationTurn.speaker.in_(("assistant", "counsellor")),
        )
    )
    query = select(ConversationTurn).where(
        ConversationTurn.contact_id == contact_id,
        ConversationTurn.channel == "whatsapp",
        ConversationTurn.speaker == "person",
        ConversationTurn.kind == "text",
        ConversationTurn.at > now - timedelta(hours=24),
    )
    if last_reply is not None:
        query = query.where(ConversationTurn.created_at > last_reply)
    rows = (
        await session.scalars(query.order_by(ConversationTurn.created_at.desc()).limit(PENDING_LIMIT))
    ).all()
    return list(reversed(rows))


async def _answered_since(session: AsyncSession, contact_id: uuid.UUID, refs: list[str]) -> bool:
    """A reply went out after these messages while the model was thinking (a counsellor, say)."""
    if not refs:
        return False
    newest = await session.scalar(
        select(func.max(ConversationTurn.created_at)).where(ConversationTurn.source_ref.in_(refs))
    )
    if newest is None:
        return False
    return bool(
        await session.scalar(
            select(
                exists().where(
                    ConversationTurn.contact_id == contact_id,
                    ConversationTurn.channel == "whatsapp",
                    ConversationTurn.speaker.in_(("assistant", "counsellor")),
                    ConversationTurn.created_at > newest,
                )
            )
        )
    )


async def _pack(session: AsyncSession, spec: CampaignSpec) -> str:
    if spec.knowledge.knowledge_set_id is None:
        return ""
    knowledge = await session.get(KnowledgeSet, spec.knowledge.knowledge_set_id)
    if knowledge is None or knowledge.status != "approved":
        return ""
    return knowledge_pack(knowledge, max_tokens=spec.knowledge.max_pack_tokens)


def message_event(pending: list[TimelineEntry]) -> str:
    lines = [f"[{short_moment(e.at)}] {' '.join(e.text.split())[:1000]}" for e in pending]
    return "The person wrote on WhatsApp, newest last:\n<messages>\n" + "\n".join(lines) + "\n</messages>"


async def _call_event(session: AsyncSession, job: JourneyJob, spec: CampaignSpec, record: OnRecord) -> str:
    outcome = await session.get(Outcome, job.outcome_id) if job.outcome_id else None
    recorded = None
    if outcome is not None:
        label = (
            outcome.label if outcome.sub_label in ("none", "") else f"{outcome.label} ({outcome.sub_label})"
        )
        recorded = (label, outcome.summary, (outcome.review or {}).get("fields", outcome.fields))
    return call_event_text(recorded, record, await _followup_messages(session, job, spec))


def call_event_text(
    outcome: tuple[str, str | None, dict[str, Any]] | None, record: OnRecord, followups: list[str]
) -> str:
    """The event for a turn after a call: its outcome (label, summary, fields), the window, the playbook."""
    lines = ["A phone call with the person just ended."]
    if outcome is not None:
        label, summary, fields = outcome
        lines += [
            f"Outcome: {label}",
            f"Call summary: {summary or '-'}",
            f"What the call recorded: {json.dumps(fields, ensure_ascii=False, default=str)}",
        ]
    lines.append(
        "The person messaged us in the last 24 hours, so a WhatsApp message can go out now."
        if record.whatsapp_window_open
        else "The person has not messaged us in 24 hours: nothing can be sent now, so leave reply empty."
    )
    lines.append("Follow-up messages from the playbook: " + ("; ".join(followups) if followups else "none"))
    return "\n".join(lines)


async def _followup_messages(session: AsyncSession, job: JourneyJob, spec: CampaignSpec) -> list[str]:
    """The playbook's WhatsApp templates for this contact, so the assistant does not repeat them: the
    ones this call's outcome has already sent, and every one still to go."""
    wanted = JourneyJob.status.in_(("scheduled", "running"))
    if job.outcome_id is not None:
        wanted = or_(wanted, and_(JourneyJob.outcome_id == job.outcome_id, JourneyJob.status == "done"))
    rows = (
        await session.execute(
            select(JourneyJob.step, JourneyJob.status)
            .where(
                JourneyJob.contact_id == job.contact_id,
                JourneyJob.kind == "playbook_step",
                JourneyJob.step["action"].astext == PlaybookAction.SEND_WHATSAPP.value,
                wanted,
            )
            .order_by(JourneyJob.run_at)
        )
    ).all()
    purposes = {t.name: t.purpose for t in spec.whatsapp_templates}
    return [
        f"{step.get('template')} ({purposes.get(str(step.get('template')), 'template')}, "
        f"{'sent' if status == 'done' else 'planned'})"
        for step, status in rows
    ]
