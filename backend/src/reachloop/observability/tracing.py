"""Traces of the language-model work, sent to Langfuse.

One trace per unit of work: a call analysed, a WhatsApp turn answered, a fact sheet drafted.
Inside it, the gateway's route (`chain`) holds one `generation` per request to a model, with the
model, token usage, cost and latency; knowledge search is a `retriever`. The person's id is the
trace's user and session, so the Sessions view shows one contact's calls and chats in order.

Two switches. REACHLOOP_LANGFUSE_ENABLED (with the base URL and both keys) decides whether a
process starts tracing at all. The platform admin's switch (platform_controls.llm_tracing, on the
console's Controls page) turns a started process's tracing off and on again without a restart;
each process follows it through follow_switch(). Off either way, every call here is a no-op
that costs a function call, and tests and scripts need no Langfuse at all.

What people said stays out by default. A trace carries ids, names of steps, models, tokens, cost,
latency, status and error codes. Prompts, replies, transcripts and search queries go only through
`content()`, which passes them on when REACHLOOP_LANGFUSE_CAPTURE_CONTENT is true, for a
self-hosted Langfuse in India that is cleared to hold them. Phone numbers, email addresses and keys
are masked on the way out either way (logs.redact), as a safety net.

Tracing never breaks the work it watches: the SDK sends from a background thread and swallows its
own errors, and a failure to start is logged and leaves tracing off.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from reachloop import __version__
from reachloop.observability.logs import redact

if TYPE_CHECKING:
    from langfuse import Langfuse
    from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter

    from reachloop.config import Settings
    from reachloop.llm.types import ChatMessage, TokenUsage

logger = logging.getLogger("reachloop.tracing")

ObservationType = Literal[
    "span", "generation", "agent", "tool", "chain", "retriever", "evaluator", "guardrail"
]
Level = Literal["DEBUG", "DEFAULT", "WARNING", "ERROR"]

# Langfuse refuses a trace attribute (user, session, tag, metadata value) over 200 characters.
MAX_ATTRIBUTE_CHARS = 200
MAX_STATUS_CHARS = 300


class _State:
    client: Langfuse | None = None
    # The platform admin's switch (platform_controls.llm_tracing), followed by follow_switch().
    switch_on: bool = True
    capture_content: bool = False
    inr_per_usd: Decimal = Decimal(0)
    # What the environment says, for the admin page, whether or not tracing started.
    enabled_in_env: bool = False
    has_keys: bool = False
    host: str | None = None


_state = _State()


def _client() -> Langfuse | None:
    """The client, when tracing is configured and the platform switch is on."""
    return _state.client if _state.switch_on else None


@dataclass(frozen=True)
class TracingStatus:
    enabled_in_env: bool  # REACHLOOP_LANGFUSE_ENABLED
    configured: bool  # base URL and both keys set
    started: bool  # this process holds a working client
    switch_on: bool  # the platform admin's switch
    host: str | None
    capture_content: bool

    @property
    def active(self) -> bool:
        return self.started and self.switch_on


def status() -> TracingStatus:
    return TracingStatus(
        enabled_in_env=_state.enabled_in_env,
        configured=_state.has_keys,
        started=_state.client is not None,
        switch_on=_state.switch_on,
        host=_state.host,
        capture_content=_state.capture_content,
    )


def set_switch(on: bool) -> None:
    """Follow the platform admin's switch. Steps already open finish; new ones follow it."""
    if on != _state.switch_on:
        _state.switch_on = on
        logger.info(
            "language-model tracing switched %s by the platform admin",
            "on" if on else "off",
            extra={"event": "tracing.switched", "on": on},
        )


# --- Lifecycle ---------------------------------------------------------------------------------


