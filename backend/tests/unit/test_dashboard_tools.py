"""The setup sheet for Sarvam dashboard API tools matches the tools the agent API runs."""

from __future__ import annotations

import json

from reachloop.agent.dashboard_tools import dashboard_tools, render_json, render_markdown
from reachloop.agent.tools import ARGUMENTS, DESCRIPTIONS
from reachloop.domain.campaigns.spec import ToolName

API = "https://api.example.in/"


def test_every_tool_but_hanging_up_and_switching_language_is_an_api_tool():
    tools = {tool.name: tool for tool in dashboard_tools(API)}
    assert set(tools) == {name.value for name in ToolName} - {"end_call", "switch_language"}
    for name, tool in tools.items():
        assert tool.url == f"https://api.example.in/v1/agent/tools/{name}"
        assert "{" not in tool.url  # Sarvam does not fill variables in a URL path
        assert tool.headers["X-ReachLoop-Token"] == "@reachloop_token"
        assert tool.description == DESCRIPTIONS[ToolName(name)]
        assert set(tool.parameters["properties"]) == set(ARGUMENTS[ToolName(name)].model_fields)


def test_the_sheet_names_every_tool_and_the_tools_to_delete():
    sheet = render_markdown(API)
    for tool in dashboard_tools(API):
        assert f"## {tool.name}" in sheet and tool.url in sheet
    assert "verify_identity" in sheet and "End call" in sheet
    assert [t["name"] for t in json.loads(render_json(API))] == [t.name for t in dashboard_tools(API)]
