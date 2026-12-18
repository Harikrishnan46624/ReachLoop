"""The agent's tools as Sarvam dashboard API tools: what to type into the Sarvam app's tool editor.

Sarvam offers two ways to give an app tools. Code tools (reachloop.agent.sarvam_tools) are
uploaded as a Python file, but Sarvam enables them only on request. API tools are set up in the
dashboard by hand, and they can put an agent variable in a header, the query or the body, but not
in the URL path (Sarvam's docs, "API tool"; seen live in December 2026, when every tool call
arrived with {{reachloop_attempt_id}} still in its path). So each API tool calls

    POST {public_api_url}/v1/agent/tools/{name}

with the call's token in the X-ReachLoop-Token header, and the token alone names the attempt.

End call and language switching are not API tools here: an HTTP request cannot hang up or
change the spoken language. Sarvam's built-in End call tool (always on) and its "Switch language
during call" setting do those, so those two tools are left out of the sheet.

`python -m reachloop.cli sarvam-tools` prints this sheet from the same schemas the API checks
arguments against, so the dashboard and the code cannot drift apart unnoticed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from reachloop.agent.tools import LOCAL_TOOLS, tool_specs
from reachloop.domain.campaigns.spec import ToolName
from reachloop.domain.languages import Language

TOKEN_HEADER = "X-ReachLoop-Token"
TOKEN_VARIABLE = "reachloop_token"
# The agent API answers within its own budgets (knowledge search: 1 second); a little more covers
# the tunnel or network in between. Sarvam allows up to 30 seconds.
MAX_WAIT_SECONDS = 3
IF_IT_FAILS = "Sorry, I couldn't do that just now. A counsellor will follow up with you on this."


@dataclass(frozen=True)
class DashboardTool:
    name: str
    description: str
    method: str
    url: str
    headers: dict[str, str]
    parameters: dict[str, Any]  # JSON Schema of the body the model fills in
    max_wait_seconds: int
    if_it_fails: str
    response_template: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "when": "During conversation",
            "method": self.method,
            "url": self.url,
            "headers": self.headers,
            "body_parameters": self.parameters,
            "max_wait_seconds": self.max_wait_seconds,
            "if_it_fails": self.if_it_fails,
            "response_template": self.response_template,
        }


def dashboard_tools(api_url: str) -> list[DashboardTool]:
    """The API tools to set up in the Sarvam app, every ReachLoop tool but end_call and
    switch_language. A campaign that leaves a tool out refuses it on its calls."""
    base = api_url.rstrip("/")
    names = [name for name in ToolName if name not in LOCAL_TOOLS]
    return [
        DashboardTool(
            name=spec.name,
            description=spec.description,
            method="POST",
            url=f"{base}/v1/agent/tools/{spec.name}",
            headers={TOKEN_HEADER: f"@{TOKEN_VARIABLE}", "Content-Type": "application/json"},
            parameters=spec.parameters,
            max_wait_seconds=MAX_WAIT_SECONDS,
            if_it_fails=IF_IT_FAILS,
            response_template="@message",
        )
        for spec in tool_specs(names, [language.value for language in Language])
    ]


def render_markdown(api_url: str) -> str:
    tools = dashboard_tools(api_url)
    lines = [
        "# Sarvam app: tool setup",
        "",
        f"API: {api_url.rstrip('/')}",
        "",
        "In the Sarvam app, delete every API tool that is not listed here (for example",
        "verify_identity, book_counselling_appointment, log_call_outcome, send_whatsapp_link).",
        "Then add each tool below as an API tool that runs during the conversation.",
        "",
        f"- In the {TOKEN_HEADER} header, type @ and pick the agent variable {TOKEN_VARIABLE}.",
        "  The value must be the variable alone, with no other text.",
        "- Never put a variable in the URL: Sarvam does not fill variables in a URL path.",
        "- Body parameters: let the model fill each one, with the type and description given.",
        '  ReachLoop accepts them at the top level of the JSON body or under "arguments".',
        "- Use the Test button with a real token from a test call: a 401 means the header is wrong,",
        "  and an answer with ok false and an error means the tool reached ReachLoop.",
        "",
        "Built-in tools, not API tools:",
        "- End call: always on. Hangs up when the agent says goodbye.",
        "- Switch language during call: turn it on in the conversation settings, for the",
        "  campaign's languages.",
        "",
    ]
    for tool in tools:
        properties = tool.parameters.get("properties", {})
        lines += [
            f"## {tool.name}",
            "",
            f"- Name: `{tool.name}`",
            f"- Description: {tool.description}",
            "- When should this tool run: During conversation",
            f"- Method and URL: `{tool.method} {tool.url}`",
            *(f"- Header: `{name}: {value}`" for name, value in tool.headers.items()),
            f"- Max wait: {tool.max_wait_seconds} seconds",
            f"- If it fails: {tool.if_it_fails}",
            f"- Response template: `{tool.response_template}` (the answer's message field)",
        ]
        if properties:
            lines.append("- Body parameters, all required:")
            for name, schema in properties.items():
                kind = schema.get("type", "string")
                detail = schema.get("description", "")
                choices = schema.get("enum")
                extra = f" One of: {', '.join(map(str, choices))}." if choices else ""
                fmt = f" Format: {schema['format']}." if "format" in schema else ""
                lines.append(f"  - `{name}` ({kind}): {detail}.{fmt}{extra}".replace("..", "."))
        else:
            lines.append("- Body parameters: none")
        lines.append("")
    return "\n".join(lines)


def render_json(api_url: str) -> str:
    return (
        json.dumps([tool.as_dict() for tool in dashboard_tools(api_url)], indent=2, ensure_ascii=False) + "\n"
    )
