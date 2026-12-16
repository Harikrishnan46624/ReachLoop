"""Structured logs: the JSON line, context, masking, the request log, the files and reading them."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import Depends, FastAPI

from reachloop import cli
from reachloop.api.request_log import RequestLog, bind_path_ids
from reachloop.config import Settings
from reachloop.observability import log_query
from reachloop.observability.logs import (
    ContextFilter,
    JsonFormatter,
    bind,
    configure_logging,
    current_context,
    log_context,
    redact,
)


class Lines(logging.Handler):
    """Formats each record as it is logged, as the file handler does."""

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(JsonFormatter(process="test", env="test"))
        self.addFilter(ContextFilter())
        self.lines: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(json.loads(self.format(record)))


@pytest.fixture
def lines():
    handler = Lines()
    logger = logging.getLogger("reachloop")
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield handler.lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)


# --- The line --------------------------------------------------------------------------------


def test_a_line_carries_the_core_the_context_and_its_own_fields(lines):
    attempt = uuid.uuid4()
    with log_context(workspace_id=uuid.uuid4(), attempt_id=attempt):
        logging.getLogger("reachloop.llm").info(
            "llm call", extra={"event": "llm.call", "cost_inr": Decimal("0.0425"), "latency_ms": 812}
        )
    [line] = lines
    assert line["level"] == "info"
    assert line["logger"] == "reachloop.llm"
    assert line["event"] == "llm.call"
    assert line["process"] == "test"
    assert line["ts"].endswith("Z")
    assert line["attempt_id"] == str(attempt)
    assert line["cost_inr"] == pytest.approx(0.0425)
    assert line["latency_ms"] == 812


def test_an_exception_becomes_an_error_object(lines):
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("reachloop.worker").exception("job failed", extra={"event": "job.error"})
    error = lines[0]["error"]
    assert error["type"] == "ValueError"
    assert error["message"] == "boom"
    assert "Traceback" in error["stack"]


def test_phone_numbers_emails_and_keys_are_masked_everywhere(lines):
    logging.getLogger("reachloop.whatsapp").warning(
        "send to +91 98765 43210 failed for parent@example.com with Bearer rl_abcdefghijklmnop",
        extra={"to": "9876543210", "nested": {"also": ["+919876543210"]}},
    )
    [line] = lines
    assert "98765" not in json.dumps(line)
    assert "[phone ...3210]" in line["msg"]
    assert "[email]" in line["msg"]
    assert "rl_abc" not in line["msg"]
    assert line["to"] == "[phone ...3210]"
    assert line["nested"]["also"] == ["[phone ...3210]"]


@pytest.mark.parametrize(
    "number",
    ["9876543210", "+919876543210", "+91 98765 43210", "+91-98765-43210", "098765 43210", "+14155550123"],
)
def test_common_ways_of_writing_a_mobile_number_are_masked(number):
    assert redact(f"call {number}, then") == f"call [phone ...{number[-4:]}], then"


def test_masking_leaves_ids_times_and_small_numbers_alone():
    for text in (
        str(uuid.UUID("12345678-1234-1234-1234-123456789012")),
        "2026-12-16T10:20:30.123Z",
        "attempt 3 of 5 took 1234 ms",
        "sha256 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "2026-12-16 12:38:04,095 INFO started",
        "C:\\Temp\\s\\122522895482\\logs",
        "epoch 1765881234567 and 9876543210123",
    ):
        assert redact(text) == text


# --- Context ---------------------------------------------------------------------------------


async def test_bind_inside_a_scope_reaches_its_later_lines_and_ends_with_it():
    async def sign_in() -> None:
        await asyncio.sleep(0)
        bind(workspace_id="w1")

    with log_context(request_id="r1"):
        await sign_in()
        assert current_context() == {"request_id": "r1", "workspace_id": "w1"}
        with log_context(job_id="j1"):
            bind(contact_id="c1")
            assert current_context()["contact_id"] == "c1"
        assert "contact_id" not in current_context()
        assert "job_id" not in current_context()
    assert current_context() == {}


# --- The request log -------------------------------------------------------------------------


def request_app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(bind_path_ids)])

    @app.get("/v1/campaigns/{campaign_id}")
    async def campaign(campaign_id: str) -> dict[str, str]:
        bind(workspace_id="w-signed-in")
        logging.getLogger("reachloop.api").info("inside the route", extra={"event": "test.inside"})
        return {"id": campaign_id}

    @app.get("/v1/broken")
    async def broken() -> None:
        raise RuntimeError("database fell over")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.add_middleware(RequestLog, slow_ms=10_000)
    return app


def client_for(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_each_request_gets_an_id_that_ties_its_lines_together(lines):
    async with client_for(request_app()) as client:
        response = await client.get("/v1/campaigns/c-42?q=9876543210")
    request_id = response.headers["x-request-id"]
    inside, request = lines
    assert inside["event"] == "test.inside"
    assert inside["request_id"] == request_id
    assert inside["campaign_id"] == "c-42"
    assert request["event"] == "http.request"
    assert request["request_id"] == request_id
    assert request["route"] == "/v1/campaigns/{campaign_id}"
    assert request["status"] == 200
    assert request["campaign_id"] == "c-42"
    assert request["workspace_id"] == "w-signed-in"  # bound inside the route
    assert "q=" not in json.dumps(request)  # no query string


async def test_a_callers_request_id_is_kept_when_it_is_well_formed(lines):
    async with client_for(request_app()) as client:
        kept = await client.get("/v1/campaigns/x", headers={"X-Request-ID": "console-1234abcd"})
        replaced = await client.get("/v1/campaigns/x", headers={"X-Request-ID": "bad id<script>"})
    assert kept.headers["x-request-id"] == "console-1234abcd"
    assert replaced.headers["x-request-id"] != "bad id<script>"
    assert len(replaced.headers["x-request-id"]) == 32


async def test_a_failing_request_is_logged_as_an_error_with_its_traceback(lines):
    async with client_for(request_app()) as client:
        response = await client.get("/v1/broken")
    assert response.status_code == 500
    [line] = [x for x in lines if x.get("event") == "http.request"]
    assert line["level"] == "error"
    assert line["status"] == 500
    assert line["error"]["type"] == "RuntimeError"


async def test_health_probes_are_not_logged_while_they_pass(lines):
    async with client_for(request_app()) as client:
        await client.get("/healthz")
    assert lines == []


# --- Files -----------------------------------------------------------------------------------


@pytest.fixture
def restore_root_logging():
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    yield
    for handler in list(root.handlers):
        if handler not in before:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)


def test_each_process_writes_json_lines_to_its_own_file(tmp_path, restore_root_logging):
    settings = Settings(log_dir=tmp_path, log_format="json", log_to_db=False)
    configure_logging(settings, process="worker")
    configure_logging(settings, process="worker")  # again: no second set of handlers
    with log_context(job_id="j-1"):
        logging.getLogger("reachloop.journeys").info("ran", extra={"event": "job.ran"})
    for handler in logging.getLogger().handlers:
        handler.flush()
    written = [json.loads(x) for x in (tmp_path / "worker.jsonl").read_text(encoding="utf-8").splitlines()]
    ran = [x for x in written if x.get("event") == "job.ran"]
    assert len(ran) == 1
    assert ran[0]["job_id"] == "j-1"
    assert ran[0]["process"] == "worker"


# --- Reading them back -----------------------------------------------------------------------


def write(path: Path, entries: list[dict]) -> None:
    path.write_text("".join(json.dumps(e) + "\n" for e in entries) + "not json\n", encoding="utf-8")


@pytest.fixture
def log_dir(tmp_path) -> Path:
    write(
        tmp_path / "api.jsonl",
        [
            {
                "ts": "2026-12-16T10:00:01.000Z",
                "level": "info",
                "process": "api",
                "event": "http.request",
                "method": "GET",
                "route": "/v1/campaigns",
                "status": 200,
                "duration_ms": 40,
                "request_id": "r1",
                "workspace_id": "w1",
                "msg": "GET /v1/campaigns -> 200",
            },
            {
                "ts": "2026-12-16T10:00:05.000Z",
                "level": "error",
                "process": "api",
                "event": "http.request",
                "method": "POST",
                "route": "/v1/runs",
                "status": 500,
                "duration_ms": 900,
                "request_id": "r2",
                "workspace_id": "w1",
                "msg": "POST /v1/runs -> 500",
                "error": {"type": "RuntimeError", "message": "boom"},
            },
        ],
    )
    write(
        tmp_path / "worker.jsonl.2026-12-15",
        [
            {
                "ts": "2026-12-15T23:59:00.000Z",
                "level": "info",
                "process": "worker",
                "event": "llm.call",
                "purpose": "call_analysis",
                "model": "m1",
                "latency_ms": 800,
                "input_tokens": 1000,
                "output_tokens": 100,
                "cost_inr": 0.05,
                "ok": True,
                "contact_id": "c1",
                "job_id": "j1",
                "job_kind": "analyse_call",
                "msg": "llm",
            },
        ],
    )
    write(
        tmp_path / "worker.jsonl",
        [
            {
                "ts": "2026-12-16T10:00:03.000Z",
                "level": "warning",
                "process": "worker",
                "event": "job.retry",
                "job_kind": "analyse_call",
                "contact_id": "c1",
                "job_id": "j1",
                "msg": "will retry",
                "reason": "timeout",
            },
        ],
    )
    return tmp_path


def test_search_merges_every_file_in_time_order_and_skips_bad_lines(log_dir):
    stats = log_query.ReadStats()
    found = list(log_query.search(log_dir, log_query.Query(), stats))
    assert [e["ts"][11:19] for e in found] == ["23:59:00", "10:00:01", "10:00:03", "10:00:05"]
    assert stats.unreadable == 3


def test_search_filters_by_level_event_id_and_time(log_dir):
    def ts(query: log_query.Query) -> list[str]:
        return [e["ts"] for e in log_query.search(log_dir, query)]

    assert ts(log_query.Query(min_level="warning")) == [
        "2026-12-16T10:00:03.000Z",
        "2026-12-16T10:00:05.000Z",
    ]
    assert len(ts(log_query.Query(events=["llm.*"]))) == 1
    assert len(ts(log_query.Query(any_id="c1"))) == 2  # trace: the model call and the retry
    assert len(ts(log_query.Query(equals={"workspace_id": "w1"}, processes=["api"]))) == 2
    since = log_query.parse_time("2026-12-16")
    assert len(ts(log_query.Query(since=since))) == 3


def test_summary_groups_errors_and_measures_routes_and_models(log_dir):
    summary = log_query.summarise(log_query.search(log_dir, log_query.Query()))
    text = summary.render()
    assert summary.http_errors["POST /v1/runs"] == 1
    assert summary.llm[("call_analysis", "m1")]["cost"] == pytest.approx(0.05)
    assert summary.jobs["analyse_call"]["retry"] == 1
    assert "RuntimeError" in text
    assert "call_analysis" in text


def test_relative_times_parse():
    now = log_query.parse_time("2026-12-16T12:00:00Z")
    assert log_query.parse_time("2h", now=now).hour == 10
    assert log_query.parse_time("7d", now=now).day == 9


def test_the_cli_traces_one_id(log_dir, capsys):
    cli.main(["logs", "trace", "j1", "--since", "all", "--dir", str(log_dir)])
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2
    assert "llm.call" in out[0]
    assert "job.retry" in out[1]