def configure_tracing(
    settings: Settings,
    *,
    process: str,
    span_exporter: SpanExporter | None = None,
    tracer_provider: TracerProvider | None = None,
) -> bool:
    """Start sending traces if Langfuse is configured. Returns whether tracing is on.

    Tests pass their own exporter and provider, to read what would be sent without a server.
    """
    shutdown_tracing()
    _state.enabled_in_env = settings.langfuse_enabled
    _state.has_keys = bool(
        settings.langfuse_public_key and settings.langfuse_secret_key and settings.langfuse_base_url
    )
    _state.host = urlsplit(settings.langfuse_base_url).hostname if settings.langfuse_base_url else None
    _state.capture_content = settings.langfuse_capture_content
    if not (settings.langfuse_enabled and _state.has_keys):
        if _state.has_keys:
            logger.info(
                "language-model tracing is off (REACHLOOP_LANGFUSE_ENABLED=false)",
                extra={"event": "tracing.off"},
            )
        return False
    assert settings.langfuse_secret_key is not None and settings.langfuse_base_url is not None
    try:
        from langfuse import Langfuse

        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_base_url,
            environment=settings.env,
            release=__version__,
            sample_rate=settings.langfuse_sample_rate,
            mask_otel_spans=_mask_spans,
            span_exporter=span_exporter,
            tracer_provider=tracer_provider,
        )
    except Exception:  # noqa: BLE001  tracing is optional; the process runs without it
        logger.exception("could not start Langfuse tracing; carrying on without it")
        return False
    _state.client = client
    _state.switch_on = True
    _state.inr_per_usd = settings.langfuse_inr_per_usd
    logger.info(
        "tracing language-model work to %s%s",
        settings.langfuse_base_url,
        " with content" if settings.langfuse_capture_content else " (ids, tokens and cost only)",
        extra={
            "event": "tracing.on",
            "capture_content": settings.langfuse_capture_content,
        },
    )
    return True


def shutdown_tracing() -> None:
    """Send what is queued and stop. Call once when the process ends."""
    client, _state.client = _state.client, None
    if client is None:
        return
    try:
        client.shutdown()
    except Exception:  # noqa: BLE001
        logger.warning("Langfuse did not shut down cleanly", exc_info=True)


def tracing_enabled() -> bool:
    """Whether new steps are traced: configured, started, and switched on."""
    return _client() is not None


def content(value: Any) -> Any:
    """`value` if traces may carry what people said and what models replied, else None."""
    return value if _client() is not None and _state.capture_content else None


# --- Observations ------------------------------------------------------------------------------


class Observation:
    """A step of a trace. Without Langfuse, every method does nothing."""

    __slots__ = ("_span",)

    def __init__(self, span: Any = None) -> None:
        self._span = span

    def update(
        self,
        *,
        input: Any = None,  # noqa: A002  the Langfuse field's name
        output: Any = None,
        metadata: Mapping[str, Any] | None = None,
        level: Level | None = None,
        status_message: str | None = None,
        model: str | None = None,
        usage_details: Mapping[str, int] | None = None,
        cost_details: Mapping[str, float] | None = None,
    ) -> None:
        if self._span is None:
            return
        fields: dict[str, Any] = {
            "input": input,
            "output": output,
            "metadata": dict(metadata) if metadata else None,
            "level": level,
            "status_message": status_message[:MAX_STATUS_CHARS] if status_message else None,
            "model": model,
            "usage_details": dict(usage_details) if usage_details else None,
            "cost_details": dict(cost_details) if cost_details else None,
        }
        self._span.update(**{k: v for k, v in fields.items() if v is not None})


_NOOP = Observation()


