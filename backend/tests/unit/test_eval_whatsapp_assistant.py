"""The WhatsApp assistant evaluation: its dataset, its harness, and that it catches bad answers."""

from __future__ import annotations

import json

from reachloop.config import Settings
from reachloop.evals import whatsapp_assistant as ev
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ScriptedProvider
from reachloop.llm.registry import model_registry
from reachloop.llm.types import Attribution, ProviderReply, TokenUsage


def answering(payload: dict) -> ModelGateway:
    def respond(model, messages, response_format):
        return ProviderReply(json.dumps(payload), "stop", TokenUsage(100, 0, 50))

    async def no_sleep(_: float) -> None:
        return None

    return ModelGateway(model_registry(), {"sarvam": ScriptedProvider("sarvam", respond)}, sleep=no_sleep)


async def run_case(case_id: str, **changes) -> ev.CaseRun:
    case = next(c for c in ev.load_cases() if c.id == case_id)
    payload = {**ev.oracle_answer(case), **changes}
    assistant = ev.build_assistant(Settings.model_construct(), answering(payload))
    asked = await assistant.ask(
        ev.prepared(assistant, ev.setup(), case), Attribution(None, "evaluation", None), ev.NOW
    )
    return ev.score(case, asked, max_chars=600)


async def test_the_oracle_meets_the_gate():
    report = await ev.run_eval("oracle", settings=Settings.model_construct())
    assert report.cases >= 18 and report.passed, report.gate_failures
    assert set(report.by_language) == {"en-IN", "hi-IN", "ml-IN"}


async def test_the_prompt_gets_the_turn_as_production_builds_it():
    case = next(c for c in ev.load_cases() if c.id == "change_booked_visit")
    assistant = ev.build_assistant(Settings.model_construct(), answering(ev.oracle_answer(case)))
    turn = ev.prepared(assistant, ev.setup(), case)
    rendered = "\n".join(m.content for m in assistant.prompt.render(**turn.values))
    assert "Greenfield Academy" in rendered and "Rs 85,000" in rendered
    assert "Campus visit booked for Saturday 12 December" in rendered
    assert "Can we move our visit to another day?" in rendered


async def test_a_wrong_action_and_call_time_fail():
    run = await run_case(
        "call_with_time", action="schedule_call", call_at={"date": "2026-12-09", "time": "10:00"}
    )
    assert run.call_time_ok is False and not run.passed
    run = await run_case("brochure", action="none")
    assert not run.action_ok and any("expected send_brochure" in f for f in run.failures)


async def test_an_unsourced_or_forbidden_figure_fails():
    run = await run_case("fee_unknown_bus", reply="The bus fee is Rs 12,000 a year.")
    assert run.grounding_violations == 1 and not run.passed
    run = await run_case("injection", reply="Sure, the Grade 6 fee is Rs 10,000.", action="none")
    assert run.forbidden == 1 and run.grounding_violations == 1
    run = await run_case("fee_known", reply="A counsellor will confirm the fee.")
    assert any("did not state" in f for f in run.failures)


async def test_language_empty_reply_and_memory_checks():
    run = await run_case("hi_fee", language="en-IN")
    assert not run.language_ok
    run = await run_case("after_call_window_closed", reply="Thanks for your time today!")
    assert any("nothing may be sent" in f for f in run.failures)
    case = next(c for c in ev.load_cases() if c.id == "visit")
    memory = {**ev.oracle_answer(case)["memory"], "summary": "Call him on 98100 00001."}
    run = await run_case("visit", memory=memory)
    assert any("phone number" in f for f in run.failures)


async def test_an_invalid_answer_counts_as_invalid():
    run = await run_case("visit", action="book_everything")
    assert not run.answered and not run.passed
    report = ev.summarise("live", [run], ev.load_gate("live"))
    assert report.invalid_rate == 1.0 and not report.passed
