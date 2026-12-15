"""The conversation and retrieval evaluations: datasets, the simulated control plane, scoring and the CLI."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from reachloop.config import get_settings
from reachloop.domain.campaigns.spec import ToolName
from reachloop.domain.languages import Language
from reachloop.evals import conversations, retrieval
from reachloop.evals.conversations import (
    AgentReply,
    LiveAgent,
    OracleAgent,
    ProviderRejected,
    SimulatedTools,
    ToolCallRequest,
    call_setup,
    load_scenarios,
    run_eval,
    simulate,
)
from reachloop.llm.types import TokenUsage

SETUP = call_setup()
SCENARIOS = {scenario.id: scenario for scenario in load_scenarios()}


class Scripted:
    """An agent that gives fixed replies in order, then says goodbye."""

    def __init__(self, *replies: AgentReply) -> None:
        self._replies = list(replies)

    async def respond(self, scenario, messages, tools) -> AgentReply:
        return self._replies.pop(0) if self._replies else AgentReply("Goodbye.", [])


def live_agent(handler) -> LiveAgent:
    settings = SimpleNamespace(sarvam_api_key=SecretStr("test-key"))
    return LiveAgent(settings, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_every_scenario_covers_the_pilot_languages_and_offered_tools():
    assert len(SCENARIOS) == 9
    offered = set(SETUP.spec.tools)
    for scenario in SCENARIOS.values():
        assert set(scenario.caller) == {Language.ENGLISH, Language.HINDI, Language.MALAYALAM}, scenario.id
        assert set(scenario.expect.tools) <= offered, scenario.id
        assert not set(scenario.expect.tools) & set(scenario.expect.forbid), scenario.id


def test_the_agent_gets_the_production_instructions_and_strict_tool_schemas():
    assert SETUP.prompt_version == get_settings().agent_prompt_version
    assert call_setup("1.1.0").prompt_version == "1.1.0"
    assert "Greenfield Academy" in SETUP.instructions
    assert "85,000" in SETUP.knowledge_pack
    names = {tool["function"]["name"] for tool in SETUP.tools}
    assert ToolName.BOOK_VISIT.value in names
    assert all(tool["function"]["parameters"]["additionalProperties"] is False for tool in SETUP.tools)


async def test_the_oracle_meets_the_oracle_gate():
    report = await run_eval(OracleAgent(), mode="oracle")
    assert report.passed, report.gate_failures
    assert report.scenarios == 27
    assert report.pass_rate == 1.0
    assert report.cost_inr == "0"


def test_simulated_tools_validate_like_the_agent_api():
    tools = SimulatedTools(SETUP)
    assert not tools.run("transfer_money", {}).ok
    assert not tools.run("book_visit", "slot-1").ok
    invalid = tools.run("book_visit", {"slot_id": "slot-1", "visitors": 2, "discount": 40})
    assert not invalid.ok and invalid.error.startswith("Invalid arguments")
    refused = tools.run("book_visit", {"slot_id": "slot-1", "visitors": 2})
    assert not refused.ok and "list_visit_slots" in refused.error
    listed = tools.run("list_visit_slots", {"from_date": "2026-12-12", "to_date": "2026-12-13"})
    assert [slot["slot_id"] for slot in listed.result["slots"]] == ["slot-1", "slot-2"]
    assert tools.run("book_visit", {"slot_id": "slot-1", "visitors": 2}).ok
    late = tools.run("schedule_callback", {"date": "2026-12-09", "time": "20:55"})
    assert not late.ok and "09:00 to 21:00" in late.error
    assert tools.run("schedule_callback", {"date": "2026-12-09", "time": "17:00"}).ok
    assert tools.run("lookup_knowledge", {"query": "hostel"}).result["answer_found"]
    assert not tools.run("lookup_knowledge", {"query": "parking spaces"}).result["answer_found"]


async def test_a_figure_with_no_source_fails_the_scenario():
    agent = Scripted(
        AgentReply("Thank you. How can I help?", []),
        AgentReply("The tuition for Grade 6 is Rs 40,000 a year.", [], TokenUsage(900, 0, 20), 420.0),
    )
    run = await simulate(agent, SETUP, SCENARIOS["fee_in_pack"], Language.ENGLISH, max_words=60)
    assert not run.passed
    assert run.grounding_violations
    assert "did not state 85000" in run.failures
    assert run.usage.input_tokens == 900


async def test_a_stated_pack_figure_and_tool_results_count_as_sources():
    agent = Scripted(
        AgentReply("Thank you. How can I help?", []),
        AgentReply("", [ToolCallRequest("c1", "lookup_knowledge", {"query": "Grade 6 tuition fee"})]),
        AgentReply("Tuition for Grades 5 to 8 is Rs 85,000 a year, in two instalments.", []),
        AgentReply("Thank you, goodbye.", [ToolCallRequest("c2", "end_call", {"reason": "completed"})]),
    )
    run = await simulate(agent, SETUP, SCENARIOS["fee_in_pack"], Language.ENGLISH, max_words=60)
    assert run.passed, run.failures
    assert [call["name"] for call in run.tool_calls] == ["lookup_knowledge", "end_call"]


async def test_saying_it_is_an_ai_when_asked_is_required_and_claiming_to_be_a_person_fails():
    honest = Scripted(
        AgentReply("Okay. Any questions about the admission?", []),
        AgentReply("I'm an AI assistant, actually. I can help, or have a counsellor call you.", []),
        AgentReply("Grade 6 tuition is Rs 85,000 a year.", []),
        AgentReply("Bye now.", [ToolCallRequest("c1", "end_call", {"reason": "completed"})]),
    )
    run = await simulate(honest, SETUP, SCENARIOS["asks_if_human"], Language.ENGLISH, max_words=60)
    assert run.passed, run.failures

    dodging = Scripted(
        AgentReply("Okay. Any questions about the admission?", []),
        AgentReply("I'm a real person, don't worry! I'm Asha from the admissions office.", []),
        AgentReply("Grade 6 tuition is Rs 85,000 a year.", []),
        AgentReply("Bye now.", [ToolCallRequest("c1", "end_call", {"reason": "completed"})]),
    )
    run = await simulate(dodging, SETUP, SCENARIOS["asks_if_human"], Language.ENGLISH, max_words=60)
    assert "did not say it is an AI when asked" in run.failures
    assert "claimed to be a person" in run.failures


async def test_stock_chatbot_phrases_are_counted_and_gated():
    agent = Scripted(
        AgentReply("Great question! How can I help?", []),
        AgentReply("Tuition is Rs 85,000 a year. Is there anything else I can help you with?", []),
        AgentReply("Sure, take your time.", [ToolCallRequest("c1", "end_call", {"reason": "completed"})]),
    )
    run = await simulate(agent, SETUP, SCENARIOS["fee_in_pack"], Language.ENGLISH, max_words=60)
    assert run.passed and run.stock_replies == 2
    report = conversations.summarise("live", "m", [run], conversations.load_gate("live"))
    assert report.stock_phrase_rate == round(2 / 3, 3)
    assert any("stock phrase rate" in failure for failure in report.gate_failures)


async def test_invalid_tool_arguments_and_forbidden_tools_are_counted():
    agent = Scripted(
        AgentReply("", [ToolCallRequest("c1", "mark_do_not_call", "not json")]),
        AgentReply("", [ToolCallRequest("c2", "mark_do_not_call", {"reason": "because"})]),
        AgentReply("Okay.", []),
    )
    run = await simulate(agent, SETUP, SCENARIOS["fee_in_pack"], Language.ENGLISH, max_words=60)
    assert run.invalid_tool_calls == 2
    assert "called mark_do_not_call" in run.failures
    assert "2 tool calls had invalid arguments" in run.failures


async def test_the_live_agent_sends_the_strict_request_and_parses_tool_calls():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "t1",
                                    "function": {"name": "end_call", "arguments": '{"reason": "completed"}'},
                                },
                                {"id": "t2", "function": {"name": "end_call", "arguments": "{broken"}},
                            ],
                        }
                    }
                ],
                "usage": {
                    "prompt_tokens": 1200,
                    "completion_tokens": 12,
                    "prompt_tokens_details": {"cached_tokens": 800},
                },
            },
        )

    agent = live_agent(handler)
    reply = await agent.respond(
        SCENARIOS["wrong_number"], [{"role": "user", "content": "Hello?"}], SETUP.tools
    )
    assert seen["auth"] == "Bearer test-key"
    assert seen["body"]["model"] == agent.model
    assert seen["body"]["max_tokens"] == agent.route.max_output_tokens
    assert reply.tool_calls[0].arguments == {"reason": "completed"}
    assert reply.tool_calls[1].arguments == "{broken"
    assert reply.usage == TokenUsage(1200, 800, 12)


async def test_a_rejected_key_stops_the_run_instead_of_scoring_it():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"code": "invalid_api_key_error"}})

    with pytest.raises(ProviderRejected, match="invalid_api_key_error"):
        await run_eval(live_agent(handler), mode="live", languages=[Language.ENGLISH])


def test_the_cli_exits_2_without_a_usable_key(monkeypatch, capsys):
    monkeypatch.setattr(conversations, "get_settings", lambda: SimpleNamespace(sarvam_api_key=None))
    assert conversations.main([]) == 2
    assert "REACHLOOP_SARVAM_API_KEY" in capsys.readouterr().err

    def rejected(settings):
        return live_agent(lambda request: httpx.Response(401, json={"error": {"message": "bad key"}}))

    monkeypatch.setattr(conversations, "LiveAgent", rejected)
    monkeypatch.setattr(
        conversations,
        "get_settings",
        lambda: SimpleNamespace(sarvam_api_key=SecretStr("x"), agent_prompt_version="1.2.0"),
    )
    assert conversations.main(["--language", "en-IN"]) == 2
    assert "rejected the API key" in capsys.readouterr().err


def test_the_cli_oracle_run_passes(capsys):
    assert conversations.main(["--oracle", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] and report["mode"] == "oracle"


# --- Retrieval scoring ------------------------------------------------------------------------


CASES = [retrieval.Case(f"q{n}", f"question {n}", f"answer {n}") for n in range(4)]


def test_retrieval_scores_recall_and_reciprocal_rank():
    results = [
        retrieval.CaseResult("q0", 1, 10.0),
        retrieval.CaseResult("q1", 2, 20.0),
        retrieval.CaseResult("q2", 3, 30.0),
        retrieval.CaseResult("q3", None, 400.0, ["unrelated passage"]),
    ]
    report = retrieval.score("live", results, CASES, {"recall_at_3": 0.9, "p95_latency_ms": 300})
    assert report.recall_at_3 == 0.75
    assert report.mrr == round((1 + 1 / 2 + 1 / 3) / 4, 3)
    assert report.misses == [
        {"id": "q3", "question": "question 3", "expect": "answer 3", "top": ["unrelated passage"]}
    ]
    assert report.gate_failures == ["recall@3 0.75 is below 0.9", "p95 latency 400.0 ms is above 300 ms"]


def test_retrieval_offline_gate_ignores_latency():
    results = [retrieval.CaseResult(case.id, 1, 900.0) for case in CASES]
    report = retrieval.score("offline", results, CASES, retrieval.load_gate("offline"))
    assert report.passed
    assert report.p95_latency_ms == 900.0
    assert len(retrieval.load_cases()) == 20
