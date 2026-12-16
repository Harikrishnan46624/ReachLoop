"""Model providers behind one interface, so the gateway can fall back from one to another."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any, Protocol

import httpx

from reachloop.llm.registry import ModelSpec, ProviderSpec
from reachloop.llm.types import ChatMessage, JsonSchemaFormat, ProviderError, ProviderReply, TokenUsage


class ChatProvider(Protocol):
    name: str

    async def complete(
        self,
        model: ModelSpec,
        messages: Sequence[ChatMessage],
        response_format: JsonSchemaFormat,
        *,
        max_output_tokens: int,
        temperature: float,
        request_timeout: float,
    ) -> ProviderReply: ...


# Error codes that mean "do not ask this model again": the request or the account is the problem.
_FATAL_CODES = frozenset(
    {
        "insufficient_quota_error",
        "invalid_api_key_error",
        "authentication_error",
        "invalid_request_error",
        "unprocessable_entity_error",
        "not_found_error",
    }
)
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    try:
        return max(float(value), 0.0) if value is not None else None
    except ValueError:
        return None


def _error_from_response(response: httpx.Response) -> ProviderError:
    status = response.status_code
    code = f"http_{status}"
    try:
        body = response.json()
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            code = error["code"]
    except ValueError:
        pass
    if status == 402:
        code = "insufficient_quota_error"
    # Sarvam returns 429 both for rate limits (retry) and for exhausted credits (do not).
    retryable = status in _RETRYABLE_STATUS and code not in _FATAL_CODES
    return ProviderError(
        code, f"HTTP {status}", retryable=retryable, status=status, retry_after=_retry_after(response)
    )


class OpenAICompatibleProvider:
    """Chat completions in the OpenAI wire format, as Sarvam serves them at /v1/chat/completions."""

    def __init__(
        self,
        name: str,
        spec: ProviderSpec,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key:
            raise ValueError(f"no API key for provider {name!r}")
        self.name = name
        self._url = spec.base_url.rstrip("/") + "/chat/completions"
        self._headers = {"content-type": "application/json"}
        for header in spec.auth_headers:
            self._headers[header] = f"Bearer {api_key}" if header == "authorization" else api_key
        self._client = client or httpx.AsyncClient()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete(
        self,
        model: ModelSpec,
        messages: Sequence[ChatMessage],
        response_format: JsonSchemaFormat,
        *,
        max_output_tokens: int,
        temperature: float,
        request_timeout: float,
    ) -> ProviderReply:
        body: dict[str, Any] = {
            "model": model.name,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": max_output_tokens,
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_format.name,
                    "schema": response_format.schema,
                    "strict": True,
                },
            },
        }
        if model.reasoning_effort is not None:
            body["reasoning_effort"] = model.reasoning_effort
        try:
            response = await self._client.post(
                self._url, json=body, headers=self._headers, timeout=request_timeout
            )
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", type(exc).__name__, retryable=True) from exc
        except httpx.TransportError as exc:
            raise ProviderError("network_error", type(exc).__name__, retryable=True) from exc
        if response.status_code != 200:
            raise _error_from_response(response)
        return self._parse(response)

    @staticmethod
    def _parse(response: httpx.Response) -> ProviderReply:
        try:
            payload = response.json()
            choice = payload["choices"][0]
            content = choice["message"].get("content")
            usage = payload.get("usage") or {}
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderError("malformed_reply", type(exc).__name__, retryable=True) from exc
        finish_reason = choice.get("finish_reason")
        details = usage.get("prompt_tokens_details") or {}
        tokens = TokenUsage(
            input_tokens=int(usage.get("prompt_tokens") or 0),
            cached_tokens=int(details.get("cached_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
        )
        if finish_reason == "length":
            return _cut_off(content, tokens, payload.get("id"))
        if not isinstance(content, str) or not content.strip():
            raise ProviderError("empty_reply", retryable=True, usage=tokens)
        return ProviderReply(content, finish_reason, tokens, payload.get("id"))


def _cut_off(content: Any, tokens: TokenUsage, request_id: str | None) -> ProviderReply:
    """A reply that hit max_tokens.

    Under a strict JSON schema the model sometimes pads with whitespace until the limit, after a
    complete object or in the middle of one (seen live on sarvam-105b, 16 December 2026). A complete
    object followed by nothing but whitespace is the answer, and the caller checks it as usual. A
    runaway of whitespace is chance, so asking again is worth it; a reply cut off in its words is
    too long for the budget, and asking again will not help.
    """
    text = content if isinstance(content, str) else ""
    stripped = text.lstrip()
    try:
        value, end = json.JSONDecoder().raw_decode(stripped)
    except ValueError:
        value, end = None, 0
    if isinstance(value, dict) and not stripped[end:].strip():
        return ProviderReply(stripped[:end], "length", tokens, request_id)
    runaway = len(text) - len(text.rstrip()) >= WHITESPACE_RUNAWAY
    raise ProviderError(
        "truncated",
        "reply hit max_tokens" + (" padding with whitespace" if runaway else ""),
        retryable=runaway,
        usage=tokens,
    )


# Trailing whitespace this long means the model was padding, not writing.
WHITESPACE_RUNAWAY = 200


Responder = Callable[[ModelSpec, Sequence[ChatMessage], JsonSchemaFormat], ProviderReply]


class ScriptedProvider:
    """A deterministic provider for tests and offline evaluation runs.

    `respond` builds each reply from the request; raising ProviderError simulates a failure.
    """

    def __init__(self, name: str, respond: Responder) -> None:
        self.name = name
        self._respond = respond
        self.requests: list[tuple[str, list[ChatMessage]]] = []

    async def complete(
        self,
        model: ModelSpec,
        messages: Sequence[ChatMessage],
        response_format: JsonSchemaFormat,
        *,
        max_output_tokens: int,
        temperature: float,
        request_timeout: float,
    ) -> ProviderReply:
        self.requests.append((model.name, list(messages)))
        return self._respond(model, messages, response_format)
