"""Langfuse traces: off by default, ids and cost only unless content is allowed, masked on the way out.

The spans are read from an in-memory exporter, so no Langfuse server is needed.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from reachloop.config import Settings
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ScriptedProvider
from reachloop.llm.types import Attribution, ChatMessage, JsonSchemaFormat, ModelUnavailable, TokenUsage
from reachloop.observability import tracing
from tests.factories import outage, reply, scripted_gateway
from tests.unit.test_llm_gateway import TWO_PROVIDERS, no_sleep

FORMAT = JsonSchemaFormat("thing", {"type": "object"})
WHO = Attribution(uuid.uuid4(), "call_attempt", uuid.uuid4())
ASK = [ChatMessage("system", "Label the call."), ChatMessage("user", "Caller: call me on 98765 43210")]


def langfuse_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "langfuse_base_url": "http://127.0.0.1:9",  # never reached: the exporter is in memory
        "langfuse_public_key": f"pk-lf-test-{uuid.uuid4().hex}",
        "langfuse_secret_key": "sk-lf-test",
        "env": "test",
        **overrides,
    }
    return Settings(_env_file=None, **values)


class Traces:
    def __init__(self, exporter: InMemorySpanExporter) -> None:
        self._exporter = exporter

    def spans(self) -> list[ReadableSpan]:
        assert tracing._state.client is not None
        tracing._state.client.flush()
        return list(self._exporter.get_finished_spans())

    def named(self, name: str) -> list[ReadableSpan]:
        return [s for s in self.spans() if s.name == name]

    def one(self, name: str) -> ReadableSpan:
        found = self.named(name)
        assert len(found) == 1, [s.name for s in self.spans()]
        return found[0]


@pytest.fixture
def traces(request: pytest.FixtureRequest) -> Iterator[Traces]:
    marker = request.node.get_closest_marker("capture_content")
    exporter = InMemorySpanExporter()
    on = tracing.configure_tracing(
        langfuse_settings(langfuse_capture_content=marker is not None),
        process="test",
        span_exporter=exporter,
        tracer_provider=TracerProvider(),
    )
    assert on
    try:
        yield Traces(exporter)
    finally:
        tracing.shutdown_tracing()


def attr(span: ReadableSpan, key: str) -> Any:
    return (span.attributes or {}).get(key)


def metadata(span: ReadableSpan, key: str) -> Any:
    value = attr(span, f"langfuse.observation.metadata.{key}")
    return json.loads(value) if isinstance(value, str) and value[:1] in '[{"' else value


# --- Off by default ----------------------------------------------------------------------------


def test_tracing_is_off_without_keys_and_every_call_is_a_no_op():
    settings = Settings(_env_file=None)
    assert tracing.configure_tracing(settings, process="test") is False
    assert not tracing.tracing_enabled()
    with tracing.trace_attributes(user_id=uuid.uuid4()), tracing.observe("step") as step:
        step.update(output={"a": 1}, level="ERROR")
    tracing.event("skip-model")
    assert tracing.content("what someone said") is None


async def test_gateway_still_answers_with_tracing_off():
    gateway, _ = scripted_gateway({"label": "interested"})
    result = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert result.data == {"label": "interested"}


# --- What a trace holds ------------------------------------------------------------------------


async def test_a_request_is_a_generation_inside_its_route_with_usage_cost_and_no_content(traces):
    gateway, _ = scripted_gateway(reply({"label": "interested"}, input_tokens=5000, cached=4000, output=200))
    await gateway.structured("call_analysis", ASK, FORMAT, WHO)

    route = traces.one("route-call-analysis")
    generation = traces.one("generate-call-analysis")
    assert attr(route, "langfuse.observation.type") == "chain"
    assert attr(generation, "langfuse.observation.type") == "generation"
    assert generation.parent is not None and generation.parent.span_id == route.context.span_id
    assert attr(generation, "langfuse.observation.model.name") == "sarvam-105b"
    usage = json.loads(attr(generation, "langfuse.observation.usage_details"))
    assert usage == {"input": 1000, "output": 200, "cache_read_input_tokens": 4000}
    cost = json.loads(attr(generation, "langfuse.observation.cost_details"))
    assert cost["total"] == pytest.approx(float(Decimal("0.016") / Decimal("88")))
    assert metadata(generation, "cost_inr") == "0.016000"
    assert metadata(route, "workspace_id") == str(WHO.workspace_id)
    # Nothing anyone said, and no model reply, without capture_content.
    for span in traces.spans():
        assert attr(span, "langfuse.observation.input") is None
        assert attr(span, "langfuse.observation.output") is None
    assert attr(route, "langfuse.environment") == "test"


@pytest.mark.capture_content
async def test_content_is_sent_only_when_allowed_and_phone_numbers_are_masked(traces):
    gateway, _ = scripted_gateway({"label": "interested", "note": "write to a@b.co"})
    await gateway.structured("call_analysis", ASK, FORMAT, WHO)

    generation = traces.one("generate-call-analysis")
    sent_input = attr(generation, "langfuse.observation.input")
    sent_output = attr(generation, "langfuse.observation.output")
    assert "Label the call." in sent_input
    assert "98765" not in sent_input and "[phone ...3210]" in sent_input
    assert "interested" in sent_output and "a@b.co" not in sent_output


async def test_a_failed_request_is_an_error_and_the_fallback_model_is_traced(traces):
    gateway = ModelGateway(
        TWO_PROVIDERS,
        {
            "a": ScriptedProvider("a", lambda *_: (_ for _ in ()).throw(outage())),
            "b": ScriptedProvider("b", lambda *_: reply({"label": "ok"})),
        },
        sleep=no_sleep,
        jitter=lambda: 0.5,
    )
    result = await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert result.fallback_used

    generations = traces.named("generate-call-analysis")
    levels = [attr(g, "langfuse.observation.level") for g in generations]
    assert levels.count("ERROR") == 2  # model-a, tried twice
    failed = next(g for g in generations if attr(g, "langfuse.observation.level") == "ERROR")
    assert "http_503" in attr(failed, "langfuse.observation.status_message")
    assert metadata(traces.one("route-call-analysis"), "fallback_used") == "true"


async def test_every_model_failing_marks_the_route_as_an_error(traces):
    gateway, _ = scripted_gateway(outage(), outage(), outage(), outage())
    with pytest.raises(ModelUnavailable):
        await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    route = traces.one("route-call-analysis")
    assert attr(route, "langfuse.observation.level") == "ERROR"


async def test_trace_attributes_reach_every_step(traces):
    contact = uuid.uuid4()
    gateway, _ = scripted_gateway({"label": "x"})
    with (
        tracing.trace_attributes(
            user_id=contact, session_id=contact, tags=["call-analysis"], metadata={"campaign_id": "c1"}
        ),
        tracing.observe("analyse-call", as_type="chain"),
    ):
        await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    for span in traces.spans():
        assert attr(span, "user.id") == str(contact)
        assert attr(span, "session.id") == str(contact)


async def test_an_exception_leaving_a_step_marks_it_and_is_raised_on(traces):
    with pytest.raises(RuntimeError), tracing.observe("handle-assistant-turn", as_type="agent"):
        raise RuntimeError("memory_changed")
    span = traces.one("handle-assistant-turn")
    assert attr(span, "langfuse.observation.level") == "ERROR"
    assert attr(span, "langfuse.observation.status_message") == "RuntimeError: memory_changed"


# --- Helpers -----------------------------------------------------------------------------------


def test_usage_puts_each_token_in_one_bucket():
    assert tracing.usage_details(TokenUsage(1000, 0, 50)) == {"input": 1000, "output": 50}
    assert tracing.usage_details(TokenUsage(1000, 2000, 50)) == {
        "input": 0,
        "output": 50,
        "cache_read_input_tokens": 1000,
    }


@pytest.mark.capture_content
async def test_masking_leaves_names_versions_and_metadata_alone(traces):
    with tracing.observe(
        "ask-assistant",
        as_type="chain",
        version="whatsapp_assistant@1.2.0",
        input={"message": "mail me at parent@example.com"},
        metadata={"prompt": "whatsapp_assistant@1.2.0"},
    ):
        pass
    span = traces.one("ask-assistant")
    assert attr(span, "langfuse.version") == "whatsapp_assistant@1.2.0"
    assert metadata(span, "prompt") == "whatsapp_assistant@1.2.0"
    assert "parent@example.com" not in attr(span, "langfuse.observation.input")


# --- The two switches --------------------------------------------------------------------------


def test_langfuse_s_own_variable_names_are_read_and_reachloop_s_win(monkeypatch):
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-from-langfuse-name")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-from-langfuse-name")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://us.cloud.langfuse.com")
    settings = Settings(_env_file=None)
    assert settings.langfuse_public_key == "pk-from-langfuse-name"
    assert settings.langfuse_base_url == "https://us.cloud.langfuse.com"
    monkeypatch.setenv("REACHLOOP_LANGFUSE_PUBLIC_KEY", "pk-from-reachloop-name")
    assert Settings(_env_file=None).langfuse_public_key == "pk-from-reachloop-name"


def test_disabled_in_the_environment_tracing_never_starts():
    started = tracing.configure_tracing(langfuse_settings(langfuse_enabled=False), process="test")
    assert started is False
    state = tracing.status()
    assert state.configured and not state.enabled_in_env and not state.active
    assert not tracing.tracing_enabled()


def test_starting_and_declining_tracing_log_at_info_without_clashing_with_log_record_fields(caplog):
    # The process name comes from the log formatter; putting it in `extra` raised KeyError at startup.
    with caplog.at_level("INFO", logger="reachloop.tracing"):
        off = tracing.configure_tracing(langfuse_settings(langfuse_enabled=False), process="api")
        on = tracing.configure_tracing(
            langfuse_settings(),
            process="api",
            span_exporter=InMemorySpanExporter(),
            tracer_provider=TracerProvider(),
        )
        tracing.shutdown_tracing()
    assert off is False and on is True
    events = [getattr(r, "event", None) for r in caplog.records]
    assert "tracing.off" in events and "tracing.on" in events


async def test_the_admin_switch_stops_new_traces_without_a_restart(traces):
    gateway, _ = scripted_gateway({"label": "a"}, {"label": "b"}, {"label": "c"})
    await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    tracing.set_switch(False)
    try:
        assert not tracing.tracing_enabled() and tracing.status().started
        await gateway.structured("call_analysis", ASK, FORMAT, WHO)
        assert len(traces.named("route-call-analysis")) == 1
    finally:
        tracing.set_switch(True)
    await gateway.structured("call_analysis", ASK, FORMAT, WHO)
    assert len(traces.named("route-call-analysis")) == 2
