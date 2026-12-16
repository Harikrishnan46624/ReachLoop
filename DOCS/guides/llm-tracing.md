# Language-model traces (Langfuse)

Every request the backend makes to a language model is traced in Langfuse: which step asked, which model answered, how many tokens it took, what it cost, how long it took, and whether it failed or fell back. Logs ([Logs](logging.md)) answer "what happened to this job"; traces answer "what did the model do, and what did it cost".

Langfuse can be Langfuse Cloud or self-hosted. Development uses the REACHLOOP project on Langfuse Cloud (US region, `https://us.cloud.langfuse.com`); `infra/langfuse` runs a self-hosted copy with Docker Compose for anyone who needs traces to stay on their machine or in India.

## Turning it on and off

Two switches, both needed for traces to be sent:

| Switch | Where | Effect |
| --- | --- | --- |
| `REACHLOOP_LANGFUSE_ENABLED` | `.env` (with the base URL and both keys) | `false`: no process starts tracing, whatever the admin page says. Needs a restart |
| Language-model tracing | Console, Platform > Controls & health (`PUT /v1/platform/tracing`) | Off: every process stops sending new traces; on: they start again. No restart. The API follows at once, the worker and dialler within 30 seconds. Logged as `tracing_changed` in the platform log |

The admin page shows **On**, **Off** (switched off there), or **Not available** (off or not set up in `.env`, so there is no button). The admin switch is stored in `platform_controls.llm_tracing` (migration 0017) and read through `platform_tracing_on()`.

The keys can be given under ReachLoop's names (`REACHLOOP_LANGFUSE_BASE_URL`, `REACHLOOP_LANGFUSE_PUBLIC_KEY`, `REACHLOOP_LANGFUSE_SECRET_KEY`) or Langfuse's own (`LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`), as Langfuse's setup page shows them. ReachLoop's names win when both are set.

Langfuse Cloud keeps traces outside India. Leave `REACHLOOP_LANGFUSE_CAPTURE_CONTENT=false` there: traces then hold ids, tokens, cost and status, never what people said.

## Running Langfuse yourself (optional)

```bash
python infra/langfuse/make_env.py                       # once: secrets, project keys, first user
docker compose -f infra/langfuse/docker-compose.yml up -d
```

`make_env.py` writes `infra/langfuse/.env` (never commit it) and prints three lines for the repository's `.env`:

```bash
REACHLOOP_LANGFUSE_BASE_URL=http://localhost:3000
REACHLOOP_LANGFUSE_PUBLIC_KEY=pk-lf-...
REACHLOOP_LANGFUSE_SECRET_KEY=sk-lf-...
```

The first start takes two to three minutes. When `http://localhost:3000/api/public/health` answers `OK`, sign in at http://localhost:3000 as `admin@reachloop.local`. The password is `LANGFUSE_INIT_USER_PASSWORD` in `infra/langfuse/.env`. Sign-up is off, so an admin adds anyone else.

Restart the API, worker and dialler; each logs `tracing language-model work to ...` when it starts. Without the three settings, tracing is off and costs nothing.

The stack runs six containers (web, worker, Postgres, ClickHouse, Redis and MinIO) in about 2 GB of memory when idle. Only the UI (3000) and MinIO (9090) are on the host, both on 127.0.0.1, so it never clashes with ReachLoop's own Postgres (5434) or Redis (6380). `docker compose -f infra/langfuse/docker-compose.yml down` stops it; add `-v` to delete its data.

## What a trace holds

One trace per unit of work. The contact's id is the trace's user and session, so the **Sessions** view shows one person's call analyses and WhatsApp turns in order.

| Trace (root) | Steps inside | Tags |
| --- | --- | --- |
| `analyse-call` (chain): a finished call labelled | `route-call-analysis` → `generate-call-analysis`, one per request, repair rounds included | `call-analysis` |
| `handle-assistant-turn` (agent): one WhatsApp turn, after a message or a call | `retrieve-knowledge` (retriever), `ask-assistant` → `route-whatsapp-assistant` → `generate-whatsapp-assistant` | `whatsapp-assistant`, `trigger:message` or `trigger:call` |
| `extract-fact-sheet` (chain): a knowledge set's facts drafted | `route-fact-sheet` → `generate-fact-sheet`, one per batch of passages | `fact-sheet` |

