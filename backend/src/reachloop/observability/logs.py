"""Structured logs for the API, the journey worker and the dialler.

Each process writes one JSON object per line (JSON Lines) to `<log_dir>/<process>.jsonl`. The file
rolls over at midnight UTC and keeps `log_retention_days` older files. The console gets the same
records, as readable text in development or as JSON where a log platform collects stdout.

A line has a fixed core, then the context of the work it belongs to, then its own fields:

    {"ts": "2026-12-16T10:20:30.123Z", "level": "info", "logger": "reachloop.llm",
     "event": "llm.call", "msg": "...", "process": "worker", "host": "...", "pid": 4120,
     "env": "dev", "version": "0.1.0",
     "workspace_id": "...", "campaign_id": "...", "contact_id": "...", "job_id": "...",
     "purpose": "call_analysis", "model": "...", "latency_ms": 812, "cost_inr": 0.04}

Context comes from `log_context(...)` (a scope: one request, one job, one call attempt) and
`bind(...)` (adds to the current scope once more is known, such as the workspace after sign-in).
Every line logged inside the scope carries those fields, so one id finds all the lines of a
request, a call or a contact.

Log ids, never personal data: names, numbers and what people said belong in the database, under
its encryption and access rules. As a safety net, phone numbers, email addresses and API keys
that reach a line anyway are masked before it is written.
"""

from __future__ import annotations

import contextlib
import contextvars
import itertools
import json
import logging
import re
import socket
import sys
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from reachloop import __version__

if TYPE_CHECKING:
    from reachloop.config import Settings

# Raised when a line's shape changes in a way a reader of old files must know about.
SCHEMA_VERSION = 1
LOG_SUFFIX = ".jsonl"
# A traceback longer than this is cut; the end, where the error is raised, is kept.
MAX_STACK_CHARS = 8000
MAX_STRING_CHARS = 4000

# --- Context -----------------------------------------------------------------------------------

_context: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "reachloop_log_context", default=None
)


def _clean(fields: Mapping[str, Any]) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, UUID) else v) for k, v in fields.items() if v is not None}


@contextlib.contextmanager
def log_context(**fields: Any) -> Iterator[dict[str, Any]]:
    """Every line logged inside the block carries `fields`, on top of the enclosing scope's."""
    scope = {**(_context.get() or {}), **_clean(fields)}
    token = _context.set(scope)
    try:
        yield scope
    finally:
        _context.reset(token)


def bind(**fields: Any) -> None:
    """Add fields to the current scope, for the rest of it.

    The scope's dict is changed in place, so fields bound inside a dependency or a helper still
    show on the lines its caller logs later in the same request or job. Outside any scope this
    starts one for the current task.
    """
    scope = _context.get()
    if scope is None:
        _context.set(_clean(fields))
    else:
        scope.update(_clean(fields))


def current_context() -> dict[str, Any]:
    return dict(_context.get() or {})


# --- Masking -----------------------------------------------------------------------------------

# Indian mobiles (6-9 then nine digits; +91, 91 or 0 in front; 98765 43210 or 98765-43210 split),
# and any number written + then 10 to 14 digits. Never inside a longer token, so ids, UUIDs,
# hashes, times and dates are left alone.
_PHONE = re.compile(r"(?<![\w\-+.:])(?:(?:\+?91[ \-]?|0)?[6-9]\d{4}[ \-]?\d{5}|\+\d{10,14})(?![\w\-:])")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_SECRET = re.compile(
    r"\b(?:Bearer\s+\S+|rl[dp]?_[A-Za-z0-9_\-]{12,}|EAA[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_\-]{16,})"
)


def _mask_phone(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return f"[phone ...{digits[-4:]}]"


def redact(text: str) -> str:
    """Mask phone numbers (last four digits kept, to match a number a client quotes), emails and
    keys."""
    if not text:
        return text
    text = _SECRET.sub("[secret]", text)
    text = _EMAIL.sub("[email]", text)
    return _PHONE.sub(_mask_phone, text)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        cut = value if len(value) <= MAX_STRING_CHARS else value[:MAX_STRING_CHARS] + "…"
        return redact(cut)
    if isinstance(value, Mapping):
        return {str(k): _scrub(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_scrub(v) for v in value]
    return value


def json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID | Path):
        return str(value)
    return repr(value)


# --- Formatting --------------------------------------------------------------------------------

# Attributes every LogRecord has; anything else on a record came from `extra=`.
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
    "message",
    "asctime",
    "taskName",
    "log_ctx",
    "log_seq",
    "event",
    "color_message",  # uvicorn's coloured copy of the message
}


def _extras(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in vars(record).items() if k not in _STANDARD and not k.startswith("_")}


def _record_context(record: logging.LogRecord) -> dict[str, Any]:
    captured = getattr(record, "log_ctx", None)
    return captured if captured is not None else current_context()


