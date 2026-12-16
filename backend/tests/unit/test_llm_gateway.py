"""The model gateway: budgets, retries, fallbacks, circuit breaking, pricing; and the HTTP provider."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from reachloop.llm.gateway import CircuitBreaker, ModelGateway
from reachloop.llm.providers import OpenAICompatibleProvider, ScriptedProvider
from reachloop.llm.registry import model_registry, parse_registry
from reachloop.llm.types import (
    Attribution,
    BudgetExceeded,
    ChatMessage,
    JsonSchemaFormat,
    ModelUnavailable,
    ProviderError,
    TokenUsage,
)
from tests.factories import outage, reply, scripted_gateway

FORMAT = JsonSchemaFormat("thing", {"type": "object"})
WHO = Attribution(None, "test", None)
ASK = [ChatMessage("user", "Label this call.")]

TWO_PROVIDERS = parse_registry(
    """
version: test
providers:
  a: {kind: openai_compatible, base_url: "https://a.example/v1", api_key_setting: a_key}
  b: {kind: openai_compatible, base_url: "https://b.example/v1", api_key_setting: b_key}
models:
  m-a: {provider: a, name: model-a, context_tokens: 10000,
        price_inr_per_million: {input: "10", cached_input: "0.25", output: "25"}}
  m-b: {provider: b, name: model-b, context_tokens: 10000,
        price_inr_per_million: {input: "20", cached_input: "1", output: "50"}}
routes:
  call_analysis: {models: [m-a, m-b], timeout_seconds: 1, retries: 1, max_input_tokens: 2000,
                  max_output_tokens: 500, temperature: 0}
"""
)


async def no_sleep(_: float) -> None:
    return None


def two_provider_gateway(a_replies: list, b_replies: list, **kwargs) -> ModelGateway:
    def responder(queue: list):
        def respond(model, messages, response_format):
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return reply(item)

        return respond

    return ModelGateway(
        TWO_PROVIDERS,
        {"a": ScriptedProvider("a", responder(a_replies)), "b": ScriptedProvider("b", responder(b_replies))},
        sleep=no_sleep,
        jitter=lambda: 0.5,
        **kwargs,
    )


# --- Registry --------------------------------------------------------------------------------


def test_packaged_registry_prices_sarvam_105b():
    registry = model_registry()
    route = registry.route("call_analysis")
    assert route.models[0] == "sarvam-105b"
    # 1,000 fresh input tokens at ₹10/M, 4,000 cached at ₹0.25/M, 200 output at ₹25/M.
    cost = registry.cost("sarvam-105b", TokenUsage(input_tokens=5000, cached_tokens=4000, output_tokens=200))
    assert cost == Decimal("0.016000")


def test_registry_rejects_unknown_models_and_oversized_budgets():
    with pytest.raises(ValueError, match="unknown model"):
        parse_registry(
            "version: test\nproviders: {}\nmodels: {}\nroutes: {r: {models: [x], timeout_seconds: 1, retries: 0, "
            "max_input_tokens: 1, max_output_tokens: 1, temperature: 0}}"
        )
    with pytest.raises(ValueError, match="exceeds the context"):
        parse_registry(
            """