- A **generation** carries the model, its parameters, token usage (fresh input, cached input and output, each counted once), the cost and the latency. Failures are level `ERROR`, with the provider's code (`http_503`, `timeout`, `invalid_json`) as the status message. A model skipped because its provider is not configured, or because its circuit breaker is open, is a `skip-model` event.
- **Cost** is shown in US dollars, converted at `REACHLOOP_LANGFUSE_INR_PER_USD` (88 by default, approximate). The exact rupee figure is in each step's `cost_inr` metadata and, as before, in the usage rows that billing reads.
- **Metadata** holds ids only: `workspace_id`, `campaign_id`, `contact_id`, `job_id`, `call_attempt_id`, `knowledge_set_id`. It also holds the prompt (`call_analyser@1.0.0`) and its SHA-256, and the model registry version. The prompt reference is also the step's `version`, so **filter by version** to compare two prompt versions.
- The **environment** is `REACHLOOP_ENV` (`dev`, `test`, `prod`), and the **release** is the backend's version.

Names are stable and used by filters, dashboards and evaluators. Change one only on purpose.

## What people said: off by default

With `REACHLOOP_LANGFUSE_CAPTURE_CONTENT=false` (the default), a trace has no prompts, replies, transcripts or search queries. Root outputs are codes and counts: the call's status and outcome label, the assistant's action, and whether a reply was sent. The same rule applies to logs: names, numbers and what people said belong in the database, under its encryption and access rules.

Set it to `true` only where Langfuse is cleared to hold that text, for example self-hosted in India with access limited to the team. Then:

- generations carry the full prompt as role-labelled messages and the model's JSON reply;
- `analyse-call` carries the transcript, and `handle-assistant-turn` the person's new messages (or how the call went) with the reply that was sent;
- `retrieve-knowledge` carries the query and the passages found.

Whichever way it is set, phone numbers, email addresses and keys in inputs, outputs and status messages are masked before they leave the process (`logs.redact`). Masking is a safety net, not a licence: it does not catch names.

All workspaces share one Langfuse project, told apart by `workspace_id`. Langfuse is for the platform team, never for a client.

## For developers

`reachloop.observability.tracing` is the only module that talks to Langfuse:

```python
from reachloop.observability import tracing

with tracing.trace_attributes(user_id=contact_id, session_id=contact_id, tags=["call-analysis"],
                              metadata={"workspace_id": workspace_id}):
    with tracing.observe("analyse-call", as_type="chain",
                         input=tracing.content({"transcript": text})) as step:
        ...
        step.update(output={"status": "valid"}, metadata={"rounds": 1})
```

- `observe()` opens a step; steps opened inside it nest under it. An exception leaving it marks it `ERROR` and is raised on unchanged.
- `trace_attributes()` goes around the root step and takes ids only.
- Wrap anything a person said, or a model wrote, in `tracing.content(...)`. It returns `None` unless content capture is on.
- Every function is a no-op when tracing is off, so tests need no Langfuse. `tests/unit/test_tracing.py` reads what would be sent from an in-memory exporter.

Langfuse prompt management is not used: prompts stay version-controlled in `backend/src/reachloop/prompts/`, and the prompt reference on each step ties a trace to its file.

## Production

- Run the pinned release (`LANGFUSE_IMAGE_TAG`, 4.99.0 today) on Kubernetes (Helm) or VMs in `ap-south-1`. Use managed Postgres, ClickHouse, Redis and S3 rather than the compose file, which has no backups or high availability.
- Serve it over HTTPS behind SSO, and keep sign-up off.
- Give each environment its own project keys, so dev and test traces never mix with production.
- Decide `REACHLOOP_LANGFUSE_CAPTURE_CONTENT` with the DPDP review, not per developer.
- If volume grows, lower `REACHLOOP_LANGFUSE_SAMPLE_RATE`. It drops whole traces, never single steps.
