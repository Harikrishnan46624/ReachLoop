# Logs

Every process writes structured logs, with the ids of the work each line belongs to. One id is enough to answer most questions: a reference from a client's error message, a contact, a call attempt or a job. That id finds every line about it in every process.

Each line goes to three places:

| Where | For | Kept |
| --- | --- | --- |
| The `app_logs` table in the database | Searching, tracing an id, analysis in SQL. `reachloop logs` reads it | `REACHLOOP_LOG_DB_RETENTION_DAYS` (30), whole days dropped at once |
| A JSON Lines file per process, `var/logs/<process>.jsonl` | A copy that does not depend on the database, and the record of anything the database missed | `REACHLOOP_LOG_RETENTION_DAYS` (30) rolled-over files |
| The console (stdout) | Watching a process; a log platform in production | Wherever it is collected |

| Process | File | Holds |
| --- | --- | --- |
| API | `var/logs/api.jsonl` | One line per request, sign-ins, webhooks from Sarvam and Meta, the agent's tool calls during a call |
| Worker | `var/logs/worker.jsonl` | Journey jobs (call analysis, playbook steps, WhatsApp replies, assistant turns), model calls, webhook deliveries |
| Dialler | `var/logs/dialler.jsonl` | Campaign runs, calls placed or refused, stale attempts |

Each file rolls over at midnight UTC (`api.jsonl.2026-12-15`). The console shows the same records as readable text, in local time; the files and the table are always UTC.

## The `app_logs` table

One row per line (migration 0016). The columns are what searches filter on; the rest of the line is in `fields`:

| Column | Holds |
| --- | --- |
| `ts`, `seq` | When, in UTC to the microsecond, and the line's number within its process. Order by both: lines logged together can share a time |
| `level`, `level_no` | `info`, `warning`, ... and 20, 30, ... (`level_no >= 30` finds the problems) |
| `logger`, `event`, `msg` | Where it came from, what happened (see the events below), the message |
| `process`, `host`, `pid`, `env`, `version` | Which process wrote it |
| `request_id`, `workspace_id`, `campaign_id`, `contact_id`, `attempt_id`, `job_id` | The ids to trace by, indexed |
| `error_type` | The exception's type, when there was one |
| `fields` | `jsonb`: the line's own fields (`purpose`, `latency_ms`, `status`, `reason`, ...), the other ids (`run_id`, `delivery_id`, `api_key_id`, ...) and `error` with its traceback |

**How lines get there.** Each process queues its lines in memory, and a background thread writes them in batches, about once a second. A request or a job never waits for the database. If the database is down, the queue fills and lines are dropped from the table only: the file still has them. Once writing works again, a `logs.dropped` line says how many were dropped. Lines are written as the process's own database user, through the `write_app_logs()` function.

**Who can read it.** Only the schema owner (`REACHLOOP_ADMIN_DATABASE_URL`), which is what `reachloop logs` uses. The application's database user can write lines but can't read, change or delete them, so a workspace's session can never see the logs.

**Partitions.** The table is split into one partition per UTC day (`app_logs_20261216`, ...). The worker runs `maintain_app_logs()` every hour. It creates the next 7 days' partitions and drops days older than `REACHLOOP_LOG_DB_RETENTION_DAYS`; dropping a whole day is instant, where deleting row by row is slow. A line for a day without a partition lands in `app_logs_default`, which the same function prunes.

## Answering a client's question

Start with the id the client can give you, then trace it. `trace` searches the last 30 days; add `--since 90d` or `--since all` for older questions.

```powershell
cd backend
.venv\Scripts\python -m reachloop.cli logs trace <id>
```

