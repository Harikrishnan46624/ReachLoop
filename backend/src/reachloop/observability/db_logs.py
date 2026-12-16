"""Log lines into the database table app_logs (migration 0016), off the request path.

`emit()` only masks the line and puts it on a bounded queue. A background thread, with its own
event loop and its own connection, writes the queue in batches through write_app_logs(). A request
or a job never waits for the database, and a slow or missing database never stops one: when the
queue is full, or a batch still fails after its retries, its lines are dropped. They are still in
the file and on the console. The number dropped is written as a `logs.dropped` line once writing
works again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import queue
import sys
import threading
import time
import uuid
from typing import Any

import asyncpg

from reachloop.observability.logs import JsonFormatter, json_default

# Columns of app_logs filled from a line; everything else goes into `fields`.
CORE_COLUMNS = (
    "ts",
    "level",
    "logger",
    "event",
    "msg",
    "process",
    "host",
    "pid",
    "seq",
    "env",
    "version",
    "request_id",
)
UUID_COLUMNS = ("workspace_id", "campaign_id", "contact_id", "attempt_id", "job_id")
LEVEL_NUMBERS = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}
# Lines from these loggers are not written to the table: the writer's own driver would log about
# its own writes, in a loop.
IGNORED_LOGGERS = ("asyncpg", "reachloop.observability")

BATCH_SIZE = 500
FLUSH_SECONDS = 1.0
QUEUE_SIZE = 20_000
WRITE_ATTEMPTS = 3
CLOSE_TIMEOUT_SECONDS = 5.0
WARN_EVERY_SECONDS = 60.0


def asyncpg_dsn(url: str) -> str:
    """SQLAlchemy's postgresql+asyncpg:// URL as asyncpg itself takes it."""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _uuid(value: Any) -> str | None:
    try:
        return str(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def to_row(entry: dict[str, Any]) -> dict[str, Any]:
    """A masked log entry as one app_logs row. An id that is not a UUID stays in `fields`."""
    fields = dict(entry)
    row: dict[str, Any] = {key: fields.pop(key, None) for key in CORE_COLUMNS}
    row["level_no"] = LEVEL_NUMBERS.get(str(row["level"]), 0)
    if row["request_id"] is not None:
        row["request_id"] = str(row["request_id"])[:64]
    for key in ("pid", "seq"):
        if not isinstance(row[key], int):
            row[key] = None
    for key in UUID_COLUMNS:
        parsed = _uuid(fields[key]) if fields.get(key) is not None else None
        if parsed is not None:
            row[key] = parsed
            del fields[key]
        else:
            row[key] = None
    error = fields.get("error")
    row["error_type"] = error.get("type") if isinstance(error, dict) else None
    row["fields"] = fields
    return row


class DatabaseLogHandler(logging.Handler):
    """Writes every record it gets to app_logs, in batches, from a thread of its own."""

    def __init__(
        self,
        database_url: str,
        *,
        process: str,
        env: str,
        batch_size: int = BATCH_SIZE,
        flush_seconds: float = FLUSH_SECONDS,
        queue_size: int = QUEUE_SIZE,
    ) -> None:
        super().__init__()
        self._dsn = asyncpg_dsn(database_url)
        self._process = process
        self._formatter = JsonFormatter(process=process, env=env)
        self._batch_size = batch_size
        self._flush_seconds = flush_seconds
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=queue_size)
        self._stopping = threading.Event()
        self._dropped_lock = threading.Lock()
        self._dropped = 0
        self.written = 0
        self.dropped_total = 0
        self._last_warning = 0.0
        self._thread = threading.Thread(target=self._run, name=f"reachloop-db-logs-{process}", daemon=True)
        self._thread.start()

    # --- Called by logging, on any thread ------------------------------------------------------

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(IGNORED_LOGGERS) or threading.current_thread() is self._thread:
            return
        try:
            row = to_row(self._formatter.entry(record))
        except Exception:  # noqa: BLE001  a line that cannot be built must not break the caller
            self.handleError(record)
            return
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            self._drop(1)

    def close(self) -> None:
        """Write what is queued (for up to CLOSE_TIMEOUT_SECONDS), then stop the thread."""
        if not self._stopping.is_set():
            self._stopping.set()
            self._thread.join(CLOSE_TIMEOUT_SECONDS)
        super().close()

    # --- The writer thread ----------------------------------------------------------------------

    def _drop(self, count: int) -> None:
        with self._dropped_lock:
            self._dropped += count
            self.dropped_total += count

    def _run(self) -> None:
        asyncio.run(self._writer())

    def _take(self) -> list[dict[str, Any]]:
        """The next batch: waits for a first line, then up to flush_seconds for more."""
        try:
            batch = [self._queue.get(timeout=0.2)]
        except queue.Empty:
            return []
        deadline = time.monotonic() + (0 if self._stopping.is_set() else self._flush_seconds)
        while len(batch) < self._batch_size:
            remaining = deadline - time.monotonic()
            try:
                batch.append(
                    self._queue.get(timeout=remaining) if remaining > 0 else self._queue.get_nowait()
                )
            except queue.Empty:
                break
        return batch

    async def _writer(self) -> None:
        connection: asyncpg.Connection | None = None
        try:
            while not (self._stopping.is_set() and self._queue.empty()):
                batch = self._take()
                if batch:
                    connection = await self._write_batch(connection, batch)
        finally:
            if connection is not None and not connection.is_closed():
                await connection.close()

    async def _write_batch(
        self, connection: asyncpg.Connection | None, batch: list[dict[str, Any]]
    ) -> asyncpg.Connection | None:
        attempts = 1 if self._stopping.is_set() else WRITE_ATTEMPTS
        note, noted = self._dropped_note()
        rows = batch + note
        for attempt in range(1, attempts + 1):
            try:
                if connection is None or connection.is_closed():
                    connection = await asyncpg.connect(
                        self._dsn,
                        timeout=5,
                        command_timeout=10,
                        server_settings={"application_name": f"reachloop-{self._process}-logs"},
                    )
                await connection.fetchval(
                    "SELECT write_app_logs($1::jsonb)",
                    json.dumps(rows, default=json_default, ensure_ascii=False),
                )
                self.written += len(batch)
                return connection
            except Exception as exc:  # noqa: BLE001  the database is down, refused, or timed out
                if connection is not None:
                    connection.terminate()
                connection = None
                self._warn(exc)
                if attempt < attempts:
                    await asyncio.sleep(min(2**attempt, 30))
        self._drop(len(batch))
        with self._dropped_lock:
            self._dropped += noted  # still to be reported, with the next batch that is written
        return connection

    def _dropped_note(self) -> tuple[list[dict[str, Any]], int]:
        """A line saying how many lines were lost since the last write, and that number."""
        with self._dropped_lock:
            count, self._dropped = self._dropped, 0
        if not count:
            return [], 0
        record = logging.LogRecord(
            "reachloop.logs",
            logging.WARNING,
            __file__,
            0,
            "%d log lines were not written to the database",
            (count,),
            None,
        )
        record.event = "logs.dropped"
        record.dropped = count
        record.log_ctx = {}
        return [to_row(self._formatter.entry(record))], count

    def _warn(self, exc: Exception) -> None:
        # Straight to stderr: a log line about failing to write log lines would only queue another.
        now = time.monotonic()
        if now - self._last_warning >= WARN_EVERY_SECONDS:
            self._last_warning = now
            sys.stderr.write(
                f"reachloop logs: writing to app_logs failed ({type(exc).__name__}: {exc}); "
                "lines are still written to the log file\n"
            )
