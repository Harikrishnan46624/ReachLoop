"""What the control plane and the voice agent exchange.

The voice agent runs on Sarvam Voice Agents. The dialler builds an AgentContext for each call and
sends what the agent needs (the opening line, the instructions, a token for this attempt) with the
request that places it. During the call the agent's tools send every tool call to the agent API
for validation and recording; at the end Sarvam posts the call's result to a webhook, which is
turned into one CallResult. The agent holds no database credentials: these messages are all it
knows about the workspace.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.calls.transcript import Transcript
from reachloop.domain.text import strip_nul

ModelName = Annotated[str, Field(min_length=1, max_length=100)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolSpec(_Model):
    name: str
    description: str
    parameters: dict[str, Any]


class VoiceSettings(_Model):
    language: str
    model: str  # bulbul:v4-flash, or bulbul:v3 for Malayalam
    speaker: str
    pace: float = 0.93


class CallLimits(_Model):
    # The Sarvam app's own maximum call length must be no longer than hard_stop_seconds.
    soft_wrap_seconds: int = 180
    hard_stop_seconds: int = 480


class AgentContext(_Model):
    attempt_id: UUID
    call_to: str  # E.164; sent only to Sarvam, to place this call, and to this attempt's token
    contact_name: str | None  # None when the enquiry gave no name: the agent must not guess one
    caller_number: str | None
    # The Sarvam telephony connection the caller number is on: a caller ID's own (its trunk_ref),
    # else the platform's. None when neither is set up.
    connection_id: str | None
    opening_language: str
    opening_text: str  # the approved disclosure line, spoken verbatim
    languages: list[str]
    instructions: str
    prompt_ref: str
    prompt_sha256: str
    tools: list[ToolSpec]
    keyterms: list[str] = Field(default_factory=list, max_length=10)  # speech recognition hotwords
    limits: CallLimits
    # Text every spoken figure must come from: the knowledge pack, the call context, the opening.
    grounding_sources: list[str]
    farewell: dict[str, str]
    subject_is_minor: bool
    expires_at: datetime


class ToolRequest(_Model):
    arguments: dict[str, Any] = Field(default_factory=dict)

    @field_validator("arguments", mode="before")
    @classmethod
    def _storable(cls, value: Any) -> Any:
        return strip_nul(value)


class ToolResponse(_Model):
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None

    def for_model(self) -> dict[str, Any]:
        """What the language model sees: the result, or the reason the call was refused."""
        if self.ok:
            return self.result or {}
        return {"error": self.error or "The tool call failed."}


class UsageReport(_Model):
    """What one dial used, for the cost of its step, beyond its connected time.

    Sarvam Voice Agents prices a call per connected minute, speech and model included, so a call
    placed through it reports none of these: its cost lines come from the connected time alone.
    An agent that runs its own speech and model reports them here.
    """

    stt_seconds: float = Field(default=0, ge=0)
    stt_model: ModelName | None = None
    tts_characters: int = Field(default=0, ge=0)
    # Characters per voice model: Malayalam speaks with a dearer model than English and Hindi.
    tts_characters_by_model: dict[ModelName, Annotated[int, Field(ge=0)]] = Field(
        default_factory=dict, max_length=10
    )
    llm_input_tokens: int = Field(default=0, ge=0)
    llm_cached_tokens: int = Field(default=0, ge=0)
    llm_output_tokens: int = Field(default=0, ge=0)


class CallResult(_Model):
    system_outcome: SystemOutcome
    ended_at: AwareDatetime
    answered_at: AwareDatetime | None = None
    sip_status: int | None = None
    amd_result: str | None = None
    transcript: Transcript | None = None
    callback_at: AwareDatetime | None = None
    turn_latency: dict[str, Any] | None = None
    usage: UsageReport | None = None
    # The network said the number does not exist: it is marked invalid instead of retried.
    number_invalid: bool = False

    @model_validator(mode="before")
    @classmethod
    def _storable(cls, data: Any) -> Any:
        return strip_nul(data)