| The client says | Find | Then |
| --- | --- | --- |
| "I got an error in the console" | The **Reference** under the error message, or the `X-Request-ID` header of the failed request | `logs trace <reference>`: the request, who made it, the route, the status and any traceback |
| "Why wasn't this student called?" | The contact's id, from the People page | `logs trace <contact id>`: each attempt (`call.dispatched`, `call.dispatch_failed`, `call.result`) and the jobs after it. The contact's journey timeline in the console shows the same story from the database |
| "The bot said something wrong on a call" | The call attempt's id, from the Calls page | `logs trace <attempt id>`: the call placed, every tool the agent used (`agent.tool`), the result and its analysis. What was said is in the transcript, in the database, never in the logs |
| "Our WhatsApp message didn't go out" | The contact's id | `logs search --contact <id> --event "whatsapp.*" --event "job.*"`: sends, retries, and jobs held while a workspace is suspended or WhatsApp is paused |
| "Our CRM didn't get the webhook" | The workspace id | `logs search --workspace <id> --event "webhook.*"`: each failed delivery attempt and its reason |
| "The console is slow" | Nothing | `logs summary --since 24h`: the slowest routes by p95; requests slower than `REACHLOOP_LOG_SLOW_REQUEST_MS` are warnings |

Logs record what each process did and how it went. The database is the record of what happened to a person, and it is kept for longer: call attempts and their outcomes, transcripts, messages, journey jobs (with their `last_error`), the audit trail, usage and cost lines. Answer from the database when you can, and use the logs for why something failed or was slow. For money, `reachloop costs` reads the usage lines; the costs in the logs are for spotting trends.

## The commands

```powershell
# Lines matching every filter, oldest first; the latest 200 unless --limit says otherwise.
.venv\Scripts\python -m reachloop.cli logs search --since 2h --level warning
.venv\Scripts\python -m reachloop.cli logs search --campaign <id> --event "call.*" --since 7d
.venv\Scripts\python -m reachloop.cli logs search --text "circuit breaker" --process worker
.venv\Scripts\python -m reachloop.cli logs search --field purpose=call_analysis --event llm.call --json

# Everything about one id: request, workspace, campaign, contact, attempt, job, run, delivery...
.venv\Scripts\python -m reachloop.cli logs trace <id> [--since 90d]

# Errors grouped by kind, API routes by latency, model calls by cost and latency, jobs, calls, WhatsApp.
.venv\Scripts\python -m reachloop.cli logs summary --since 24h [--workspace <id>]
```

`--since` and `--until` take `30m`, `2h`, `7d`, `1w`, a date (`2026-12-15`) or a time in UTC (`2026-12-15T09:30`), or `all`.

The commands read the `app_logs` table when `REACHLOOP_LOG_TO_DB` is on, and the files otherwise. `--source files` reads the files anyway, for example while the database is down. `--dir` reads another folder, such as a copy of a server's `var/logs`. With Docker Compose, the files are in the `logs` volume: `docker compose run --rm api reachloop logs summary --source files`.

## What a line holds

```json
{"ts": "2026-12-16T07:08:05.982Z", "level": "info", "logger": "reachloop.llm", "event": "llm.call",
 "msg": "llm call_analysis on sarvam-105b#1: 812 ms, 2140 in / 160 out tokens, Rs 0.0425",
 "process": "worker", "host": "app-1", "env": "prod", "version": "0.1.0", "pid": 4120,
 "workspace_id": "…", "campaign_id": "…", "contact_id": "…", "attempt_id": "…",
 "job_id": "…", "job_kind": "analyse_call", "job_attempt": 1,
 "purpose": "call_analysis", "model": "sarvam-105b", "latency_ms": 812,
 "input_tokens": 2140, "cached_tokens": 1900, "output_tokens": 160, "cost_inr": 0.0425, "ok": true}
```