@contextlib.contextmanager
def observe(
    name: str,
    *,
    as_type: ObservationType = "span",
    input: Any = None,  # noqa: A002  the Langfuse field's name
    metadata: Mapping[str, Any] | None = None,
    version: str | None = None,
    model: str | None = None,
    model_parameters: Mapping[str, Any] | None = None,
) -> Iterator[Observation]:
    """A step, current for the block: steps started inside it nest under it.

    An exception leaving the block marks the step ERROR, with the exception's type and message,
    and is raised on unchanged.
    """
    client = _client()
    if client is None:
        yield _NOOP
        return
    with client.start_as_current_observation(
        name=name,
        as_type=as_type,
        input=input,
        metadata=dict(metadata) if metadata else None,
        version=version,
        model=model,
        model_parameters=dict(model_parameters) if model_parameters else None,
    ) as span:
        observation = Observation(span)
        try:
            yield observation
        except BaseException as exc:
            observation.update(level="ERROR", status_message=f"{type(exc).__name__}: {exc}")
            raise


def event(
    name: str,
    *,
    metadata: Mapping[str, Any] | None = None,
    level: Level | None = None,
    status_message: str | None = None,
) -> None:
    """A moment in the current trace that takes no time, such as a model skipped."""
    client = _client()
    if client is None:
        return
    client.create_event(
        name=name, metadata=dict(metadata) if metadata else None, level=level, status_message=status_message
    )


@contextlib.contextmanager
def trace_attributes(
    *,
    user_id: object | None = None,
    session_id: object | None = None,
    tags: Sequence[str] | None = None,
    metadata: Mapping[str, object | None] | None = None,
    version: str | None = None,
) -> Iterator[None]:
    """Who and what the trace is about, for every step started inside the block.

    Open it before the trace's first step. Ids only: user and session are the contact's id.
    """
    if _client() is None:
        yield
        return
    from langfuse import propagate_attributes

    with propagate_attributes(
        user_id=_short(user_id),
        session_id=_short(session_id),
        tags=list(tags) if tags else None,
        metadata={k: s for k, v in metadata.items() if (s := _short(v)) is not None} if metadata else None,
        version=version,
    ):
        yield


def _short(value: object | None) -> str | None:
    return None if value is None else str(value)[:MAX_ATTRIBUTE_CHARS]


# --- Model requests ----------------------------------------------------------------------------


def messages_input(messages: Sequence[ChatMessage]) -> list[dict[str, str]] | None:
    """A generation's input as role-labelled messages, when content is captured."""
    return content([{"role": m.role, "content": m.content} for m in messages])


def usage_details(usage: TokenUsage) -> dict[str, int]:
    """Langfuse counts each token in exactly one bucket; our input count includes cached tokens."""
    cached = min(usage.cached_tokens, usage.input_tokens)
    details = {"input": usage.input_tokens - cached, "output": usage.output_tokens}
    if cached:
        details["cache_read_input_tokens"] = cached
    return details


def cost_details(cost_inr: Decimal) -> dict[str, float] | None:
    """Langfuse shows cost in US dollars. The exact rupee figure goes in metadata as `cost_inr`."""
    if not _state.inr_per_usd or not cost_inr:
        return None
    return {"total": float(cost_inr / _state.inr_per_usd)}


# --- Masking -----------------------------------------------------------------------------------


# The attributes that can carry what people said or what a model or provider replied. Names,
# ids, versions and metadata are set by our code, and masking them would only break them: the
# email pattern reads a prompt reference such as whatsapp_assistant@1.2.0 as an address.
_MASKED_FIELDS = frozenset({"input", "output", "status_message"})


def _masked_key(key: str) -> bool:
    return key.startswith("langfuse.") and key.rsplit(".", 1)[-1] in _MASKED_FIELDS


def _mask_spans(*, params: MaskOtelSpansParams) -> MaskOtelSpansResult:
    """Mask phone numbers, email addresses and keys in inputs, outputs and status messages."""
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

    patches = {}
    for identifier, span in params.spans.items():
        changed: dict[str, Any] = {}
        for key, value in (span.attributes or {}).items():
            if isinstance(value, str) and _masked_key(key):
                masked = redact(value)
                if masked != value:
                    changed[key] = masked
        if changed:
            patches[identifier] = OtelSpanPatch(set_attributes=changed)
    return MaskOtelSpansResult(span_patches=patches)
