"""The agent's tools: argument schemas, descriptions and validation.

Every tool call is parsed against its schema before it runs. An invalid call returns an error
message to the model and changes nothing (technical design, "Tools").
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from reachloop.agent.contract import ToolSpec
from reachloop.domain.campaigns.spec import ToolName

MAX_SLOT_RANGE = timedelta(days=14)

DoNotCallReason = Literal["asked_not_to_call", "wrong_number", "abusive", "other"]
EndReason = Literal[
    "completed",
    "not_interested",
    "wrong_number",
    "minor_answered",
    "callback_scheduled",
    "do_not_call",
    "off_topic",
    "abusive",
    "person_unavailable",
    "voicemail",
]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LookupKnowledgeArgs(_Args):
    query: str = Field(min_length=2, max_length=200, description="The question, in English")


class ListVisitSlotsArgs(_Args):
    from_date: dt.date = Field(description="First day to search, YYYY-MM-DD")
    to_date: dt.date = Field(description="Last day to search, YYYY-MM-DD, at most 14 days after from_date")

    @model_validator(mode="after")
    def _check(self) -> ListVisitSlotsArgs:
        if self.to_date < self.from_date:
            raise ValueError("to_date is before from_date")
        if self.to_date - self.from_date > MAX_SLOT_RANGE:
            raise ValueError("search at most 14 days at a time")
        return self


class BookVisitArgs(_Args):
    slot_id: str = Field(min_length=1, max_length=64, description="A slot_id from the last list_visit_slots")
    visitors: int = Field(ge=1, le=10, description="How many people will come")


class ScheduleCallbackArgs(_Args):
    date: dt.date = Field(description="Day of the callback, YYYY-MM-DD")
    time: str = Field(
        pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="Time of the callback, HH:MM, India time"
    )


class SwitchLanguageArgs(_Args):
    language: str = Field(description="BCP-47 code of the language to continue in")


class MarkDoNotCallArgs(_Args):
    reason: DoNotCallReason


class EndCallArgs(_Args):
    reason: EndReason


class RecordWhatsAppOptInArgs(_Args):
    pass


ARGUMENTS: dict[ToolName, type[_Args]] = {
    ToolName.LOOKUP_KNOWLEDGE: LookupKnowledgeArgs,
    ToolName.LIST_VISIT_SLOTS: ListVisitSlotsArgs,
    ToolName.BOOK_VISIT: BookVisitArgs,
    ToolName.SCHEDULE_CALLBACK: ScheduleCallbackArgs,
    ToolName.SWITCH_LANGUAGE: SwitchLanguageArgs,
    ToolName.MARK_DO_NOT_CALL: MarkDoNotCallArgs,
    ToolName.END_CALL: EndCallArgs,
    ToolName.RECORD_WHATSAPP_OPT_IN: RecordWhatsAppOptInArgs,
}

DESCRIPTIONS: dict[ToolName, str] = {
    ToolName.LOOKUP_KNOWLEDGE: (
        "Search the institution's documents for a question the knowledge pack does not answer. "
        "Write the query in English. Returns up to three passages."
    ),
    ToolName.LIST_VISIT_SLOTS: "List up to three open campus visit slots between two dates.",
    ToolName.BOOK_VISIT: "Book a campus visit slot returned by list_visit_slots, for a number of visitors.",
    ToolName.SCHEDULE_CALLBACK: "Arrange a call back at the date and time the person names.",
    ToolName.SWITCH_LANGUAGE: "Continue the call in another language the person prefers.",
    ToolName.MARK_DO_NOT_CALL: "Stop all calls and messages to this person, at once.",
    ToolName.END_CALL: "Hang up after saying goodbye.",
    ToolName.RECORD_WHATSAPP_OPT_IN: "Record that the person agreed to receive WhatsApp messages.",
}

# Tools that only change the call itself. The agent runs them; the control plane records them.
LOCAL_TOOLS = frozenset({ToolName.SWITCH_LANGUAGE, ToolName.END_CALL})


class ToolArgumentError(ValueError):
    pass


def _clean_schema(schema: dict[str, Any]) -> dict[str, Any]:
    schema = {k: v for k, v in schema.items() if k != "title"}
    if "properties" in schema:
        schema["properties"] = {
            name: {k: v for k, v in prop.items() if k != "title"}
            for name, prop in schema["properties"].items()
        }
    schema.setdefault("properties", {})
    schema["additionalProperties"] = False
    schema["required"] = list(schema["properties"])
    return schema


def tool_specs(tools: Sequence[ToolName], languages: Sequence[str]) -> list[ToolSpec]:
    specs = []
    for name in tools:
        parameters = _clean_schema(ARGUMENTS[name].model_json_schema())
        if name is ToolName.SWITCH_LANGUAGE:
            parameters["properties"]["language"]["enum"] = list(languages)
        specs.append(ToolSpec(name=name.value, description=DESCRIPTIONS[name], parameters=parameters))
    return specs


def parse_arguments(name: ToolName, raw: dict[str, Any]) -> _Args:
    try:
        return ARGUMENTS[name].model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}"
            for e in exc.errors(include_url=False)
        )
        raise ToolArgumentError(f"Invalid arguments for {name.value}: {problems}") from exc
