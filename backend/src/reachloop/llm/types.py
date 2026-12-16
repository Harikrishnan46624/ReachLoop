"""Requests, replies and errors shared by the gateway and its providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str


@dataclass(frozen=True, slots=True)
class JsonSchemaFormat:
    """A strict structured-output format: the reply must be one JSON object matching `schema`."""

    name: str
    schema: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Attribution:
    """Who a request is for, so its tokens and cost land on the right workspace and call."""

    workspace_id: UUID | None
    source_type: str
    source_id: UUID | None


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int = 0  # includes cached tokens, as in the OpenAI usage format
    cached_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class ProviderReply:
    content: str
    finish_reason: str | None
    usage: TokenUsage
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModelCall:
    """One request to one model, successful or not. Every one is logged and priced."""

    model: str
    provider: str
    attempt: int
    latency_ms: int
    usage: TokenUsage
    cost_inr: Decimal
    error: str | None = None


@dataclass(frozen=True, slots=True)
class StructuredResult:
    data: dict[str, Any]
    model: str
    calls: tuple[ModelCall, ...]

    @property
    def cost_inr(self) -> Decimal:
        return sum((c.cost_inr for c in self.calls), Decimal(0))

    @property
    def latency_ms(self) -> int:
        return sum(c.latency_ms for c in self.calls)

    @property
    def fallback_used(self) -> bool:
        return bool(self.calls) and self.calls[-1].model != self.calls[0].model


class ProviderError(Exception):
    """A failed request. `retryable` says whether the same model may be asked again."""

    def __init__(
        self,
        code: str,
        message: str = "",
        *,
        retryable: bool,
        status: int | None = None,
        retry_after: float | None = None,
        usage: TokenUsage | None = None,
    ) -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after
        self.usage = usage  # tokens the provider billed for a reply that could not be used


@dataclass
class ModelError(Exception):
    """The gateway could not produce a result. `calls` holds every request made, for cost logging."""

    purpose: str
    reason: str
    calls: tuple[ModelCall, ...] = field(default=())

    def __str__(self) -> str:
        return f"{self.purpose}: {self.reason}"


class BudgetExceeded(ModelError):
    """The request is larger than the route allows. Nothing was sent."""


class ModelUnavailable(ModelError):
    """Every model on the route failed or was skipped. Worth retrying later."""