version: test
providers: {a: {kind: openai_compatible, base_url: "https://a", api_key_setting: k}}
models: {m: {provider: a, name: m, context_tokens: 100, price_inr_per_million: {input: 1, cached_input: 1, output: 1}}}
routes: {r: {models: [m], timeout_seconds: 1, retries: 0, max_input_tokens: 90, max_output_tokens: 20, temperature: 0}}
"""
        )


# --- Gateway ---------------------------------------------------------------------------------


async def test_a_good_reply_is_parsed_and_priced():
    gateway, provider = scripted_gateway({"ok": True})
    result = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert result.data == {"ok": True}
    assert result.model == "sarvam-105b" and not result.fallback_used
    assert result.cost_inr == Decimal("0.015000")  # 1,000 in at ₹10/M + 200 out at ₹25/M
    assert len(provider.requests) == 1


async def test_retryable_failures_are_retried_on_the_same_model():
    gateway, provider = scripted_gateway(outage(), "not json", {"ok": 1})
    result = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert result.data == {"ok": 1}
    assert [c.error for c in result.calls] == ["http_503", "invalid_json", None]
    assert len(provider.requests) == 3


async def test_a_code_fenced_reply_is_accepted():
    gateway, _ = scripted_gateway('```json\n{"ok": 2}\n```')
    assert (await gateway.structured("call_analysis", ASK, FORMAT, WHO)).data == {"ok": 2}


async def test_a_fatal_error_falls_back_to_the_next_model():
    quota = ProviderError("insufficient_quota_error", retryable=False, status=429)
    gateway = two_provider_gateway([quota], [{"from": "b"}])
    result = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert result.data == {"from": "b"} and result.model == "m-b" and result.fallback_used
    assert [(c.model, c.error) for c in result.calls] == [("m-a", "insufficient_quota_error"), ("m-b", None)]


async def test_when_every_model_fails_the_error_carries_every_request():
    gateway = two_provider_gateway([outage(), outage()], [outage(), outage()])
    with pytest.raises(ModelUnavailable) as caught:
        await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert len(caught.value.calls) == 4  # one try and one retry on each model


async def test_an_oversized_request_is_refused_before_sending():
    gateway, provider = scripted_gateway({"never": "sent"})
    with pytest.raises(BudgetExceeded):
        await gateway.structured("call_analysis", [ChatMessage("user", "x" * 200_000)], FORMAT, WHO)
    assert provider.requests == []


async def test_a_slow_model_times_out_and_is_retried():
    class Slow:
        name = "a"
        calls = 0

        async def complete(self, model, messages, response_format, **_):
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(5)
            return reply({"late": False})

    registry = parse_registry(
        """
version: test
providers: {a: {kind: openai_compatible, base_url: "https://a", api_key_setting: k}}
models: {m: {provider: a, name: m, context_tokens: 1000, price_inr_per_million: {input: 1, cached_input: 1, output: 1}}}
routes: {call_analysis: {models: [m], timeout_seconds: 0.05, retries: 1, max_input_tokens: 500,
         max_output_tokens: 100, temperature: 0}}
