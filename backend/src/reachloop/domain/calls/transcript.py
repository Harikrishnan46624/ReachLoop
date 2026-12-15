"""The transcript the voice agent writes at hang-up: the only input the post-call loop needs.

The agent stores it as JSON in object storage, encrypted with the workspace key. This model is
the contract between the real-time loop and the post-call loop; schema_version changes with it.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from reachloop.domain.campaigns.spec import ToolName


class Speaker(StrEnum):
    AGENT = "agent"
    CALLER = "caller"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Turn(_Model):
    speaker: Speaker
    text: Annotated[str, Field(max_length=4000)]
    language: str | None = Field(None, max_length=10)
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    interrupted: bool = False


class ToolCall(_Model):
    name: ToolName
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool
    result: dict[str, Any] | None = None
    error: Annotated[str, Field(max_length=500)] | None = None
    at: AwareDatetime | None = None


class Transcript(_Model):
    schema_version: Literal[1] = 1
    call_attempt_id: UUID
    started_at: AwareDatetime
    ended_at: AwareDatetime
    opening_language: str = Field(max_length=10)
    end_reason: Annotated[str, Field(max_length=100)] | None = None
    turns: tuple[Turn, ...] = Field(default=(), max_length=400)
    tool_calls: tuple[ToolCall, ...] = Field(default=(), max_length=100)

    @property
    def duration_seconds(self) -> int:
        return max(int((self.ended_at - self.started_at).total_seconds()), 0)

    def caller_words(self) -> int:
        return sum(len(t.text.split()) for t in self.turns if t.speaker is Speaker.CALLER)

    def successful(self, tool: ToolName) -> list[ToolCall]:
        return [call for call in self.tool_calls if call.name is tool and call.ok]

    def booked_slots(self) -> list[datetime]:
        """Start times of every successful book_visit, as the tool returned them."""
        slots = []
        for call in self.successful(ToolName.BOOK_VISIT):
            value = (call.result or {}).get("starts_at")
            if isinstance(value, str):
                try:
                    moment = datetime.fromisoformat(value)
                except ValueError:
                    continue
                if moment.tzinfo is not None:
                    slots.append(moment)
        return slots
