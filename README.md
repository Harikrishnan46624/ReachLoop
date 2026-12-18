# ReachLoop

AI voice agents that call every contact on a list in the contact's own language, record an outcome for each call, and send the right follow-up on WhatsApp. ReachLoop is built for admissions teams: it turns a list of enquiries into booked campus visits, with a counsellor in the loop wherever the machine is unsure.

**Status:** Phase 2 (MVP loop) is built. Gate 2 is open. Nothing has reached a real contact yet; see [Status](#status).

**License:** [Apache 2.0](LICENSE)

---

- [What it does](#what-it-does)
- [Status](#status)
- [Architecture](#architecture)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Development](#development)
- [Deployment](#deployment)
- [API](#api)
- [Security and compliance](#security-and-compliance)
- [Repository layout](#repository-layout)
- [Documentation](#documentation)
- [Path to production](#path-to-production)
- [Contributing](#contributing)

## What it does

1. **Import contacts.** Upload CSV or Excel files of enquiries. Numbers are normalised to E.164, duplicates are removed, and minors, DND registrations and opt-outs are flagged.
2. **Ground the agent.** Upload the prospectus and fee sheet. ReachLoop drafts a fact sheet, drops any figure that is not in its source, and waits for a person to approve it. The agent states only approved facts.
3. **Publish and approve a run.** A campaign version is frozen only when it passes every compliance check, and a named person approves each run.
4. **Call.** The dialler calls inside the legal windows in English, Hindi or Malayalam. The agent discloses that it is an AI, answers from the approved knowledge, books campus visits and schedules callbacks.
5. **Analyse and follow up.** A model labels each call against a schema and checks the label against evidence rules. A confident outcome starts a playbook of WhatsApp messages and counsellor tasks; an unsure one goes to human review.
6. **Converse on WhatsApp.** Taps and typed replies are answered inside WhatsApp's service window: visits are booked, moved or cancelled, and brochures and directions are sent. Rules handle every action, and a model that works inside those rules answers typed questions.
7. **Report and bill.** Each campaign has a funnel from contacts to booked visits and a CSV export. Workspaces pay from prepaid credit, ₹5 per connected minute billed per second, and the platform records its own cost for every step.

## Status

The [technical design](DOCS/TECHNICAL%20DOC.docx) has four phases. Phases 1 and 2 are built.

| Capability | State |
| --- | --- |
| Data model, tenant isolation, contact imports, compliance checks | Built and tested |
| Knowledge ingestion, hybrid search, fact sheets with approval | Built and tested |
| Call analyser, review queue, playbook, journey worker | Built and tested |
| Billing, analytics, export, cost to serve | Built and tested |
| Voice agent, dialler and inbound line on Sarvam Voice Agents | **Built, not live.** Tested with fakes; no real call has been placed |
| WhatsApp adapter, conversations, Flows and assistant | **Built, not live.** Tested with fakes; nothing has been sent from a real number |
| Evaluation suites (analyser, retrieval, conversations, WhatsApp assistant) | Offline mode runs in CI. No live run has passed |
| Gate 1: test calls in 3 languages within the latency budget | Ready, not run |
| Gate 2: evaluations, native-speaker review, legal sign-off | Open |

The blockers are accounts and people, not code. See [Path to production](#path-to-production).

## Architecture

```mermaid
flowchart LR
    staff([Staff]) -->|rl_ key| web["Console<br/>React, nginx"]
    admin([Platform admin]) -->|rlp_ key| web
    web -->|/v1, bearer key| api["API<br/>FastAPI"]
    own(["A school's own systems<br/>CRM, ERP, warehouse"]) -->|/v1/data, scoped rld_ key| api
    api --> db[("PostgreSQL 16<br/>pgvector, row-level security")]
    worker["Journey worker"] --> db
    dialler["Dialler"] --> db
    api & worker & dialler -.->|knowledge search| redis[("Redis cache<br/>optional, fail-open")]
    dialler -->|place call| sarvam["Sarvam Voice Agents"]
    sarvam -->|tool calls, per-call token| api
    sarvam -->|call results, inbound on-start| api
    contact([Contact]) <-->|"voice: we call, or they call in"| sarvam
    contact <-->|chat| wa["WhatsApp Cloud API"]
    wa -->|signed webhooks| api
    worker -->|templates, replies| wa
    worker -->|analysis, assistant| llm["Sarvam LLMs"]
    worker -->|signed webhooks, ids only| own
    api -->|embeddings| emb["Embeddings server<br/>BGE-M3"]
```

The backend is a single Python 3.14 package, deployed as one container image that runs as three processes. All three share PostgreSQL and hold no state between requests. Redis is optional: it only caches knowledge searches, and without it every answer comes from PostgreSQL.

| Process | Entry point | Responsibility |
| --- | --- | --- |
| API | `reachloop.api.app:create_app` | The v1 REST API; the per-call agent API that the voice agent's tools call; webhooks from WhatsApp and Sarvam, including the inbound line's on-start call; the read-only data API; the platform admin API |
| Worker | `reachloop.worker` (`reachloop-worker`) | Leases jobs from `journey_jobs`: call analysis, playbook steps, WhatsApp sends, assistant turns. Also delivers signed webhooks to workspaces' own systems and prunes old data events |
| Dialler | `reachloop.dialler` (`reachloop-dialler`) | Picks due contacts for running campaigns, checks eligibility, credit and platform holds, asks Sarvam to place each call, and sweeps stale attempts |
| Console | `frontend/` | The staff single-page app, and the Platform area for platform admins, served by nginx on the same origin as the API |

Key design choices:

- The agent reaches the control plane only over HTTP, with a token scoped to one call.
- Every vendor sits behind an adapter: models behind a gateway with retries and fallbacks, messaging behind a channel interface, voices behind logical names.
- Prompts are versioned YAML, kept separate from the code.
- The database enforces the invariants as well: row-level security per workspace, and append-only grants on history.

The [architecture documents](DOCS/architecture/README.md) cover these choices in depth, and the [decisions page](DOCS/reference/decisions-and-known-gaps.md) lists the ones still to review.

## Getting started

### Prerequisites

- Docker
- Python 3.14 (3.14.7 or later)
- Node 20.19+ or 22.12+, for the console only

The commands below are for Windows PowerShell. On macOS or Linux, use `.venv/bin/<tool>` in place of `.venv\Scripts\<tool>`.

### 1. Start the database and configure

```powershell
docker compose up -d postgres          # PostgreSQL 16 with pgvector, on port 5434
copy .env.example .env                 # set REACHLOOP_PHONE_HASH_KEY and REACHLOOP_MASTER_KEY
```

Generate each of the two keys with:

```powershell
python -c "import secrets,base64;print(base64.b64encode(secrets.token_bytes(32)).decode())"
```

### 2. Install, migrate and create a workspace

```powershell
cd backend
py -3.14 -m venv .venv
.venv\Scripts\pip install -e ".[dev,agent]"   # "agent" adds the Sarvam SDK, for the agent's tools and their tests
.venv\Scripts\alembic upgrade head
.venv\Scripts\python -m reachloop.cli create-workspace --name "Greenfield Academy"
.venv\Scripts\python -m reachloop.cli top-up --workspace <id> --amount 500 --ref dev-1
```

`create-workspace` prints an owner API key. It is shown only once, so save it. Credit can be added only with the operator's `top-up` command, after payment; no API key can add credit to its own workspace.

### 3. Run the processes

Run each process in its own terminal, from `backend/`:

| Process | Command |
| --- | --- |
| API | `.venv\Scripts\uvicorn reachloop.api.app:create_app --factory --reload` |
| Worker | `.venv\Scripts\python -m reachloop.worker` |
| Dialler | `.venv\Scripts\python -m reachloop.dialler` |
| Console | `cd ..\frontend; npm install; npm run dev` (http://localhost:5173) |

Open http://127.0.0.1:8000/docs and authorise with `Bearer <key>`, or sign in to the console with the same key. To walk through a whole campaign, follow the [campaigns guide](DOCS/guides/campaigns.md).

### Safe by default

Every process starts safely with no vendor settings:

| Missing setting | Behaviour |
| --- | --- |
| `REACHLOOP_SARVAM_API_KEY` | Each call analysis falls back to human review after its retries |
| The six `REACHLOOP_SARVAM_*` calling settings | The dialler records its jobs and places no call |
| `REACHLOOP_WHATSAPP_MODE=recording` (the default) | The worker records messages instead of sending them |

### Upgrading an older development database

Before migration 0012, call transcripts were kept as files under `REACHLOOP_OBJECT_DIR`. They are now rows in `call_transcripts`, encrypted with the workspace key. Copy old files in once; add `--dry-run` to count them first. The files are left in place.

```powershell
.venv\Scripts\python -m reachloop.cli import-transcripts
```

## Configuration

All settings are environment variables with the `REACHLOOP_` prefix. [`.env.example`](.env.example) documents every one of them, with its default.

**How settings load.** The environment comes first. After it comes `.env` at the repository root or in `backend/`; where both files set a value, the one in `backend/` wins.

| Area | Key settings | Turns on |
| --- | --- | --- |
| Core (required) | `ENV`, `DATABASE_URL`, `ADMIN_DATABASE_URL`, `PHONE_HASH_KEY`, `MASTER_KEY` | Everything |
| Models | `SARVAM_API_KEY`, `*_PROMPT_VERSION` | Call analysis, fact sheets, the assistant, the live evaluations |
| Knowledge | `EMBEDDING_PROVIDER`, `EMBEDDING_BASE_URL`, `RERANKER_URL` | Real retrieval. `hashing` is a development stand-in and is refused in production |
| Calls | `SARVAM_AGENTS_API_KEY`, `SARVAM_ORG_ID`, `SARVAM_WORKSPACE_ID`, `SARVAM_APP_ID`, `SARVAM_APP_VERSION`, `SARVAM_CONNECTION_ID`, `PLATFORM_CALLER_*`, `PUBLIC_API_URL` | Real outbound calls; [setup](DOCS/guides/voice-calls.md#set-up-the-agent-app) |
| Inbound | `SARVAM_INBOUND_KEY` | Answering calls to the platform's number |
| WhatsApp | `WHATSAPP_MODE=cloud_api`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_APP_SECRET`, `WHATSAPP_VERIFY_TOKEN` | Real sends and webhooks; [guide](DOCS/guides/whatsapp.md) |
| Limits | `MAX_REQUEST_BYTES`, `RATE_LIMIT_PER_MINUTE`, `RATE_LIMIT_BURST`, `MIN_CREDIT_BALANCE_INR` | Request size and rate limits, the credit floor for calling |

The current prompt versions are `voice_agent` 1.3.0, `voice_agent_inbound` 1.2.0, `whatsapp_assistant` 1.2.0, and `call_analyser` and `fact_sheet` 1.0.0, all under `backend/src/reachloop/prompts/`.

## Development

### Tests and checks

```powershell
cd backend
.venv\Scripts\pytest                   # unit and integration tests
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
.venv\Scripts\alembic check            # the migrations match the models
```

- **Unit tests** need nothing.
- **Integration tests** run against the `reachloop_test` database in the Compose service, and skip if it is down. They check that the database itself enforces workspace isolation and append-only history. They also drive whole flows over HTTP:
  - import through to publish;
  - the post-call loop;
  - run approval and the dialler;
  - every agent tool;
  - billing and export;
  - stale attempts;
  - WhatsApp webhooks, conversations and Flows;
  - knowledge approval and search;
  - the WhatsApp assistant;
  - cross-workspace isolation.

For the console's checks, see [frontend/README.md](frontend/README.md).

### Evaluations

Changes to prompts, models, templates and retrieval are gated by four evaluation suites. Their offline modes run in CI. Their live modes spend model credit and run by hand, on every such change. The [evaluations guide](DOCS/guides/evaluations.md) lists the gates and the commands.

### Continuous integration

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs on every push to `main` and `dev` and on every pull request.

- **Backend:** lint and format checks, the migration check, an import check of the agent's tools, every test and the offline evaluations.
- **Console:** formatting, types, lint and tests, then a production build.

## Deployment

`backend/Dockerfile` builds one image for the API, the worker and the dialler; build it from the repository root. `frontend/Dockerfile` builds the console. In that image, nginx:

- forwards `/v1` to the API on the same origin;
- compresses responses;
- sends a strict Content-Security-Policy and the other security headers (`frontend/nginx/security-headers.conf`).

To run the whole stack from the images:

```powershell
docker compose --profile stack up -d --build    # console on http://127.0.0.1:8080, API on :8000
```

This migrates the database first, then starts the API, the worker, the dialler and the console, with settings from `.env`.

> [!WARNING]
> The worker and the dialler act on whatever is in the database. Against a database with running campaigns and real numbers, they send messages and place calls. To look around safely, start only `api web`.

| Operational contract | Value |
| --- | --- |
| Liveness probe | `GET /healthz`: answers while the process is up |
| Readiness probe | `GET /readyz`: answers only while the database responds within 2 seconds |
| Request body limit | `REACHLOOP_MAX_REQUEST_BYTES` (21 MB), enforced before the body is read |
| Rate limit | `REACHLOOP_RATE_LIMIT_PER_MINUTE` (600) per API key, agent token or address, with bursts of 60. Counted per process, so put a gateway limit in front and set `FORWARDED_ALLOW_IPS`. Webhooks and health checks are exempt |
| Production guard | The processes and the images refuse `REACHLOOP_ENV=prod` until KMS key wrapping and Mumbai-region object storage exist |

Production topology, release, migration and rollback procedures, disaster recovery and runbooks are in [03 Implementation and deployment](DOCS/architecture/03-implementation-and-deployment.md).

## API

Interactive OpenAPI documentation is served at `/docs`. Routes authenticate in one of five ways:

- **Workspace routes** take `Authorization: Bearer <workspace key>` (`rl_`), and the key's role decides what each one may do.
- **Data routes** take a read-only data key (`rld_`), and the key's scopes decide what it may read.
- **Platform routes** take a platform admin's key (`rlp_`).
- **Agent routes** take the per-call token.
- **Webhooks** are authenticated by the provider's signature, the call's token or the inbound key.

| Area | Routes |
| --- | --- |
| Campaigns | `/v1/templates`, `/v1/campaigns`, `/draft`, `/versions/{n}`, `/versions/{n}/publish`, `/eligibility` |
| Contacts | `/v1/contact-imports`, `/commit`, `/v1/campaigns/{id}/contact-imports`, `/v1/contacts`, `/v1/opt-outs` |
| Running | `/v1/campaigns/{id}/runs`, `/runs/current/{pause,resume,stop}`, `/v1/credits` |
| Knowledge | `/v1/knowledge-sets`, `/documents`, `/fact-sheet/generate`, `/fact-sheet`, `/approve`, `/revise`, `/search` |
| Visits | `/v1/visit-slots`, `/v1/visit-bookings` |
| Results | `/v1/calls`, `/v1/calls/{id}`, `/transcript` (audited), `/v1/review-queue`, `/v1/outcomes/{id}/review`, `/v1/tasks` |
| Conversations | `/v1/contacts/{id}/conversation` (audited), `PUT /v1/contacts/{id}/assistant` |
| Reporting | `/v1/campaigns/{id}/analytics`, `/export.csv` (audited) |
| Workspace | `/v1/workspace`, `/v1/caller-ids`, `/v1/platform-caller-id`, `/v1/whatsapp-number`, `/v1/whatsapp-account`, `/v1/whatsapp-templates`, `/sync`, `/v1/whatsapp-library`, `/v1/whatsapp-profile` |
| Phone | `/v1/inbound-line`. Development only: `/v1/test-calls`, `/v1/campaigns/{id}/test-calls` |
| Data sharing (workspace key) | `/v1/data-keys`, `/v1/webhook-endpoints` |
| Data API (data key) | `/v1/data/contacts`, `/enrolments`, `/calls`, `/calls/{id}/transcript`, `/messages`, `/visits`, `/events`; [guide](DOCS/guides/data-api.md) |
| Platform (platform key) | `/v1/platform/overview`, `/workspaces`, `/controls`, `/health`, `/admins`, `/audit`; [guide](DOCS/guides/platform-admin.md) |
| Agent (per-call token) | `/v1/agent/tools/{name}`; `/v1/agent/attempts/{id}/context`, `/tools/{name}`, `/result` |
| Webhooks | `/v1/webhooks/whatsapp`; `/v1/webhooks/sarvam/calls`; `/v1/webhooks/sarvam/inbound/start` (inbound key); `/v1/webhooks/sarvam/inbound` |
| Health | `/healthz`, `/readyz` |

### Operator CLI

`python -m reachloop.cli <command>` runs as the schema owner.

| Command | Purpose |
| --- | --- |
| `create-workspace`, `create-api-key` | Create a workspace and its owner key; issue more keys |
| `top-up` | Add prepaid credit after payment |
| `test-call` | Ring a team phone with a campaign's draft (development only) |
| `import-transcripts` | Move file-based transcripts into the database |
| `set-dnd` | Record a number's DND categories (development only) |
| `whatsapp library`, `submit-templates`, `publish-flows` | Manage the platform's WhatsApp templates and Flows |
| `costs summary`, `journey`, `export` | [Cost to serve](DOCS/guides/cost-to-serve.md) reports |
| `logs search`, `trace`, `summary` | Search the [logs](DOCS/guides/logging.md), follow one id, summarise errors, latency and model cost |

## Security and compliance

The system is designed so that a rule is enforced in code or in the database, never by convention alone.

- **Tenant isolation.** Every table has row-level security, and foreign keys are composite `(workspace_id, id)` keys.
- **Encryption.** Phone numbers, transcripts, uploads, conversation history and webhook bodies are encrypted before storage, and workspace data uses per-workspace data keys. Phone lookups use a keyed hash.
- **Least privilege.** The application connects as a restricted role. That role cannot change published versions, audit events, tool logs or the credit ledger, and it cannot delete opt-outs.
- **Agent containment.** The voice agent holds no database credentials. Its token reaches one call, and every tool argument is validated against a strict schema.
- **Human approval.** A person approves fact sheets, campaign runs and low-confidence outcomes. Every run approval, transcript read and export is audited.
- **Calling rules (India).**
  - Calls start only between 09:00 and 21:00 IST.
  - Contact is limited to 7 days after an enquiry, unless there is explicit consent.
  - DND is checked for promotional campaigns.
  - Promotional campaigns need a declared 140-series number, and service campaigns a declared 1600-series one.
  - Every call opens with the AI disclosure and the recording notice, spoken verbatim.
- **Grounding.** The agent and the WhatsApp assistant state only approved facts, and every figure is checked against its source.

[Rule enforcement](DOCS/reference/rule-enforcement.md) maps every rule to the code that enforces it. Report suspected vulnerabilities privately to the maintainers, not in a public issue.

## Repository layout

```
.github/workflows/ci.yml    Lint, migrations, tests and offline evaluations
docker-compose.yml          PostgreSQL with pgvector; the full stack under the "stack" profile
infra/postgres/init.sql     The restricted application role and the test database
DOCS/                       Architecture, guides, reference, original product and technical design
frontend/                   The staff console (React, TypeScript, Vite), served by nginx
backend/
  migrations/               Alembic revisions 0001–0015
  evals/                    Datasets and gates: call_analysis, retrieval, conversations, whatsapp_assistant
  tests/                    unit/ (no dependencies) and integration/ (PostgreSQL)
  src/reachloop/
    domain/                 Pure rules with no I/O: compliance, campaigns, calls, imports, follow-ups, grounding
    services/               Use cases: imports, campaigns, runs, the dialler, calls, journeys, knowledge, WhatsApp, billing
    api/                    FastAPI app: v1 routes, the agent API, webhooks, limits
    agent/                  Tool schemas, behaviour and grounding, the Sarvam tools, the voice map
    analysis/               The call analyser
    knowledge/              Parsing, chunking, embeddings, hybrid search, fact sheets
    channels/               WhatsApp Cloud API, the recording stand-in, Sarvam Voice Agents; library/ templates and Flows
    llm/                    Model registry (models.yaml), providers, gateway with retries and fallbacks
    prompts/                Versioned prompts as YAML, one folder per prompt
    costs/                  The vendor rate card
    security/               Per-workspace keys, field encryption, hashing, per-call agent tokens
    db/                     SQLAlchemy models and workspace-scoped sessions
    evals/                  Evaluation runners
    cli.py worker.py dialler.py
```

## Documentation

| Document | Covers |
| --- | --- |
| [Architecture](DOCS/architecture/README.md) | System architecture, 19 workflow diagrams, the one-page system and contact-journey diagrams, deployment and runbooks, the overview deck |
| [Campaigns](DOCS/guides/campaigns.md) | A campaign end to end, own numbers or the platform's, analysis and the playbook |
| [Voice calls](DOCS/guides/voice-calls.md) | Sarvam agent app setup, test calls, incoming calls, the agent's tools, results and billing |
| [WhatsApp](DOCS/guides/whatsapp.md) | Routing, templates, conversations, Flows and the assistant |
| [Evaluations](DOCS/guides/evaluations.md) | Suites, gates and how to run them |
| [Cost to serve](DOCS/guides/cost-to-serve.md) | Usage lines, price lists, cost reports |
| [Data API and webhooks](DOCS/guides/data-api.md) | Scoped data keys, the change feed and signed webhooks for a workspace's own systems |
| [Caching](DOCS/guides/caching.md) | The prompt cache and the shared, fail-open Redis knowledge-search cache |
| [Platform admin](DOCS/guides/platform-admin.md) | Platform keys, suspending workspaces, credit, support access, platform-wide pauses and health |
| [Logs](DOCS/guides/logging.md) | Structured logs in the `app_logs` table and JSON files, tracing a client's question by one id, summaries and analysis |
| [Rule enforcement](DOCS/reference/rule-enforcement.md) | Every rule and where it is enforced |
| [Decisions and known gaps](DOCS/reference/decisions-and-known-gaps.md) | Decisions to review, and the gaps before real traffic |
| [Gate 2 reviews](DOCS/reviews/README.md) | The WhatsApp number check, the native-speaker review pack and the legal review brief |
| [Console](frontend/README.md) | Running and building the web console |

## Path to production

### Gate 2: what is still needed

These steps need accounts or people, not code.

1. **A working Sarvam API key.** Run the live evaluations, review the analyser's mistakes, and write its baseline ([guide](DOCS/guides/evaluations.md)).
2. **The Sarvam agent app and a declared calling number.**
   - Set up the app on Sarvam Voice Agents ([setup](DOCS/guides/voice-calls.md#set-up-the-agent-app)).
   - The number bought so far, +91 80642 71393, is an 080 landline. It may call under the series waiver, but it needs its real DLT declaration reference.
   - Then run the Gate 1 test calls in English, Hindi and Malayalam, measuring turn latency against the 900 ms p50 target.
3. **The platform's WhatsApp Business number.** It needs a system-user token and the follow-up templates approved.
   - `reachloop whatsapp check` reports what is still missing, and prints `READY` when nothing is.
   - Its first run, on 16 December 2026, found the token in order: a system user's, never expiring. Two things were missing. The number configured is Meta's +1 555 test number, and the `visit_feedback` and `admissions_open` templates were never submitted.
4. **Native-speaker review** of every Hindi and Malayalam text:
   - the Admissions template's opening lines;
   - `domain/replies.py`;
   - `agent/behaviour.py`;
   - the conversation scenarios and the analyser cases;
   - the voices in `agent/voices.yaml`, heard on narrowband calls.

   `reachloop language-review export` writes the reviewers' workbook and 8 kHz voice samples. `language-review check` says what is still open.
5. **Legal review.** It covers the AI disclosure wording, the calling-number series waiver, and whether a "call me back" reply on WhatsApp counts as consent for a call after the 7-day enquiry window. Send counsel the [legal review brief](DOCS/reviews/legal-review-brief.md).

How to run steps 3 to 5, and how to tell when each is done: [Gate 2 reviews](DOCS/reviews/README.md).

### Engineering work after Gate 2

1. Replace the local DND table with the operator's scrub and a daily re-scrub job.
2. Add KMS key wrapping and Mumbai-region object storage. These lift the production guard.
3. Run an embeddings server with BGE-M3, and pass the live retrieval gate.
4. Phase 3 pilots: grow the evaluation sets from reviewed pilot calls.

The full list is in [Decisions and known gaps](DOCS/reference/decisions-and-known-gaps.md).

## Contributing

- **Branches.** Work on a branch from `dev` and open a pull request; `main` takes releases. CI must pass.
- **Schema changes.** Add an Alembic revision, and make sure `alembic check` reports no drift.
- **Prompts and models.** Never edit a published prompt version. Add a new version file, run the live evaluations, and change the default in `config.py` only when the gates pass. Model changes go through `llm/models.yaml` in the same way.
- **Documentation.** Update the page that describes a behaviour in the same pull request as the code change.
- **Secrets.** Never commit `.env` or any key. CI uses throwaway values.