"""
    )
    slow = Slow()
    gateway = ModelGateway(registry, {"a": slow}, sleep=no_sleep)
    result = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert [c.error for c in result.calls] == ["timeout", None]


async def test_the_circuit_breaker_skips_a_failing_model_until_it_cools_down():
    now = [0.0]
    breaker = CircuitBreaker(threshold=2, cooldown=30, clock=lambda: now[0])
    gateway = two_provider_gateway(
        [outage(), outage(), {"from": "a"}], [{"from": "b"}, {"from": "b"}], breaker=breaker
    )
    first = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert first.model == "m-b"  # a failed twice and opened its breaker
    second = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert [c.model for c in second.calls] == ["m-b"]  # a is not even tried
    now[0] = 31
    third = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert third.model == "m-a"


async def test_a_model_without_a_configured_provider_is_skipped():
    gateway = ModelGateway(model_registry(), {}, sleep=no_sleep)
    with pytest.raises(ModelUnavailable):
        await gateway.structured("call_analysis", ASK, FORMAT, WHO)


# --- OpenAI-compatible HTTP provider ---------------------------------------------------------


def http_provider(handler) -> OpenAICompatibleProvider:
    spec = model_registry().providers["sarvam"]
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenAICompatibleProvider("sarvam", spec, "sk_test_key", client=client)


async def _complete(provider: OpenAICompatibleProvider):
    return await provider.complete(
        model_registry().models["sarvam-105b"],
        [ChatMessage("system", "rules"), ChatMessage("user", "call")],
        JsonSchemaFormat("call_outcome", {"type": "object"}),
        max_output_tokens=2000,
        temperature=0.2,
        request_timeout=5,
    )


async def test_the_provider_sends_a_strict_schema_request_and_reads_usage():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [
                    {"message": {"role": "assistant", "content": '{"a": 1}'}, "finish_reason": "stop"}
                ],
                "usage": {
                    "prompt_tokens": 1200,
                    "completion_tokens": 80,
                    "total_tokens": 1280,
                    "prompt_tokens_details": {"cached_tokens": 1000},
                },
            },
        )

    result = await _complete(http_provider(handler))
    assert seen["url"] == "https://api.sarvam.ai/v1/chat/completions"
    assert seen["headers"]["authorization"] == "Bearer sk_test_key"
    assert seen["headers"]["api-subscription-key"] == "sk_test_key"
    body = seen["body"]
    assert body["model"] == "sarvam-105b" and body["reasoning_effort"] == "low"
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "call_outcome", "schema": {"type": "object"}, "strict": True},
    }
    assert result.content == '{"a": 1}'
    assert result.usage == TokenUsage(input_tokens=1200, cached_tokens=1000, output_tokens=80)


@pytest.mark.parametrize(
    ("status", "body", "code", "retryable"),
    [
        (429, {"error": {"code": "rate_limit_exceeded_error"}}, "rate_limit_exceeded_error", True),
        (429, {"error": {"code": "insufficient_quota_error"}}, "insufficient_quota_error", False),
        (402, {}, "insufficient_quota_error", False),
        (503, {}, "http_503", True),
        (500, {"error": {"code": "internal_server_error"}}, "internal_server_error", True),
        (400, {"error": {"code": "invalid_request_error"}}, "invalid_request_error", False),
        (403, {"error": {"code": "invalid_api_key_error"}}, "invalid_api_key_error", False),
    ],
)
async def test_provider_errors_say_whether_to_retry(status, body, code, retryable):
    provider = http_provider(lambda _: httpx.Response(status, json=body, headers={"retry-after": "7"}))
    with pytest.raises(ProviderError) as caught:
        await _complete(provider)
    assert (caught.value.code, caught.value.retryable) == (code, retryable)
    assert caught.value.retry_after == 7.0


@pytest.mark.parametrize(
    ("choice", "code", "retryable"),
    [
        ({"message": {"content": '{"a"'}, "finish_reason": "length"}, "truncated", False),
        ({"message": {"content": None}, "finish_reason": "stop"}, "empty_reply", True),
    ],
)
async def test_unusable_replies_are_errors(choice, code, retryable):
    usage = {"prompt_tokens": 120, "completion_tokens": 40}
    provider = http_provider(lambda _: httpx.Response(200, json={"choices": [choice], "usage": usage}))
    with pytest.raises(ProviderError) as caught:
        await _complete(provider)
    assert (caught.value.code, caught.value.retryable) == (code, retryable)
    # They are billed all the same, so the tokens travel with the error.
    assert (caught.value.usage.input_tokens, caught.value.usage.output_tokens) == (120, 40)


PADDING = "\n  " * 400


@pytest.mark.parametrize(
    ("content", "outcome"),
    [
        # A finished object, then whitespace to the limit: that object is the answer.
        (
            '{"label": "lead", "fields": {"visitors": 2}}' + PADDING,
            {"label": "lead", "fields": {"visitors": 2}},
        ),
        # Whitespace in the middle of the object: chance, so it is asked again.
        ('{"label": "lead", "fields": {"visitors": 2' + PADDING, ("truncated", True)),
        # Cut off in its words: too long for the budget, asking again will not help.
        ('{"label": "lead", "summary": "the parent said that', ("truncated", False)),
    ],
)
async def test_a_reply_cut_off_at_the_limit_is_kept_retried_or_refused(content, outcome):
    choice = {"message": {"content": content}, "finish_reason": "length"}
    usage = {"prompt_tokens": 900, "completion_tokens": 2000}
    provider = http_provider(lambda _: httpx.Response(200, json={"choices": [choice], "usage": usage}))
    if isinstance(outcome, dict):
        reply = await _complete(provider)
        assert json.loads(reply.content) == outcome and reply.usage.output_tokens == 2000
        return
    with pytest.raises(ProviderError) as caught:
        await _complete(provider)
    assert (caught.value.code, caught.value.retryable) == outcome
    assert caught.value.usage.output_tokens == 2000


async def test_network_failures_are_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderError) as caught:
        await _complete(http_provider(handler))
    assert (caught.value.code, caught.value.retryable) == ("network_error", True)
