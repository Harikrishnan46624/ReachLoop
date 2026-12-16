"""The tools of ReachLoop's agent app on Sarvam Voice Agents.

This module runs on Sarvam, not in ReachLoop: add each tool class below to the Sarvam app (and
none other), so the app's model can call them. It imports nothing from reachloop, only the Sarvam
SDK (sarvam-conv-ai-sdk), httpx and pydantic.

A tool does nothing itself. It sends the call to ReachLoop's agent API,

    POST {reachloop_api_url}/v1/agent/attempts/{reachloop_attempt_id}/tools/{name}

with the attempt's token from the agent variables the dialler set on the call. The API validates
the arguments, runs the tool and records it, so the rules (which slots may be booked, when a
callback is allowed, an opt-out on every channel) live in one place. The model gets the API's
answer, or the reason the call was refused, as JSON.

A request is sent again only when the connection was refused, so it certainly did not reach the
API: booking a visit twice must never happen. Any other failure tells the model to say a
counsellor will follow up.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, ClassVar

import httpx
from pydantic import Field
from sarvam_conv_ai_sdk import SarvamTool, SarvamToolContext, SarvamToolLanguageName, SarvamToolOutput

# Agent variables the dialler sets on every call (reachloop.channels.sarvam_voice).
API_URL = "reachloop_api_url"
ATTEMPT_ID = "reachloop_attempt_id"
TOKEN = "reachloop_token"

TOOL_TIMEOUT_SECONDS = 3.0
NO_ANSWER = {"ok": False, "error": "The system did not answer. Say a counsellor will follow up on this."}

# ReachLoop's language codes, as switch_language returns them, in Sarvam's names.
LANGUAGES: dict[str, SarvamToolLanguageName] = {
    "en-IN": SarvamToolLanguageName.ENGLISH,
    "hi-IN": SarvamToolLanguageName.HINDI,
    "ml-IN": SarvamToolLanguageName.MALAYALAM,
    "ta-IN": SarvamToolLanguageName.TAMIL,
    "te-IN": SarvamToolLanguageName.TELUGU,
    "kn-IN": SarvamToolLanguageName.KANNADA,
    "mr-IN": SarvamToolLanguageName.MARATHI,
    "bn-IN": SarvamToolLanguageName.BENGALI,
    "gu-IN": SarvamToolLanguageName.GUJARATI,
    "pa-IN": SarvamToolLanguageName.PUNJABI,
    "od-IN": SarvamToolLanguageName.ODIA,
}


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(TOOL_TIMEOUT_SECONDS, connect=2.0))


# Replaced in tests with a client on a mock transport.
http_client: Callable[[], httpx.AsyncClient] = _client


async def call_reachloop(context: SarvamToolContext, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Send one tool call to the agent API. Returns its answer: {"ok", "result", "error"}."""
    try:
        base = str(context.get_agent_variable(API_URL)).rstrip("/")
        attempt = str(context.get_agent_variable(ATTEMPT_ID))
        token = str(context.get_agent_variable(TOKEN))
    except ValueError:
        return NO_ANSWER  # the call was not placed by the ReachLoop dialler
    url = f"{base}/v1/agent/attempts/{attempt}/tools/{name}"
    headers = {"authorization": f"Bearer {token}"}
    async with http_client() as client:
        for _ in range(2):
            try:
                response = await client.post(url, json={"arguments": arguments}, headers=headers)
            except httpx.ConnectError:  # refused before sending: safe to send again
                continue
            except httpx.HTTPError:  # it may have run: never sent twice
                return NO_ANSWER
            if response.status_code != 200:
                return NO_ANSWER
            try:
                answer = response.json()
            except ValueError:
                return NO_ANSWER
            return answer if isinstance(answer, dict) and "ok" in answer else NO_ANSWER
    return NO_ANSWER


def for_model(answer: dict[str, Any]) -> str:
    """What the model reads: the result, or why the call was refused."""
    if answer.get("ok"):
        return json.dumps(answer.get("result") or {}, ensure_ascii=False)
    return json.dumps({"error": answer.get("error") or "The tool call failed."}, ensure_ascii=False)


