"""What the control plane and the voice agent exchange over the agent API.

The agent job receives an AgentContext when it starts, sends every tool call for validation and
recording, and reports one CallResult at the end. The agent holds no database credentials: these
messages are all it knows about the workspace.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.calls.transcript import Transcript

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


class SttSettings(_Model):
    model: str = "saaras:v4"
    stream_type: str = "fast"
    mode: str = "transcribe"
    sample_rate: int = 16000
    vad_min_silence_ms: int = 400
    keyterms: list[str] = Field(default_factory=list, max_length=10)


class LlmSettings(_Model):
    model: str = "sarvam-105b-conversations"
    max_output_tokens: int = 150
    temperature: float = 0.4
    request_timeout_seconds: float = 8.0
    first_token_seconds: float = 1.5


class CallLimits(_Model):
    ringing_timeout_seconds: int = 30
    soft_wrap_seconds: int = 180
    hard_stop_seconds: int = 480
    max_tool_steps: int = 2
    user_turn_limit_seconds: float = 45.0
    endpointing_min_delay: float = 0.25
    endpointing_max_delay: float = 2.0
    false_interruption_timeout: float = 1.5


class AgentContext(_Model):
    attempt_id: UUID
    room_name: str
    call_to: str  # E.164; sent only to the agent job holding this attempt's token
    caller_number: str | None
    sip_trunk_ids: list[str]
    opening_language: str
    opening_text: str  # the approved disclosure line, spoken verbatim
    languages: list[str]
    voices: dict[str, VoiceSettings]
    instructions: str
    prompt_ref: str
    prompt_sha256: str
    tools: list[ToolSpec]
    stt: SttSettings
    llm: LlmSettings
    limits: CallLimits
    # Text every spoken figure must come from: the knowledge pack, the call context, the opening.
    grounding_sources: list[str]
    farewell: dict[str, str]
    subject_is_minor: bool
    expires_at: datetime


class ToolRequest(_Model):
    arguments: dict[str, Any] = Field(default_factory=dict)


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
    """What one dial used, for the cost of its step. Sent on every result, answered or not."""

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
    # The agent job's time in the room, and the SIP leg's time from the dial; both include ringing.
    session_seconds: float = Field(default=0, ge=0, le=86_400)
    sip_seconds: float = Field(default=0, ge=0, le=86_400)


class CallResult(_Model):
    system_outcome: SystemOutcome
    ended_at: datetime
    answered_at: datetime | None = None
    sip_status: int | None = None
    amd_result: str | None = None
    transcript: Transcript | None = None
    callback_at: datetime | None = None
    turn_latency: dict[str, Any] | None = None
    usage: UsageReport | None = None
