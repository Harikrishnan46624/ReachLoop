"""The tools ReachLoop's agent app runs on Sarvam: each one forwards its call to the agent API."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

pytest.importorskip("sarvam_conv_ai_sdk", reason="the agent extra (sarvam-conv-ai-sdk) is not installed")

from sarvam_conv_ai_sdk import (  # noqa: E402
    EngagementMetadata,
    SarvamToolContext,
    SarvamToolLanguageName,
)

from reachloop.agent import sarvam_tools  # noqa: E402  needs the SDK
from reachloop.agent.tools import ARGUMENTS, DESCRIPTIONS  # noqa: E402

ATTEMPT = uuid.uuid4()
TOKEN = "agt.body.signature"


def tool_context(**variables):
    return SarvamToolContext(
        agent_variables={
            "reachloop_api_url": "https://api.test/",
            "reachloop_attempt_id": str(ATTEMPT),
            "reachloop_token": TOKEN,
            **variables,
        },
        engagement_metadata=EngagementMetadata(interaction_id="i1", app_id="app", app_version=3),
        language=SarvamToolLanguageName.HINDI,
        allowed_languages=[SarvamToolLanguageName.HINDI, SarvamToolLanguageName.ENGLISH],
        state="main",
        next_valid_states=[],
    )


@pytest.fixture
def api(monkeypatch):
    """The agent API, answered by a handler each test sets."""
    state: dict = {"handler": None, "requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        return state["handler"](request)

    monkeypatch.setattr(
        sarvam_tools, "http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return state


def test_every_reachloop_tool_has_a_sarvam_tool_with_the_same_arguments():
    tools = {tool.tool_name: tool for tool in sarvam_tools.TOOLS}
    assert set(tools) == {name.value for name in ARGUMENTS}
    for name, args in ARGUMENTS.items():
        tool = tools[name.value]
        assert set(tool.model_fields) - {"pre_run_message"} == set(args.model_fields), name
        assert " ".join((tool.__doc__ or "").split()) == DESCRIPTIONS[name], name


async def test_a_tool_sends_its_call_to_the_agent_api_with_the_attempts_token(api):
    api["handler"] = lambda _: httpx.Response(200, json={"ok": True, "result": {"spoken": "Saturday 10:30"}})
    output = await sarvam_tools.BookVisit(slot_id="s-1", visitors=2).run(tool_context())
    [request] = api["requests"]
    assert str(request.url) == f"https://api.test/v1/agent/attempts/{ATTEMPT}/tools/book_visit"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert json.loads(request.content) == {"arguments": {"slot_id": "s-1", "visitors": 2}}
    assert json.loads(output.message_to_llm) == {"spoken": "Saturday 10:30"}

    api["handler"] = lambda _: httpx.Response(200, json={"ok": False, "error": "That slot is full."})
    refused = await sarvam_tools.BookVisit(slot_id="s-1", visitors=2).run(tool_context())
    assert json.loads(refused.message_to_llm) == {"error": "That slot is full."}


async def test_a_tool_is_not_sent_twice_after_a_timeout(api):
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    api["handler"] = slow
    output = await sarvam_tools.BookVisit(slot_id="s-1", visitors=2).run(tool_context())
    assert len(api["requests"]) == 1
    assert json.loads(output.message_to_llm) == {"error": sarvam_tools.NO_ANSWER["error"]}


async def test_switching_language_and_ending_the_call_change_the_sarvam_call(api):
    api["handler"] = lambda _: httpx.Response(200, json={"ok": True, "result": {"language": "en-IN"}})
    ctx = tool_context()
    await sarvam_tools.SwitchLanguage(language="en-IN").run(ctx)
    assert ctx.get_current_language() == "English"

    api["handler"] = lambda _: httpx.Response(503)
    ctx = tool_context()
    await sarvam_tools.EndCall(reason="completed").run(ctx)
    assert ctx.end_conversation  # the call ends even when the API did not answer


async def test_a_call_the_dialler_did_not_place_reaches_no_api(api):
    bare = SarvamToolContext(
        engagement_metadata=EngagementMetadata(interaction_id="i1", app_id="app", app_version=3),
        language=SarvamToolLanguageName.ENGLISH,
        allowed_languages=[SarvamToolLanguageName.ENGLISH],
        state="main",
        next_valid_states=[],
    )
    assert await sarvam_tools.call_reachloop(bare, "book_visit", {}) == sarvam_tools.NO_ANSWER
    assert api["requests"] == []