class _ReachLoopTool(SarvamTool):
    tool_name: ClassVar[str]

    def arguments(self) -> dict[str, Any]:
        return self.model_dump(exclude={"pre_run_message"})

    async def run(self, context: SarvamToolContext) -> SarvamToolOutput:
        answer = await call_reachloop(context, self.tool_name, self.arguments())
        return SarvamToolOutput(message_to_llm=for_model(answer), context=context)


class LookupKnowledge(_ReachLoopTool):
    """Search the institution's documents for a question the knowledge pack does not answer.
    Write the query in English. Returns up to three passages."""

    tool_name: ClassVar[str] = "lookup_knowledge"
    query: str = Field(description="The question, in English")


class ListVisitSlots(_ReachLoopTool):
    """List up to three open campus visit slots between two dates."""

    tool_name: ClassVar[str] = "list_visit_slots"
    from_date: str = Field(description="First day to search, YYYY-MM-DD")
    to_date: str = Field(description="Last day to search, YYYY-MM-DD, at most 14 days after from_date")


class BookVisit(_ReachLoopTool):
    """Book a campus visit slot returned by list_visit_slots, for a number of visitors."""

    tool_name: ClassVar[str] = "book_visit"
    slot_id: str = Field(description="A slot_id from the last list_visit_slots")
    visitors: int = Field(description="How many people will come")


class ScheduleCallback(_ReachLoopTool):
    """Arrange a call back at the date and time the person names."""

    tool_name: ClassVar[str] = "schedule_callback"
    date: str = Field(description="Day of the callback, YYYY-MM-DD")
    time: str = Field(description="Time of the callback, HH:MM, India time")


class SwitchLanguage(_ReachLoopTool):
    """Continue the call in another language the person prefers."""

    tool_name: ClassVar[str] = "switch_language"
    language: str = Field(description="BCP-47 code of the language to continue in, such as hi-IN")

    async def run(self, context: SarvamToolContext) -> SarvamToolOutput:
        answer = await call_reachloop(context, self.tool_name, self.arguments())
        if answer.get("ok"):
            language = LANGUAGES.get(str((answer.get("result") or {}).get("language", "")))
            try:
                if language is None:
                    raise ValueError("unknown language")
                context.change_language(language)
            except ValueError:
                answer = {"ok": False, "error": "This call cannot switch to that language."}
        return SarvamToolOutput(message_to_llm=for_model(answer), context=context)


class MarkDoNotCall(_ReachLoopTool):
    """Stop all calls and messages to this person, at once."""

    tool_name: ClassVar[str] = "mark_do_not_call"
    reason: str = Field(description="One of: asked_not_to_call, wrong_number, abusive, other")


class EndCall(_ReachLoopTool):
    """Hang up after saying goodbye."""

    tool_name: ClassVar[str] = "end_call"
    reason: str = Field(
        description=(
            "One of: completed, not_interested, wrong_number, minor_answered, callback_scheduled, "
            "do_not_call, off_topic, abusive, person_unavailable, voicemail (a recorded greeting, "
            "voicemail or network message answered, not a person)"
        )
    )

    async def run(self, context: SarvamToolContext) -> SarvamToolOutput:
        # Recorded for the transcript; the call ends whether or not the API answered.
        await call_reachloop(context, self.tool_name, self.arguments())
        context.set_end_conversation()
        return SarvamToolOutput(message_to_llm=json.dumps({"ending": True}), context=context)


class RecordWhatsAppOptIn(_ReachLoopTool):
    """Record that the person agreed to receive WhatsApp messages."""

    tool_name: ClassVar[str] = "record_whatsapp_opt_in"


TOOLS: tuple[type[_ReachLoopTool], ...] = (
    LookupKnowledge,
    ListVisitSlots,
    BookVisit,
    ScheduleCallback,
    SwitchLanguage,
    MarkDoNotCall,
    EndCall,
    RecordWhatsAppOptIn,
)