def _ts(created: float) -> str:
    return datetime.fromtimestamp(created, UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


# Numbers this process's lines in the order they were logged: the clock can give two lines the
# same time (on Windows it moves in steps of about 15 ms), and the number still orders them.
_sequence = itertools.count(1)


class ContextFilter(logging.Filter):
    """Copies the scope's fields and a sequence number onto the record when it is logged, before
    any handler queues it; every handler then writes the same ones."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "log_ctx"):
            record.log_ctx = current_context()
            record.log_seq = next(_sequence)
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per record; see the module docstring for the fields."""

    def __init__(self, *, process: str, env: str) -> None:
        super().__init__()
        self._static = {
            "process": process,
            "host": socket.gethostname(),
            "env": env,
            "version": __version__,
        }

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(self.entry(record), default=json_default, ensure_ascii=False)

    def entry(self, record: logging.LogRecord) -> dict[str, Any]:
        """The line as a dict, masked; values json_default cannot write are still objects."""
        entry: dict[str, Any] = {
            "ts": _ts(record.created),
            "level": record.levelname.lower(),
            "logger": record.name,
        }
        event = getattr(record, "event", None)
        if event:
            entry["event"] = event
        entry["msg"] = record.getMessage()
        entry.update(self._static)
        entry["pid"] = record.process
        seq = getattr(record, "log_seq", None)
        if seq is not None:
            entry["seq"] = seq
        for key, value in {**_record_context(record), **_extras(record)}.items():
            entry.setdefault(key, value)
        if record.exc_info and record.exc_info[0] is not None:
            exc = record.exc_info[1]
            stack = self.formatException(record.exc_info)
            entry["error"] = {
                "type": record.exc_info[0].__name__,
                "message": str(exc),
                "stack": stack[-MAX_STACK_CHARS:],
            }
        elif record.exc_text:
            entry["error"] = {"stack": record.exc_text[-MAX_STACK_CHARS:]}
        if record.stack_info:
            entry["stack_info"] = record.stack_info[-MAX_STACK_CHARS:]
        return _scrub(entry)


# Context fields shown first on a console line, in this order; the rest follow.
_CONSOLE_FIRST = ("request_id", "workspace_id", "campaign_id", "contact_id", "attempt_id", "job_id")


class ConsoleFormatter(logging.Formatter):
    """Readable lines for a developer's terminal, with the same fields as the JSON."""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s %(message)s")

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        fields = {**_record_context(record), **_extras(record)}
        ordered = [k for k in _CONSOLE_FIRST if k in fields] + [k for k in fields if k not in _CONSOLE_FIRST]
        event = getattr(record, "event", None)
        parts = ([f"event={event}"] if event else []) + [f"{k}={_short(fields[k])}" for k in ordered]
        if parts:
            first, newline, rest = line.partition("\n")
            line = f"{first}  | {' '.join(parts)}{newline}{rest}"
        return redact(line)


def _short(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=json_default, ensure_ascii=False)
    return text if len(text) <= 200 else text[:200] + "…"


# --- Set-up ------------------------------------------------------------------------------------

# Third-party loggers too chatty at INFO. httpx logs every request's full URL.
_QUIET = {"httpx": logging.WARNING, "httpcore": logging.WARNING, "openai": logging.WARNING}
# uvicorn logs through these; their lines go to our handlers instead. The access log is replaced by
# the API's own request line (reachloop.api.requests), which leaves out query strings and adds ids.
_UVICORN = ("uvicorn", "uvicorn.error", "uvicorn.access")


def log_file(log_dir: Path, process: str) -> Path:
    return log_dir / f"{process}{LOG_SUFFIX}"


def configure_logging(settings: Settings, *, process: str) -> None:
    """Send every record of this process to the console and, when on, to its JSON Lines file.

    Safe to call again: handlers it added before are replaced.
    """
    level = logging.getLevelNamesMapping()[settings.log_level]
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "reachloop", False):
            root.removeHandler(handler)
            handler.close()

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(
        JsonFormatter(process=process, env=settings.env)
        if settings.log_format == "json"
        else ConsoleFormatter()
    )
    handlers: list[logging.Handler] = [console]
    if settings.log_to_file:
        path = log_file(settings.log_dir, process)
        path.parent.mkdir(parents=True, exist_ok=True)
        file = TimedRotatingFileHandler(
            path,
            when="midnight",
            utc=True,
            backupCount=settings.log_retention_days,
            encoding="utf-8",
            delay=True,
        )
        file.setFormatter(JsonFormatter(process=process, env=settings.env))
        handlers.append(file)
    for handler in handlers:
        handler.setLevel(level)
    if settings.log_to_db:
        # Imported here: the handler needs the database driver, which reading files does not.
        from reachloop.observability.db_logs import DatabaseLogHandler

        database = DatabaseLogHandler(settings.database_url, process=process, env=settings.env)
        database.setLevel(logging.getLevelNamesMapping()[settings.log_db_level])
        handlers.append(database)
    for handler in handlers:
        handler.reachloop = True  # type: ignore[attr-defined]
        handler.addFilter(ContextFilter())
        root.addHandler(handler)
    root.setLevel(min(h.level for h in handlers))

    for name, quiet in _QUIET.items():
        logging.getLogger(name).setLevel(max(quiet, level))
    for name in _UVICORN:
        uv = logging.getLogger(name)
        uv.handlers.clear()
        uv.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.captureWarnings(True)
    logging.getLogger("reachloop").info(
        "%s logging to %s",
        process,
        ", ".join(
            [str(log_file(settings.log_dir, process))] * settings.log_to_file
            + ["the app_logs table"] * settings.log_to_db
            + ["the console"]
        ),
        extra={"event": "process.logging", "log_level": settings.log_level, "schema": SCHEMA_VERSION},
    )
