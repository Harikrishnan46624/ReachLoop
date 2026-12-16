"""Read the logs back: filter, follow one id through every process, summarise.

From the app_logs table (search_db, summarise_db), where the filters run as SQL, or from the JSON
Lines files, which works on a laptop with a copy of a server's var/logs as well as on the server.
Each file is already in time order; the files are merged by time, so a search over weeks of logs
streams rather than loading them.
"""

from __future__ import annotations

import fnmatch
import heapq
import json
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from reachloop.observability.logs import LOG_SUFFIX

LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40, "critical": 50}
# Fields that hold an id worth following; `trace` matches any of them.
ID_FIELDS = (
    "request_id",
    "workspace_id",
    "campaign_id",
    "contact_id",
    "attempt_id",
    "job_id",
    "run_id",
    "delivery_id",
    "api_key_id",
    "inbound_event_id",
    "provider_attempt_id",
    "provider_message_id",
    "knowledge_set_id",
)
_RELATIVE = re.compile(r"(\d+)\s*([mhdw])")
_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_time(value: str, *, now: datetime | None = None) -> datetime:
    """`30m`, `2h`, `7d`, `1w` back from now, or an ISO date or time (UTC unless it says)."""
    now = now or datetime.now(UTC)
    match = _RELATIVE.fullmatch(value.strip().lower())
    if match:
        return now - timedelta(**{_UNITS[match.group(2)]: int(match.group(1))})
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _entry_time(entry: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(entry["ts"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None


def log_files(log_dir: Path, processes: Iterable[str] = ()) -> list[Path]:
    """Current and rolled-over files: api.jsonl, api.jsonl.2026-12-15, ..."""
    wanted = set(processes)
    found = []
    for path in sorted(log_dir.glob(f"*{LOG_SUFFIX}*")):
        process = path.name.split(LOG_SUFFIX)[0]
        if path.is_file() and (not wanted or process in wanted):
            found.append(path)
    return found


@dataclass
class ReadStats:
    files: int = 0
    lines: int = 0
    unreadable: int = 0


def _read(path: Path, since: datetime | None, stats: ReadStats) -> Iterator[tuple[str, dict[str, Any]]]:
    # A file last written before `since` holds nothing newer.
    if since is not None and datetime.fromtimestamp(path.stat().st_mtime, UTC) < since:
        return
    stats.files += 1
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            stats.lines += 1
            try:
                entry = json.loads(line)
            except ValueError:
                stats.unreadable += 1
                continue
            if isinstance(entry, dict):
                yield str(entry.get("ts", "")), entry


@dataclass
class Query:
    since: datetime | None = None
    until: datetime | None = None
    min_level: str | None = None
    events: list[str] = field(default_factory=list)  # glob patterns: llm.*, http.request
    equals: dict[str, str] = field(default_factory=dict)  # field -> value
    any_id: str | None = None
    text: str | None = None
    processes: list[str] = field(default_factory=list)

    def matches(self, entry: dict[str, Any]) -> bool:
        if self.since or self.until:
            at = _entry_time(entry)
            if at is None or (self.since and at < self.since) or (self.until and at >= self.until):
                return False
        if self.min_level and LEVELS.get(str(entry.get("level")), 0) < LEVELS[self.min_level]:
            return False
        if self.events and not any(fnmatch.fnmatchcase(str(entry.get("event", "")), p) for p in self.events):
            return False
        for key, value in self.equals.items():
            if str(entry.get(key, "")) != value:
                return False
        if self.any_id and not any(str(entry.get(k, "")) == self.any_id for k in ID_FIELDS):
            return False
        if self.text:
            haystack = f"{entry.get('msg', '')} {json.dumps(entry.get('error', ''))}".lower()
            if self.text.lower() not in haystack:
                return False
        return True


def search(log_dir: Path, query: Query, stats: ReadStats | None = None) -> Iterator[dict[str, Any]]:
    """Matching entries from every file, oldest first."""
    stats = stats if stats is not None else ReadStats()
    streams = [_read(path, query.since, stats) for path in log_files(log_dir, query.processes)]
    for _, entry in heapq.merge(*streams, key=lambda pair: pair[0]):
        if query.matches(entry):
            yield entry


# --- Printing ----------------------------------------------------------------------------------

_SHOWN_IDS = ("request_id", "workspace_id", "campaign_id", "contact_id", "attempt_id", "job_id")


def format_line(entry: dict[str, Any]) -> str:
    ts = str(entry.get("ts", ""))[:23].replace("T", " ")
    level = str(entry.get("level", "")).upper()
    head = f"{ts} {level:<7} {entry.get('process', '-'):<7} {entry.get('event') or entry.get('logger', '')}"
    ids = " ".join(f"{k.removesuffix('_id')}={str(entry[k])[:8]}" for k in _SHOWN_IDS if entry.get(k))
    line = f"{head}  {entry.get('msg', '')}"
    if ids:
        line += f"  [{ids}]"
    error = entry.get("error")
    if isinstance(error, dict) and error.get("type"):
        line += f"\n    {error['type']}: {error.get('message', '')}"
    return line


# --- Summary -----------------------------------------------------------------------------------


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


@dataclass
class Summary:
    entries: int = 0
    first: str | None = None
    last: str | None = None
    levels: Counter[str] = field(default_factory=Counter)
    processes: Counter[str] = field(default_factory=Counter)
    events: Counter[str] = field(default_factory=Counter)
    problems: Counter[tuple[str, str, str]] = field(default_factory=Counter)  # level, event, error
    problem_example: dict[tuple[str, str, str], str] = field(default_factory=dict)
    http_status: Counter[str] = field(default_factory=Counter)
    http_latency: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    http_errors: Counter[str] = field(default_factory=Counter)
    llm: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    jobs: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    calls: Counter[str] = field(default_factory=Counter)
    whatsapp: Counter[str] = field(default_factory=Counter)

    def add(self, e: dict[str, Any]) -> None:
        self.entries += 1
        ts = str(e.get("ts", ""))
        self.first = self.first or ts
        self.last = ts
        level = str(e.get("level", ""))
        event = str(e.get("event") or e.get("logger") or "")
        self.levels[level] += 1
        self.processes[str(e.get("process", ""))] += 1
        self.events[event] += 1
        # A refused request (4xx) shows in the status counts; a failed one (5xx) is a problem too.
        is_request = event == "http.request"
        if LEVELS.get(level, 0) >= LEVELS["warning"] and (not is_request or int(e.get("status") or 0) >= 500):
            error = e.get("error") if isinstance(e.get("error"), dict) else {}
            key = (level, event, str(error.get("type") or e.get("reason") or ""))
            self.problems[key] += 1
            self.problem_example.setdefault(key, str(e.get("msg", ""))[:160])
        if event == "http.request":
            status = int(e.get("status") or 0)
            route = f"{e.get('method', '')} {e.get('route') or e.get('path', '')}"
            self.http_status[f"{status // 100}xx"] += 1
            self.http_latency[route].append(float(e.get("duration_ms") or 0))
            if status >= 500:
                self.http_errors[route] += 1
        elif event == "llm.call":
            row = self.llm.setdefault(
                (str(e.get("purpose", "")), str(e.get("model", ""))),
                {"calls": 0, "errors": 0, "in": 0, "out": 0, "cached": 0, "cost": 0.0, "latency": []},
            )
            row["calls"] += 1
            row["errors"] += 0 if e.get("ok", True) else 1
            row["in"] += int(e.get("input_tokens") or 0)
            row["out"] += int(e.get("output_tokens") or 0)
            row["cached"] += int(e.get("cached_tokens") or 0)
            row["cost"] += float(e.get("cost_inr") or 0)
            row["latency"].append(float(e.get("latency_ms") or 0))
        elif event.startswith("job."):
            self.jobs[str(e.get("job_kind", "?"))][event.removeprefix("job.")] += 1
        elif event.startswith("call."):
            outcome = e.get("system_outcome")
            self.calls[f"{event}:{outcome}" if event == "call.result" else event] += 1
        elif event.startswith("whatsapp."):
            self.whatsapp[f"{event}:{e.get('action') or e.get('reason') or ''}".rstrip(":")] += 1

    def render(self, top: int = 15) -> str:
        out: list[str] = []
        if not self.entries:
            return "No log lines match."
        out.append(f"{self.entries} lines from {self.first} to {self.last}")
        out.append("  by level:   " + ", ".join(f"{k} {v}" for k, v in self.levels.most_common()))
        out.append("  by process: " + ", ".join(f"{k} {v}" for k, v in self.processes.most_common()))

        if self.problems:
            out.append("\nWarnings and errors (grouped):")
            for (level, event, kind), count in self.problems.most_common(top):
                example = self.problem_example[(level, event, kind)]
                out.append(f"  {count:>6}  {level:<7} {event}{f' [{kind}]' if kind else ''}  e.g. {example}")

        if self.http_latency:
            out.append(
                "\nAPI requests: " + ", ".join(f"{k} {v}" for k, v in sorted(self.http_status.items()))
            )
            out.append(f"  {'route':<58} {'count':>6} {'p50 ms':>8} {'p95 ms':>8} {'5xx':>5}")
            slowest = sorted(self.http_latency.items(), key=lambda kv: -_percentile(kv[1], 0.95))[:top]
            for route, latencies in slowest:
                out.append(
                    f"  {route[:58]:<58} {len(latencies):>6} {_percentile(latencies, 0.5):>8.0f} "
                    f"{_percentile(latencies, 0.95):>8.0f} {self.http_errors.get(route, 0):>5}"
                )

        if self.llm:
            out.append("\nModel calls:")
            out.append(
                f"  {'purpose':<22} {'model':<22} {'calls':>6} {'errors':>6} {'p50 ms':>7} {'p95 ms':>7} "
                f"{'in tok':>9} {'out tok':>8} {'cost Rs':>9}"
            )
            for (purpose, model), row in sorted(self.llm.items(), key=lambda kv: -kv[1]["cost"]):
                out.append(
                    f"  {purpose[:22]:<22} {model[:22]:<22} {row['calls']:>6} {row['errors']:>6} "
                    f"{_percentile(row['latency'], 0.5):>7.0f} {_percentile(row['latency'], 0.95):>7.0f} "
                    f"{row['in']:>9} {row['out']:>8} {row['cost']:>9.2f}"
                )

        if self.jobs:
            out.append("\nJourney jobs (ran / deferred / retry / error / dead):")
            for kind, counts in sorted(self.jobs.items()):
                out.append(
                    f"  {kind:<24} {counts['ran']:>6} {counts['deferred']:>6} {counts['retry']:>6} "
                    f"{counts['error']:>6} {counts['dead']:>6}"
                )
        if self.calls:
            out.append("\nCalls: " + ", ".join(f"{k} {v}" for k, v in self.calls.most_common()))
        if self.whatsapp:
            out.append("WhatsApp: " + ", ".join(f"{k} {v}" for k, v in self.whatsapp.most_common()))
        out.append("\nTop events: " + ", ".join(f"{k} {v}" for k, v in self.events.most_common(top)))
        return "\n".join(out)


def summarise(entries: Iterable[dict[str, Any]]) -> Summary:
    summary = Summary()
    for entry in entries:
        summary.add(entry)
    return summary


# --- The database (app_logs) -------------------------------------------------------------------

_DB_TEXT_COLUMNS = (
    "level",
    "logger",
    "event",
    "process",
    "host",
    "env",
    "version",
    "request_id",
    "error_type",
)
_DB_UUID_COLUMNS = ("workspace_id", "campaign_id", "contact_id", "attempt_id", "job_id")
_DB_SELECT = (
    "SELECT ts, level, logger, event, msg, process, host, pid, seq, env, version, request_id, workspace_id, "
    "campaign_id, contact_id, attempt_id, job_id, fields FROM app_logs"
)


def _like(pattern: str) -> str:
    escaped = pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped.replace("*", "%").replace("?", "_")


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def db_where(query: Query) -> tuple[str, list[Any]]:
    """The query as a WHERE clause over app_logs, and its parameters. Column names come only from
    the fixed lists above; every value is a parameter."""
    clauses: list[str] = []
    args: list[Any] = []

    def arg(value: Any) -> str:
        args.append(value)
        return f"${len(args)}"

    if query.since:
        clauses.append(f"ts >= {arg(query.since)}")
    if query.until:
        clauses.append(f"ts < {arg(query.until)}")
    if query.min_level:
        clauses.append(f"level_no >= {arg(LEVELS[query.min_level])}")
    if query.events:
        clauses.append("(" + " OR ".join(f"event LIKE {arg(_like(p))}" for p in query.events) + ")")
    if query.processes:
        clauses.append(f"process = ANY({arg(list(query.processes))}::text[])")
    for key, value in query.equals.items():
        parsed = _as_uuid(value) if key in _DB_UUID_COLUMNS else None
        if parsed is not None:
            clauses.append(f"{key} = {arg(parsed)}")
        elif key in _DB_TEXT_COLUMNS:
            clauses.append(f"{key} = {arg(value)}")
        else:
            clauses.append(f"fields->>{arg(key)} = {arg(value)}")
    if query.any_id:
        parsed = _as_uuid(query.any_id)
        options = [f"request_id = {arg(query.any_id)}"]
        if parsed is not None:
            ref = arg(parsed)
            options += [f"{column} = {ref}" for column in _DB_UUID_COLUMNS]
        text_ref = arg(query.any_id)
        options += [
            f"fields->>'{k}' = {text_ref}" for k in ID_FIELDS if k not in _DB_UUID_COLUMNS + ("request_id",)
        ]
        clauses.append("(" + " OR ".join(options) + ")")
    if query.text:
        ref = arg(f"%{_like(query.text)}%")
        clauses.append(f"(msg ILIKE {ref} OR fields->'error'->>'message' ILIKE {ref})")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", args


def _db_entry(row: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "ts": row["ts"].astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    }
    for key in (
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
    ):
        if row[key] is not None:
            entry[key] = row[key]
    for key in _DB_UUID_COLUMNS:
        if row[key] is not None:
            entry[key] = str(row[key])
    fields = row["fields"]
    if isinstance(fields, str):
        fields = json.loads(fields)
    for key, value in (fields or {}).items():
        entry.setdefault(key, value)
    return entry


async def search_db(dsn: str, query: Query, *, latest: int | None = None) -> list[dict[str, Any]]:
    """Matching rows, oldest first; with `latest`, only the newest that many."""
    where, args = db_where(query)
    connection = await asyncpg.connect(dsn, timeout=10)
    try:
        if latest:
            newest = f"{_DB_SELECT}{where} ORDER BY ts DESC, seq DESC LIMIT {int(latest)}"
            sql = f"SELECT * FROM ({newest}) AS t ORDER BY ts, seq"
        else:
            sql = f"{_DB_SELECT}{where} ORDER BY ts, seq"
        return [_db_entry(row) for row in await connection.fetch(sql, *args)]
    finally:
        await connection.close()


async def summarise_db(dsn: str, query: Query) -> Summary:
    """The summary of every matching row, read with a cursor so a long period does not fill memory."""
    where, args = db_where(query)
    summary = Summary()
    connection = await asyncpg.connect(dsn, timeout=10)
    try:
        async with connection.transaction(readonly=True):
            async for row in connection.cursor(f"{_DB_SELECT}{where} ORDER BY ts, seq", *args, prefetch=2000):
                summary.add(_db_entry(row))
    finally:
        await connection.close()
    return summary