| Part | Fields |
| --- | --- |
| Core, on every line | `ts` (UTC), `level`, `logger`, `event` (when the line has one), `msg`, `process`, `host`, `pid`, `seq` (the line's number in its process), `env`, `version` |
| Context: the work the line belongs to | `request_id`, `workspace_id`, `api_key_id`, `role`, `actor`, `campaign_id`, `contact_id`, `attempt_id`, `run_id`, `job_id`, `job_kind`, `delivery_id` |
| The line's own fields | Named in the event list below |
| A failure | `error`: `type`, `message`, `stack` |

The context is set once per request, job, campaign run, call attempt or webhook delivery, so a line logged deep inside the code still carries it. In the API, the workspace and key are added at sign-in, and the ids in a route's path (`/v1/campaigns/{campaign_id}`) from the start.

### Events

| Event | Process | Fields |
| --- | --- | --- |
| `http.request` | API | `method`, `route` (the template), `path`, `status`, `duration_ms`, `slow`, `user_agent`. Warning for a 4xx or a slow request, error for a 5xx (with the traceback) |
| `db.refused` | API | `code`, `status`, `reason`: the database refused a value or a write |
| `agent.tool` | API | `tool`, `ok`, `reason`: a tool the voice agent used during a call |
| `call.result` | API | `system_outcome`, `duration_s`: Sarvam's result for a call |
| `call.dispatched`, `call.dispatch_failed`, `call.recorded_only`, `call.provider_accepted` | Dialler | `reason`, `provider_attempt_id` |
| `call.over_limit`, `call.figure_check_error` | API | A call longer than its campaign's hard stop; a fault in the figure check |
| `dialler.tick`, `dialler.sweep_error`, `dialler.plan_error` | Dialler | The tick's counts; a campaign run that could not be swept or planned |
| `job.ran`, `job.deferred`, `job.retry`, `job.error`, `job.dead` | Worker | `duration_ms`, `reason`, `run_at`, `attempts`. `job.dead` means the job gave up after its last attempt |
| `llm.call`, `llm.model_skipped` | Worker, API | `purpose`, `model`, `model_attempt`, `latency_ms`, `input_tokens`, `cached_tokens`, `output_tokens`, `cost_inr`, `ok`, `reason` |
| `assistant.turn`, `assistant.fallback` | Worker | `trigger`, `action`, `sent`, `rounds`, `replaced_sentences`, `confidence`; why the rule-based answer was used |
| `knowledge.search`, `knowledge.embedding_failed`, `knowledge.rerank_failed` | All | `knowledge_set_id`, `returned`, `candidates`, `complete`, `latency_ms` |
| `whatsapp.sent`, `whatsapp.recorded` | Worker | `template` or `message_type`, `provider_message_id` |
| `whatsapp.inbound`, `whatsapp.inbound_dropped` | API | `kind`, `action`, `reason`, `status_to`, `inbound_event_id` |
| `webhook.delivery_failed`, `webhook.delivery_error` | Worker | `attempt_no`, `reason` |
| `health.not_ready`, `process.logging` | All | Readiness failures; where a process is logging |

Lines without an event (start-up messages, uvicorn's own lines) still carry the core and the context.

## Analysing them

In the database, as the schema owner (`psql` on `REACHLOOP_ADMIN_DATABASE_URL`):

```sql
-- Model cost and p95 latency per purpose, per day
SELECT date_trunc('day', ts) AS day, fields->>'purpose' AS purpose,
       count(*) AS calls, sum((fields->>'cost_inr')::numeric) AS cost_inr,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY (fields->>'latency_ms')::int) AS p95_ms,
       count(*) FILTER (WHERE fields->>'ok' = 'false') AS failed
FROM app_logs
WHERE event = 'llm.call' AND ts > now() - interval '7 days'
GROUP BY 1, 2 ORDER BY 1, 4 DESC;

-- Errors by kind this week
SELECT event, error_type, fields->>'reason' AS reason, count(*), max(ts) AS last_seen
FROM app_logs WHERE level_no >= 40 AND ts > now() - interval '7 days'
GROUP BY 1, 2, 3 ORDER BY 4 DESC;

-- Everything about one contact, in order
SELECT ts, process, event, msg FROM app_logs WHERE contact_id = '<id>' ORDER BY ts, seq;
```

The files are plain JSON Lines, so any tool reads them too. [DuckDB](https://duckdb.org) queries them directly:

```sql
-- Model cost and p95 latency per purpose, per day
SELECT date_trunc('day', ts::TIMESTAMP) AS day, purpose,
       count(*) AS calls, sum(cost_inr) AS cost_inr,
       quantile_cont(latency_ms, 0.95) AS p95_ms,
       count(*) FILTER (WHERE NOT ok) AS failed
FROM read_json_auto('backend/var/logs/*.jsonl*', union_by_name = true)
WHERE event = 'llm.call'
GROUP BY ALL ORDER BY day, cost_inr DESC;

-- Which jobs give up, and why
SELECT job_kind, reason, count(*) FROM read_json_auto('backend/var/logs/worker.jsonl*', union_by_name = true)
WHERE event = 'job.dead' GROUP BY ALL ORDER BY 3 DESC;
```

In Python, `pandas.read_json(path, lines=True)` loads one file. On a shell, `jq` filters: `jq 'select(.level == "error")' backend/var/logs/api.jsonl`.

## Settings

| Setting | Default | |
| --- | --- | --- |
| `REACHLOOP_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`, for the console and the files |
| `REACHLOOP_LOG_FORMAT` | `text` | The console only: `text` to read, `json` where a log platform collects stdout. The Docker image sets `json` |
| `REACHLOOP_LOG_TO_FILE` | `true` | Write `<LOG_DIR>/<process>.jsonl` |
| `REACHLOOP_LOG_DIR` | `var/logs` | Relative to where the process starts (`backend/` in development, `/app/var/logs` in the image) |
| `REACHLOOP_LOG_RETENTION_DAYS` | `30` | Rolled-over files kept |
| `REACHLOOP_LOG_SLOW_REQUEST_MS` | `2000` | An API request slower than this is logged as a warning |
| `REACHLOOP_LOG_TO_DB` | `true` | Write the `app_logs` table too, and read it with `reachloop logs` |
| `REACHLOOP_LOG_DB_LEVEL` | `INFO` | The lowest level written to the table |
| `REACHLOOP_LOG_DB_RETENTION_DAYS` | `30` | Days of the table kept; older days are dropped by the worker |

## In production

- **The table is the working copy.** Thirty days answers most client questions; raise `REACHLOOP_LOG_DB_RETENTION_DAYS` if you need longer. Watch its size the way you watch the rest of the database. Each day is its own partition, so a busy day's size is easy to see.
- **Collect stdout as well.** The image logs JSON to stdout. Send it to a log platform (CloudWatch, Loki, Elastic, Datadog) for longer retention and alerting, kept in the Mumbai region like the rest of the data.
- **Files are a local copy.** Mount a volume at `/app/var/logs` to keep them across redeploys (Compose does). Each process writes only its own file. Two processes of the same kind must not share a folder: if the API runs several uvicorn workers in one container, turn the files off there (`REACHLOOP_LOG_TO_FILE=false`) and rely on stdout.
- **Who can read them.** The logs hold ids, not people, but ids link to people in the database. Give access to the same operators who can read the database.

## What never goes in a log

Names, phone numbers, email addresses, what a person said or wrote, transcripts, tool arguments, API keys and tokens, query strings and client IP addresses. Those stay in the database, encrypted and audited. Log the id instead: the contact, the attempt or the message.

As a safety net, the formatter masks what slips through anyway. Phone numbers keep their last four digits (`[phone ...3210]`), so a number a client quotes can still be matched. Email addresses become `[email]`, and API keys, bearer tokens and provider keys become `[secret]`. A name can't be recognised this way, so never log one.

## Adding logs in code

- Use the module's logger (`logging.getLogger("reachloop.<area>")`), a short message, and an `event` with the fields that matter:

  ```python
  logger.warning(
      "dispatch failed for attempt %s: %s", job.attempt_id, exc,
      extra={"event": "call.dispatch_failed", "reason": str(exc)},
  )
  ```

- Name events `area.what_happened`, in the past tense or as a noun. Keep a field's name and meaning the same across events: `reason`, `duration_ms`, `latency_ms`, `ok`.
- A new background loop or unit of work opens a scope, so its lines carry its ids: `with log_context(job_id=..., workspace_id=...):`. Add an id that becomes known later with `bind(contact_id=...)`.
- Use `logger.exception(...)` inside `except`, so the traceback is kept.
- Add a new event to the table above.

The code is in `backend/src/reachloop/observability/` (`logs.py` writes, `log_query.py` reads) and `backend/src/reachloop/api/request_log.py`.
