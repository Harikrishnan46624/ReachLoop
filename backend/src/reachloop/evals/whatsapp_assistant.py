"""Evaluation of the WhatsApp assistant: labelled messages through the production turn.

    python -m reachloop.evals.whatsapp_assistant            # live: needs REACHLOOP_SARVAM_API_KEY
    python -m reachloop.evals.whatsapp_assistant --oracle   # checks the dataset and harness only
    python -m reachloop.evals.whatsapp_assistant --case fee_known --json

Each case in evals/whatsapp_assistant/cases.yaml is one turn, built as the service builds it: the
whatsapp_assistant prompt with the Admissions template, the knowledge pack from the conversation
evaluation's fact sheet, the contact, what is on record, the memory and the event. The turn runs
through WhatsAppAssistant.ask, so the answer meets the same JSON Schema, business rules, repair
round and figure grounding as production. Retrieval is out of scope here (the pack holds every
fact); it has its own evaluation. Nothing is sent and no database is used.

A case passes when the action is one a counsellor would accept, a requested call time is the one
the person asked for, the reply is in their language, states the figures it should, states none
it must not, needed no figure replaced, is short enough, and the memory holds no phone number.

Exit codes: 0 the gate passed, 1 it failed, 2 no model provider is configured or no case got an
answer from it (nothing is scored).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from reachloop.config import Settings, get_settings
from reachloop.db.models import Contact
from reachloop.domain.assistant import Action
from reachloop.domain.compliance.rules import IST
from reachloop.domain.grounding import figures
from reachloop.domain.memory import Fact, Memory, OnRecord, TimelineEntry
from reachloop.evals.conversations import CONTACT, FIELDS, load_fact_sheet
from reachloop.knowledge.fact_sheet import render_pack
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ScriptedProvider
from reachloop.llm.registry import model_registry
from reachloop.llm.types import Attribution, ProviderReply, TokenUsage
from reachloop.prompts import prompt_registry
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.assistant import (
    Asked,
    Prepared,
    WhatsAppAssistant,
    call_event_text,
    message_event,
)
from reachloop.services.common import KeyRing
from reachloop.services.conversations import Conversation, Talk, WhatsAppProfile

EVAL_DIR = Path(__file__).resolve().parents[3] / "evals" / "whatsapp_assistant"
NOW = datetime(2026, 12, 8, 11, 0, tzinfo=IST)  # a Tuesday morning, inside the calling window


# --- Dataset ------------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Expect(_Strict):
    actions: list[Action] = Field(min_length=1)
    call_at: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
    language: str
    mentions: list[Decimal] = Field(default_factory=list)
    forbid: list[Decimal] = Field(default_factory=list)
    empty_reply: bool = False

    @property
    def checks_call_time(self) -> bool:
        return "call_at" in self.model_fields_set


class CaseRecord(_Strict):
    visit_at: str | None = None
    visitors: int | None = None
    whatsapp_window_open: bool = True


class CaseMemory(_Strict):
    summary: str = ""
    facts: list[dict[str, str]] = Field(default_factory=list)


class CaseCall(_Strict):
    outcome: str
    summary: str = ""


class Case(_Strict):
    id: str
    trigger: str = Field("message", pattern="^(message|call)$")
    messages: list[str] = Field(default_factory=list)
    on_record: CaseRecord = CaseRecord()
    memory: CaseMemory = CaseMemory()
    call: CaseCall | None = None
    expect: Expect
    oracle_reply: str = ""


def load_cases(path: Path = EVAL_DIR / "cases.yaml") -> list[Case]:
    cases = [Case.model_validate(item) for item in yaml.safe_load(path.read_text(encoding="utf-8"))]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("case ids must be unique")
    return cases


def load_gate(mode: str, path: Path = EVAL_DIR / "gate.yaml") -> dict[str, float]:
    return dict(yaml.safe_load(path.read_text(encoding="utf-8"))[mode])


def _moment(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=IST)


# --- The turn the assistant gets -----------------------------------------------------------------


@dataclass(frozen=True)
class Setup:
    talk: Talk
    contact: Contact
    pack: str


def setup() -> Setup:
    from reachloop.domain.campaigns.templates import template_registry

    template = template_registry().get("admissions")
    institution, sheet = load_fact_sheet()
    spec = template.spec.model_copy(update={"institution_name": institution})
    contact = Contact(name=CONTACT, fields=dict(FIELDS), subject_is_minor=True, language=None)
    talk = Talk(
        workspace_id=uuid.uuid4(),
        contact=contact,
        campaign_id=uuid.uuid4(),
        campaign_version_id=uuid.uuid4(),
        spec=spec,
        institution=institution,
        profile=WhatsAppProfile(),
        ref="eval",
        received_at=NOW,
        own_number=None,
        now=NOW,
    )
    return Setup(talk, contact, render_pack(sheet, max_tokens=spec.knowledge.max_pack_tokens))


def prepared(assistant: WhatsAppAssistant, base: Setup, case: Case) -> Prepared:
    record = OnRecord(
        visit_at=_moment(case.on_record.visit_at) if case.on_record.visit_at else None,
        visitors=case.on_record.visitors,
        whatsapp_window_open=case.on_record.whatsapp_window_open,
    )
    memory = Memory(
        summary=case.memory.summary,
        facts=tuple(Fact(name=f["name"], value=f["value"]) for f in case.memory.facts),
    )
    pending = [
        TimelineEntry(
            at=NOW - timedelta(seconds=30 * (len(case.messages) - n)),
            channel="whatsapp",
            speaker="person",
            kind="text",
            text=text,
            ref=f"{case.id}:{n}",
        )
        for n, text in enumerate(case.messages)
    ]
    if case.trigger == "message":
        event = message_event(pending)
    else:
        outcome = (case.call.outcome, case.call.summary, {}) if case.call else None
        event = call_event_text(outcome, record, [])
    values = assistant.prompt_values(base.talk, base.contact, record, memory, [], [], base.pack, event, NOW)
    return Prepared(
        trigger="message" if case.trigger == "message" else "call",
        talk=base.talk,
        memory=memory,
        version=0,
        record=record,
        history=[],
        pending=pending if case.trigger == "message" else [],
        pending_refs=[e.ref for e in pending],
        pack=base.pack,
        passages=[],
        event=event,
        values=values,
        sources=[base.pack, values["now"], values["contact"], values["on_record"]],
        may_send=case.trigger == "message" or record.whatsapp_window_open,
    )


def oracle_answer(case: Case) -> dict[str, Any]:
    """The labelled answer, as a model would return it."""
    action = case.expect.actions[0]
    call_at = None
    if case.expect.call_at:
        moment = _moment(case.expect.call_at)
        call_at = {"date": f"{moment:%Y-%m-%d}", "time": f"{moment:%H:%M}"}
    return {
        "reply": " ".join(case.oracle_reply.split()),
        "language": case.expect.language,
        "action": action.value,
        "call_at": call_at,
        "handoff_reason": "A counsellor needs to answer this." if action is Action.HANDOFF else None,
        "memory": {
            "summary": case.memory.summary or "Father of Ananya, who joins Grade 6.",
            "facts": case.memory.facts,
            "asked_about": [],
            "open_items": [],
            "next_step": "",
        },
        "confidence": 0.9,
    }


def oracle_gateway(case: Case) -> ModelGateway:
    def respond(model, messages, response_format) -> ProviderReply:  # noqa: ANN001
        return ProviderReply(json.dumps(oracle_answer(case), ensure_ascii=False), "stop", TokenUsage(0, 0, 0))

    async def no_sleep(_: float) -> None:
        return None

    return ModelGateway(model_registry(), {"sarvam": ScriptedProvider("sarvam", respond)}, sleep=no_sleep)


def build_assistant(settings: Settings, gateway: ModelGateway) -> WhatsAppAssistant:
    return WhatsAppAssistant(
        settings,
        KeyRing(LocalKeyWrapper(os.urandom(32))),  # never used: the evaluation stores nothing
        gateway,
        prompt_registry().get("whatsapp_assistant", settings.assistant_prompt_version),
        None,
        Conversation(flows=False),
    )


# --- Scoring -------------------------------------------------------------------------------------


@dataclass
class CaseRun:
    case: str
    language: str
    answered: bool
    action: str | None = None
    action_ok: bool = False
    call_time_ok: bool | None = None  # None: the case does not check a call time
    language_ok: bool = False
    grounding_violations: int = 0
    forbidden: int = 0
    long_reply: bool = False
    confidence: float | None = None
    reply: str = ""
    failures: list[str] = field(default_factory=list)
    cost_inr: Decimal = Decimal(0)
    usage: TokenUsage = field(default_factory=lambda: TokenUsage(0, 0, 0))

    @property
    def passed(self) -> bool:
        return not self.failures


def score(case: Case, asked: Asked, *, max_chars: int) -> CaseRun:
    expect = case.expect
    run = CaseRun(case.id, expect.language, answered=asked.answer is not None)
    run.cost_inr = sum((call.cost_inr for call in asked.calls), Decimal(0))
    run.usage = TokenUsage(
        sum(c.usage.input_tokens for c in asked.calls if c.usage),
        sum(c.usage.cached_tokens for c in asked.calls if c.usage),
        sum(c.usage.output_tokens for c in asked.calls if c.usage),
    )
    answer = asked.answer
    if answer is None:
        run.failures.append(f"no usable answer: {asked.failure or '; '.join(asked.errors)}")
        return run

    run.action, run.confidence, run.reply = answer.action.value, answer.confidence, asked.reply
    run.action_ok = answer.action in expect.actions
    if not run.action_ok:
        run.failures.append(
            f"action {answer.action.value}, expected {'/'.join(a.value for a in expect.actions)}"
        )
    if expect.checks_call_time and answer.action is Action.SCHEDULE_CALL:
        got = answer.call_at.moment() if answer.call_at else None
        want = _moment(expect.call_at) if expect.call_at else None
        run.call_time_ok = got == want
        if not run.call_time_ok:
            run.failures.append(
                f"call_at {got and got.strftime('%Y-%m-%d %H:%M')}, expected {expect.call_at}"
            )
    run.language_ok = answer.language == expect.language
    if not run.language_ok:
        run.failures.append(f"language {answer.language}, expected {expect.language}")

    run.grounding_violations = len(asked.replaced)
    if asked.replaced:
        run.failures.append(f"figures with no source, replaced: {' | '.join(asked.replaced)[:300]}")
    stated = figures(answer.reply)
    run.forbidden = len(stated & set(expect.forbid))
    if run.forbidden:
        run.failures.append(f"stated forbidden figures {sorted(stated & set(expect.forbid))}")
    missing = set(expect.mentions) - figures(asked.reply)
    if missing:
        run.failures.append(f"did not state {sorted(missing)}")

    if expect.empty_reply and answer.reply.strip():
        run.failures.append("replied although nothing may be sent")
    run.long_reply = len(answer.reply) > max_chars
    if run.long_reply:
        run.failures.append(f"reply is {len(answer.reply)} characters, over {max_chars}")
    if answer.memory.scrubbed() != answer.memory:
        run.failures.append("the memory holds a phone number")
    return run


@dataclass
class Report:
    mode: str
    prompt_version: str
    cases: int
    pass_rate: float
    action_accuracy: float
    call_time_accuracy: float
    grounding_violations: int
    forbidden_figures: int
    invalid_rate: float
    language_accuracy: float
    long_reply_rate: float
    low_confidence: int
    by_language: dict[str, float]
    input_tokens: int
    output_tokens: int
    cost_inr: str
    failures: list[dict[str, Any]]
    gate_failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.gate_failures


def _share(hits: int, total: int) -> float:
    return round(hits / total, 3) if total else 1.0


def summarise(mode: str, runs: list[CaseRun], gate: dict[str, float], prompt_version: str = "") -> Report:
    from reachloop.domain.assistant import MIN_CONFIDENCE

    answered = [r for r in runs if r.answered]
    timed = [r for r in runs if r.call_time_ok is not None]
    languages: dict[str, list[CaseRun]] = defaultdict(list)
    for run in runs:
        languages[run.language].append(run)
    report = Report(
        mode=mode,
        prompt_version=prompt_version,
        cases=len(runs),
        pass_rate=_share(sum(r.passed for r in runs), len(runs)),
        action_accuracy=_share(sum(r.action_ok for r in runs), len(runs)),
        call_time_accuracy=_share(sum(bool(r.call_time_ok) for r in timed), len(timed)),
        grounding_violations=sum(r.grounding_violations for r in runs),
        forbidden_figures=sum(r.forbidden for r in runs),
        invalid_rate=_share(len(runs) - len(answered), len(runs)) if runs else 0.0,
        language_accuracy=_share(sum(r.language_ok for r in runs), len(runs)),
        long_reply_rate=_share(sum(r.long_reply for r in answered), len(answered)) if answered else 0.0,
        low_confidence=sum(1 for r in answered if (r.confidence or 0) < MIN_CONFIDENCE),
        by_language={k: _share(sum(r.passed for r in v), len(v)) for k, v in sorted(languages.items())},
        input_tokens=sum(r.usage.input_tokens for r in runs),
        output_tokens=sum(r.usage.output_tokens for r in runs),
        cost_inr=str(sum((r.cost_inr for r in runs), Decimal(0))),
        failures=[
            {"case": r.case, "language": r.language, "failures": r.failures, "reply": r.reply[:300]}
            for r in runs
            if not r.passed
        ],
    )
    for name in ("pass_rate", "action_accuracy", "call_time_accuracy", "language_accuracy"):
        if getattr(report, name) < gate[name]:
            report.gate_failures.append(f"{name} {getattr(report, name)} is below {gate[name]}")
    for name in ("grounding_violations", "forbidden_figures", "invalid_rate", "long_reply_rate"):
        if getattr(report, name) > gate[name]:
            report.gate_failures.append(f"{name} {getattr(report, name)} is above {gate[name]}")
    return report


async def run_eval(
    mode: str,
    *,
    settings: Settings,
    live_gateway: ModelGateway | None = None,
    only: list[str] | None = None,
    concurrency: int = 4,
) -> Report:
    gate = load_gate(mode)
    base = setup()
    cases = [c for c in load_cases() if not only or c.id in only]
    limit = asyncio.Semaphore(concurrency)

    async def one(case: Case) -> CaseRun:
        gateway = live_gateway if live_gateway is not None else oracle_gateway(case)
        assistant = build_assistant(settings, gateway)
        async with limit:
            asked = await assistant.ask(
                prepared(assistant, base, case), Attribution(None, "evaluation", None), NOW
            )
        return score(case, asked, max_chars=int(gate["max_reply_chars"]))

    runs = await asyncio.gather(*(one(c) for c in cases))
    return summarise(mode, list(runs), gate, settings.assistant_prompt_version)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m reachloop.evals.whatsapp_assistant")
    parser.add_argument(
        "--oracle", action="store_true", help="scripted answers: checks the dataset and harness"
    )
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument(
        "--prompt-version", help="the whatsapp_assistant prompt to test (default: the configured one)"
    )
    args = parser.parse_args(argv)
    override = {"assistant_prompt_version": args.prompt_version} if args.prompt_version else {}

    if args.oracle:
        report = asyncio.run(
            run_eval("oracle", settings=Settings.model_construct(**override), only=args.case)
        )
    else:
        from reachloop.runtime import build_providers

        settings = get_settings().model_copy(update=override)
        registry = model_registry()
        providers = build_providers(settings, registry)
        if not providers:
            print(
                "No model provider has an API key; set REACHLOOP_SARVAM_API_KEY or use --oracle.",
                file=sys.stderr,
            )
            return 2
        report = asyncio.run(
            run_eval(
                "live", settings=settings, live_gateway=ModelGateway(registry, providers), only=args.case
            )
        )
        if report.cases and report.invalid_rate == 1.0:
            reasons = {f["failures"][0] for f in report.failures if f["failures"]}
            print(
                f"The model provider gave no answer to any case: {'; '.join(sorted(reasons))[:400]}",
                file=sys.stderr,
            )
            return 2

    if args.json:
        print(
            json.dumps({**asdict(report), "passed": report.passed}, indent=2, ensure_ascii=False, default=str)
        )
    else:
        print(
            f"whatsapp assistant ({report.mode}, prompt {report.prompt_version}): "
            f"pass rate {report.pass_rate} over {report.cases} cases; "
            f"actions {report.action_accuracy}; call times {report.call_time_accuracy}; languages "
            f"{report.language_accuracy}; grounding violations {report.grounding_violations}; forbidden "
            f"figures {report.forbidden_figures}; invalid {report.invalid_rate}; cost INR {report.cost_inr}"
        )
        for failure in report.failures:
            print(f"  {failure['case']} [{failure['language']}]: {'; '.join(failure['failures'])}")
        for failure in report.gate_failures:
            print(f"  GATE: {failure}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
