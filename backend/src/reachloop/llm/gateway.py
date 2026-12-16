"""One door for every language-model request.

For each request the gateway:
- refuses it before sending if it is over the route's input budget,
- tries the route's models in order, skipping any whose circuit breaker is open,
- retries retryable failures with exponential backoff and full jitter, honouring Retry-After,
- bounds every attempt with the route's timeout,
- parses the reply as one JSON object,
- prices, logs and traces every attempt, successful or not.

Schema and business-rule validation of the parsed object belongs to the caller, who knows the rules.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

from reachloop.domain.text import strip_nul
from reachloop.llm.providers import ChatProvider
from reachloop.llm.registry import ModelRegistry, Route
from reachloop.llm.types import (
    Attribution,
    BudgetExceeded,
    ChatMessage,
    JsonSchemaFormat,
    ModelCall,
    ModelUnavailable,
    ProviderError,
    ProviderReply,
    StructuredResult,
    TokenUsage,
)
from reachloop.observability import tracing

logger = logging.getLogger("reachloop.llm")

BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0


def estimate_tokens(text: str) -> int:
    """A deliberately high estimate: UTF-8 bytes / 3.

    English runs about 4 bytes a token, so this overestimates it by a quarter; Devanagari and
    Malayalam letters take 3 bytes each and tokenise at roughly one token a letter or less.
    """
    return len(text.encode("utf-8")) // 3 + 1


class CircuitBreaker:
    """Stops asking a model after `threshold` consecutive failures, for `cooldown` seconds.

    After the cooldown one request is let through; success closes the breaker, failure reopens it.
    """

    def __init__(
        self, threshold: int = 5, cooldown: float = 30.0, clock: Callable[[], float] = time.monotonic
    ):
        self._threshold = threshold
        self._cooldown = cooldown
        self._clock = clock
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}

    def allows(self, key: str) -> bool:
        opened = self._opened_at.get(key)
        return opened is None or self._clock() - opened >= self._cooldown

    def success(self, key: str) -> None:
        self._failures.pop(key, None)
        self._opened_at.pop(key, None)

    def failure(self, key: str) -> None:
        count = self._failures.get(key, 0) + 1
        self._failures[key] = count
        if count >= self._threshold:
            self._opened_at[key] = self._clock()


class ModelGateway:
    def __init__(
        self,
        registry: ModelRegistry,
        providers: Mapping[str, ChatProvider],
        *,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.registry = registry
        self._providers = dict(providers)
        self._breaker = breaker or CircuitBreaker(clock=clock)
        self._sleep = sleep
        self._jitter = jitter
        self._clock = clock

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        ceiling = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (attempt - 1))
        delay = ceiling * self._jitter()
        if retry_after is not None:
            delay = max(delay, min(retry_after, BACKOFF_CAP_SECONDS))
        return delay

    async def structured(
        self,
        purpose: str,
        messages: Sequence[ChatMessage],
        response_format: JsonSchemaFormat,
        attribution: Attribution,
    ) -> StructuredResult:
        route = self.registry.route(purpose)
        estimated = sum(estimate_tokens(m.content) for m in messages) + estimate_tokens(
            json.dumps(response_format.schema)
        )
        if estimated > route.max_input_tokens:
            raise BudgetExceeded(
                purpose, f"about {estimated} input tokens, over the budget of {route.max_input_tokens}"
            )

        calls: list[ModelCall] = []
        step = purpose.replace("_", "-")
        with tracing.observe(
            f"route-{step}",
            as_type="chain",
            metadata={
                "purpose": purpose,
                "source_type": attribution.source_type,
                "source_id": str(attribution.source_id) if attribution.source_id else None,
                "workspace_id": str(attribution.workspace_id) if attribution.workspace_id else None,
                "models": list(route.models),
                "registry": self.registry.version,
                "estimated_input_tokens": estimated,
            },
        ) as chain:
            for model_key in route.models:
                result = await self._try_model(purpose, model_key, route, messages, response_format, calls)
                if result is not None:
                    chain.update(
                        output=tracing.content(result.data),
                        metadata={
                            "model": model_key,
                            "fallback_used": result.fallback_used,
                            "requests": len(calls),
                            "cost_inr": str(result.cost_inr),
                        },
                    )
                    return result
            chain.update(
                level="ERROR",
                status_message=_summarise(calls) or "no model on the route is available",
                metadata={"requests": len(calls)},
            )
        raise ModelUnavailable(
            purpose, _summarise(calls) or "no model on the route is available", tuple(calls)
        )

    async def _try_model(
        self,
        purpose: str,
        model_key: str,
        route: Route,
        messages: Sequence[ChatMessage],
        response_format: JsonSchemaFormat,
        calls: list[ModelCall],
    ) -> StructuredResult | None:
        model = self.registry.models[model_key]
        provider = self._providers.get(model.provider)
        if provider is None:
            logger.warning(
                "model %s skipped: provider %s is not configured",
                model_key,
                model.provider,
                extra={"event": "llm.model_skipped", "model": model_key, "reason": "provider_not_configured"},
            )
            tracing.event("skip-model", metadata={"model": model_key, "reason": "provider_not_configured"})
            return None
        if not self._breaker.allows(model_key):
            logger.warning(
                "model %s skipped: circuit breaker open",
                model_key,
                extra={"event": "llm.model_skipped", "model": model_key, "reason": "circuit_open"},
            )
            tracing.event(
                "skip-model", metadata={"model": model_key, "reason": "circuit_open"}, level="WARNING"
            )
            return None

        for attempt in range(1, route.retries + 2):
            started = self._clock()
            reply: ProviderReply | None = None
            error: ProviderError | None = None
            with tracing.observe(
                f"generate-{purpose.replace('_', '-')}",
                as_type="generation",
                input=tracing.messages_input(messages),
                model=model.name,
                model_parameters={
                    "temperature": route.temperature,
                    "max_tokens": route.max_output_tokens,
                    "reasoning_effort": model.reasoning_effort,
                    "response_format": response_format.name,
                },
                metadata={"model_key": model_key, "provider": model.provider, "attempt": attempt},
            ) as generation:
                try:
                    async with asyncio.timeout(route.timeout_seconds):
                        reply = await provider.complete(
                            model,
                            messages,
                            response_format,
                            max_output_tokens=route.max_output_tokens,
                            temperature=route.temperature,
                            request_timeout=route.timeout_seconds,
                        )
                except ProviderError as exc:
                    error = exc
                except TimeoutError:
                    error = ProviderError("timeout", f"no reply in {route.timeout_seconds}s", retryable=True)

                data: dict[str, Any] | None = None
                # A reply that was cut off or empty is still billed.
                billed = reply.usage if reply else error.usage if error else None
                usage = billed or TokenUsage()
                if reply is not None:
                    data = _parse_object(reply.content)
                    if data is None:
                        error = ProviderError("invalid_json", "reply is not one JSON object", retryable=True)

                call = ModelCall(
                    model=model_key,
                    provider=model.provider,
                    attempt=attempt,
                    latency_ms=int((self._clock() - started) * 1000),
                    usage=usage,
                    cost_inr=self.registry.cost(model_key, usage) if billed else Decimal(0),
                    error=error.code if error else None,
                )
                generation.update(
                    output=tracing.content(data if data is not None else reply.content if reply else None),
                    usage_details=tracing.usage_details(usage) if billed else None,
                    cost_details=tracing.cost_details(call.cost_inr),
                    metadata={
                        "cost_inr": str(call.cost_inr),
                        "finish_reason": reply.finish_reason if reply else None,
                        "provider_request_id": reply.request_id if reply else None,
                        "retryable": error.retryable if error else None,
                        "http_status": error.status if error else None,
                    },
                    level="ERROR" if error else None,
                    status_message=str(error) if error else None,
                )
            calls.append(call)
            _log(purpose, call)

            if error is None and data is not None:
                self._breaker.success(model_key)
                return StructuredResult(data=data, model=model_key, calls=tuple(calls))

            assert error is not None
            self._breaker.failure(model_key)
            if not error.retryable or attempt > route.retries or not self._breaker.allows(model_key):
                return None
            await self._sleep(self._backoff(attempt, error.retry_after))
        return None


def _parse_object(content: str) -> dict[str, Any] | None:
    text = content.strip()
    # Some models wrap JSON in a code fence even under a schema; accept that one deviation.
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return strip_nul(value) if isinstance(value, dict) else None


def _summarise(calls: Sequence[ModelCall]) -> str:
    return ", ".join(f"{c.model}#{c.attempt}: {c.error}" for c in calls if c.error)


def _log(purpose: str, call: ModelCall) -> None:
    logger.log(
        logging.WARNING if call.error else logging.INFO,
        "llm %s on %s#%d: %d ms, %d in / %d out tokens, Rs %s%s",
        purpose,
        call.model,
        call.attempt,
        call.latency_ms,
        call.usage.input_tokens,
        call.usage.output_tokens,
        call.cost_inr,
        f", error: {call.error}" if call.error else "",
        extra={
            "event": "llm.call",
            "purpose": purpose,
            "model": call.model,
            "model_attempt": call.attempt,
            "latency_ms": call.latency_ms,
            "input_tokens": call.usage.input_tokens,
            "cached_tokens": call.usage.cached_tokens,
            "output_tokens": call.usage.output_tokens,
            "cost_inr": call.cost_inr,
            "ok": not call.error,
            "reason": call.error,
        },
    )
