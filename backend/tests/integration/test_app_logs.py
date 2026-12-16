"""Log lines in the database: written in the background, closed to the application, kept by day.

Each test finds its own lines by ids it made up, so runs that share the test database do not see
each other's lines.
"""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from reachloop.observability import log_query
from reachloop.observability.db_logs import DatabaseLogHandler, asyncpg_dsn
from reachloop.observability.logs import ContextFilter, log_context
from tests.integration.conftest import ADMIN_URL, APP_URL

pytestmark = pytest.mark.integration

ADMIN = asyncpg_dsn(ADMIN_URL)
APP = asyncpg_dsn(APP_URL)


@pytest.fixture
async def admin(migrated):
    connection = await asyncpg.connect(ADMIN)
    yield connection
    await connection.close()


@contextlib.contextmanager
def db_logger(url: str = APP_URL) -> Iterator[tuple[logging.Logger, DatabaseLogHandler]]:
    """A logger whose lines go only to a database handler; closing it writes what is queued."""
    handler = DatabaseLogHandler(url, process="worker", env="test", flush_seconds=0.05)
    handler.addFilter(ContextFilter())
    logger = logging.getLogger(f"reachloop.test.{uuid.uuid4().hex}")
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        yield logger, handler
    finally:
        handler.close()
        logger.removeHandler(handler)


async def test_lines_are_written_with_their_ids_in_columns_and_the_rest_in_fields(admin):
    workspace, contact = uuid.uuid4(), uuid.uuid4()
    with (
        db_logger() as (logger, handler),
        log_context(
            workspace_id=workspace, contact_id=contact, job_id="not-a-uuid", request_id="req-12345678"
        ),
    ):
        logger.info("sent to 9876543210", extra={"event": "whatsapp.sent", "template": "visit_reminder"})
        try:
            raise ValueError("boom")
        except ValueError:
            logger.exception("job failed", extra={"event": "job.error"})
    assert handler.written == 2

    sent, failed = await admin.fetch("SELECT * FROM app_logs WHERE workspace_id = $1 ORDER BY ts", workspace)
    assert sent["event"] == "whatsapp.sent"
    assert sent["level_no"] == 20
    assert sent["process"] == "worker"
    assert sent["contact_id"] == contact
    assert sent["request_id"] == "req-12345678"
    assert sent["job_id"] is None  # not a UUID: kept in fields instead
    assert "9876543210" not in sent["msg"]
    entry = log_query._db_entry(sent)
    assert entry["template"] == "visit_reminder"
    assert entry["job_id"] == "not-a-uuid"
    assert failed["level"] == "error"
    assert failed["error_type"] == "ValueError"
    assert "Traceback" in log_query._db_entry(failed)["error"]["stack"]


async def test_the_application_role_can_write_but_never_read_or_change_the_table(admin):
    marker = uuid.uuid4()
    app = await asyncpg.connect(APP)
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.fetch("SELECT * FROM app_logs")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.execute(
                "INSERT INTO app_logs (ts, level, level_no, logger, msg, process) "
                "VALUES (now(), 'info', 20, 'x', 'forged', 'api')"
            )
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.execute("DELETE FROM app_logs")
        row = {"ts": "2026-12-16T10:00:00Z", "level": "info", "level_no": 20, "logger": "t"}
        row |= {"msg": "hello", "process": "api", "workspace_id": str(marker)}
        assert await app.fetchval("SELECT write_app_logs($1::jsonb)", json.dumps([row])) == 1
    finally:
        await app.close()
    assert await admin.fetchval("SELECT count(*) FROM app_logs WHERE workspace_id = $1", marker) == 1


async def test_upkeep_creates_coming_days_and_drops_days_past_retention(admin):
    today = datetime.now(UTC).date()
    await admin.execute(
        "CREATE TABLE IF NOT EXISTS app_logs_20200101 PARTITION OF app_logs "
        "FOR VALUES FROM ('2020-01-01 00:00+00') TO ('2020-01-02 00:00+00')"
    )
    # A line far ahead lands in the default partition; its day then gets no partition of its own.
    far = datetime.now(UTC) + timedelta(days=20)
    old = datetime.now(UTC) - timedelta(days=45)
    marker = uuid.uuid4().hex
    for ts in (far, old):
        await admin.execute(
            "INSERT INTO app_logs (ts, level, level_no, logger, msg, process) VALUES ($1, 'info', 20, 'x', $2, 'api')",
            ts,
            marker,
        )
    app = await asyncpg.connect(APP)
    try:
        done = json.loads(await app.fetchval("SELECT maintain_app_logs(30, 25)"))
    finally:
        await app.close()

    partitions = {
        r["relname"]
        for r in await admin.fetch(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'app_logs'::regclass"
        )
    }
    assert f"app_logs_{today:%Y%m%d}" in partitions
    assert f"app_logs_{today + timedelta(days=24):%Y%m%d}" in partitions
    assert f"app_logs_{far.date():%Y%m%d}" not in partitions  # its line is in the default partition
    assert "app_logs_20200101" not in partitions
    assert done["pruned_default_rows"] >= 1
    left = await admin.fetch("SELECT ts FROM app_logs_default WHERE msg = $1", marker)
    assert [r["ts"] for r in left] == [far]  # the 45-day-old line is gone, the far one stays
    await admin.execute("DELETE FROM app_logs WHERE msg = $1", marker)


async def test_the_logs_command_searches_the_table(admin):
    attempt, run = uuid.uuid4(), str(uuid.uuid4())
    with db_logger() as (logger, _):
        with log_context(attempt_id=attempt, request_id=f"req-{run[:12]}", marker=run):
            logger.info("call placed", extra={"event": "call.dispatched"})
            logger.warning(
                "model slow", extra={"event": "llm.call", "purpose": "call_analysis", "latency_ms": 9000}
            )
        with log_context(marker=run):
            logger.info("unrelated", extra={"event": "job.ran"})

    def query(**kwargs) -> log_query.Query:
        kwargs.setdefault("equals", {})["marker"] = run
        return log_query.Query(since=datetime.now(UTC) - timedelta(minutes=5), **kwargs)

    traced = await log_query.search_db(ADMIN, query(any_id=str(attempt)))
    assert [e["event"] for e in traced] == ["call.dispatched", "llm.call"]
    assert len(await log_query.search_db(ADMIN, query(any_id=f"req-{run[:12]}"))) == 2
    problems = await log_query.search_db(ADMIN, query(min_level="warning"))
    assert [e["event"] for e in problems] == ["llm.call"]
    by_field = await log_query.search_db(ADMIN, query(events=["llm.*"], equals={"purpose": "call_analysis"}))
    assert by_field[0]["latency_ms"] == 9000
    latest = await log_query.search_db(ADMIN, query(), latest=1)
    assert [e["event"] for e in latest] == ["job.ran"]
    summary = await log_query.summarise_db(ADMIN, query())
    assert summary.entries == 3
    assert summary.llm[("call_analysis", "")]["calls"] == 1


async def test_a_database_that_cannot_be_reached_never_blocks_the_caller():
    started = datetime.now(UTC)
    with db_logger("postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none") as (logger, handler):
        for _ in range(100):
            logger.warning("still answering")
        assert datetime.now(UTC) - started < timedelta(seconds=1)
    assert handler.written == 0
