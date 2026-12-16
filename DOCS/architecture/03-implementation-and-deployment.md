# ReachLoop implementation and deployment

| | |
| --- | --- |
| Status | Development and CI are built. The production topology, pipeline stages and runbooks marked **Planned** are proposals for review |
| Last reviewed | 16 December 2026 |
| Audience | Engineers shipping and operating ReachLoop; reviewers of the launch plan |
| Companion documents | [System architecture](01-system-architecture.md) · [Workflows and flowcharts](02-workflows.md) |

## Contents

1. [Environments](#1-environments)
2. [Local development](#2-local-development)
3. [Target production topology](#3-target-production-topology)
4. [Configuration and secrets](#4-configuration-and-secrets)
5. [Build, test and release pipeline](#5-build-test-and-release-pipeline)
6. [Database migrations](#6-database-migrations)
7. [Rolling out each process](#7-rolling-out-each-process)
8. [Backup and disaster recovery](#8-backup-and-disaster-recovery)
9. [Delivery plan and gates](#9-delivery-plan-and-gates)
10. [Production readiness checklist](#10-production-readiness-checklist)
11. [Runbooks](#11-runbooks)
12. [Unit economics](#12-unit-economics)

---

## 1. Environments

| Environment | Purpose | Data | Vendors | Status |
| --- | --- | --- | --- | --- |
| Local | Development | Synthetic and demo workspaces | Recording stand-ins by default; real keys optional | Built |
| CI | Every push and pull request | Throwaway database per run | None: offline evaluations only | Built (backend) |
| Staging | Pre-release checks, Gate 1 test calls, live evaluations | Synthetic contacts, staff phones | Sarvam test app version; WhatsApp test number | **Planned** |
| Production | Pilots and customers | Real personal data, Mumbai region only | Production Sarvam app, declared numbers, approved templates | **Planned**; `REACHLOOP_ENV=prod` refuses to start until KMS and object storage adapters exist |

## 2. Local development

```mermaid
flowchart LR
    dev["Developer machine"]
    subgraph compose["Docker Compose"]
        pg[("pgvector/pgvector:pg16<br/>port 5434<br/>roles from init.sql")]
        redis[("redis:7.4-alpine<br/>127.0.0.1:6380<br/>cache only")]
    end
    subgraph venv["backend/.venv, Python 3.12"]
        api["uvicorn reachloop.api.app:create_app"]
        worker["python -m reachloop.worker"]
        dialler["python -m reachloop.dialler"]
    end
    web["frontend: npm run dev<br/>Vite proxies /v1 to the API"]
    dev --> web --> api
    api --> pg
    worker --> pg
    dialler --> pg
    api -.-> redis
    worker -.-> redis
    dialler -.-> redis
```

```powershell
docker compose up -d postgres redis
copy .env.example .env                  # set REACHLOOP_PHONE_HASH_KEY and REACHLOOP_MASTER_KEY
cd backend
py -3.12 -m venv .venv
.venv\Scripts\pip install -e ".[dev,agent]"
.venv\Scripts\alembic upgrade head
.venv\Scripts\python -m reachloop.cli create-workspace --name "Greenfield Academy"
.venv\Scripts\python -m reachloop.cli top-up --workspace <id> --amount 500 --ref dev-1
```

Every process runs safely with no vendor settings: analyses fall back to human review, WhatsApp records instead of sending (`REACHLOOP_WHATSAPP_MODE=recording`), and the dialler records its jobs without placing calls.

## 3. Target production topology

All personal data stays in the Mumbai region. The design is cloud-neutral; the table after the diagram maps each component to AWS and Google Cloud equivalents. **Planned.**

```mermaid
flowchart TB
    users["Staff and platform admin<br/>browsers"] --> cdn["CDN<br/>static web console"]
    users --> waf["Load balancer + WAF<br/>TLS 1.2+, rate limits"]
    sarvam["Sarvam Voice Agents"] --> waf
    meta["WhatsApp Cloud API"] --> waf
    schools["Schools' own systems<br/>CRM, ERP, warehouse"] -->|"/v1/data, rld_ key"| waf

    subgraph region["Mumbai region, 2 availability zones"]
        subgraph k8s["Container platform, private subnets"]
            api["API<br/>3+ replicas, HPA on CPU and p95"]
            worker["Journey worker<br/>2+ replicas, scaled on job lag"]
            dialler["Dialler<br/>active + standby,<br/>Postgres advisory lock"]
            migrate["Migration job<br/>schema-owner role"]
            otel["OpenTelemetry collector<br/>redacts phones and names"]
            emb["Embeddings server<br/>BGE-M3, GPU node pool"]
        end
        pg[("Managed PostgreSQL 16 + pgvector<br/>multi-AZ primary, PITR,<br/>read replica for analytics")]
        obj[("Object storage<br/>encrypted, lifecycle rules")]
        cache[("Managed Redis or Valkey<br/>TLS + password, no persistence,<br/>cache only, fail-open")]
        kms["KMS<br/>wraps workspace data keys"]
        sec["Secrets manager"]
    end

    obs["Tracing, metrics, logs<br/>+ LLM traces"]
    sarvamApi["Sarvam model API"]

    waf --> api
    api --> pg
    worker --> pg
    dialler --> pg
    migrate --> pg
    api -.-> cache
    worker -.-> cache
    dialler -.-> cache
    api --> obj
    api --> kms
    worker --> kms
    api --> emb
    worker --> emb
    api -.-> sec
    worker -.-> sec
    dialler -.-> sec
    api --> otel
    worker --> otel
    dialler --> otel
    otel --> obs
    dialler -->|"egress via NAT,<br/>fixed IPs"| sarvam
    worker -->|"egress via NAT"| meta
    worker -->|"signed webhooks via NAT,<br/>public HTTPS only"| schools
    worker --> sarvamApi
    api --> sarvamApi
```

| Component | AWS (ap-south-1) | Google Cloud (asia-south1) | Notes |
| --- | --- | --- | --- |
| Container platform | EKS or ECS on Fargate | GKE Autopilot or Cloud Run | One image, three entry points |
| PostgreSQL | RDS for PostgreSQL 16, Multi-AZ | Cloud SQL for PostgreSQL 16, HA | pgvector extension supported on both |
| Object storage | S3 with SSE-KMS | Cloud Storage with CMEK | Retention via lifecycle rules |
| Cache | ElastiCache for Valkey or Redis, in-transit encryption and AUTH | Memorystore for Redis or Valkey, in-transit encryption and AUTH | Optional; see the [caching guide](../guides/caching.md) |
| Key management | KMS | Cloud KMS | Implements `KeyWrapper` |
| Secrets | Secrets Manager | Secret Manager | Mounted as environment at start |
| Edge | CloudFront, ALB, AWS WAF | Cloud CDN, Cloud Load Balancing, Cloud Armor | |
| Embeddings | GPU node group running Text Embeddings Inference | GPU node pool running Text Embeddings Inference | OpenAI-compatible endpoint |
| Observability | CloudWatch or Grafana stack; Langfuse self-hosted | Cloud Operations or Grafana stack; Langfuse self-hosted | OpenTelemetry in both |

### Network and access

- Only the load balancer is public. Workloads and the database run in private subnets; egress goes through NAT with fixed IPs.
- Public paths that need no staff authentication: `/v1/webhooks/whatsapp` (HMAC-signed); `/v1/webhooks/sarvam/calls`, `/v1/webhooks/sarvam/inbound` and `/v1/agent/attempts/{id}/...` (per-attempt token); `/v1/webhooks/sarvam/inbound/start` (the inbound key). Rate-limit them at the WAF.
- `/v1/data/*` is public for schools' servers, with scoped `rld_` keys and optional IP allowlists. Set `FORWARDED_ALLOW_IPS` to the load balancer's addresses, or every request appears to come from the balancer and allowlists and rate limits cannot tell clients apart.
- Outbound webhooks to schools leave through NAT. Every resolved address is checked at each delivery and the request is pinned to it, so a receiver URL cannot reach the private subnets or the metadata service.
- `/v1/platform/*` takes only platform keys (`rlp_`). Hold them to the operations team's IP ranges.
- The API, worker and dialler connect as `reachloop_app` (RLS enforced, no `DELETE` on append-only tables). Only the migration job and the operator CLI use the schema owner.
- Staff access to production data goes through the API's audited routes, never through direct database sessions.

## 4. Configuration and secrets

Settings come from the environment first, then `.env` (development only). An empty value means unset.

| Group | Settings | Secret | Notes |
| --- | --- | --- | --- |
| Core | `REACHLOOP_ENV`, `DATABASE_URL`, `ADMIN_DATABASE_URL` | URLs contain passwords | Admin URL only for the migration job and CLI |
| Keys | `PHONE_HASH_KEY`, `MASTER_KEY`, `AGENT_TOKEN_KEY` | Yes | `PHONE_HASH_KEY` can never change without re-hashing; `MASTER_KEY` is replaced by KMS in production |
| Models | `SARVAM_API_KEY`, `*_PROMPT_VERSION` | Key | Prompt versions change only after evaluations pass |
| Knowledge | `EMBEDDING_PROVIDER`, `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, `RERANKER_URL` | API key | `hashing` is refused in production |
| Cache | `REDIS_URL`, `REDIS_TIMEOUT_MS`, `REDIS_MAX_CONNECTIONS`, `KNOWLEDGE_CACHE_TTL_SECONDS` | URL holds a password | Optional; production refuses a URL without TLS (`rediss://`) and a password |
| Calls | `SARVAM_AGENTS_API_KEY`, `SARVAM_ORG_ID`, `_WORKSPACE_ID`, `_APP_ID`, `_APP_VERSION`, `_CONNECTION_ID`, `PLATFORM_CALLER_NUMBER`, `PLATFORM_CALLER_DECLARATION_REF`, `PLATFORM_CALLER_ANY_SERIES`, `PUBLIC_API_URL` | Key | All six Sarvam ids set, or no calls are placed |
| Inbound and test calls | `SARVAM_INBOUND_KEY`, `TEST_CALL_NUMBERS` | Inbound key | No inbound key: every incoming call is refused. Test-call numbers are refused in production |
| Data sharing | `DATA_KEY_MAX_DAYS`, `MAX_DATA_KEYS`, `MAX_WEBHOOK_ENDPOINTS`, `DATA_EVENT_RETENTION_DAYS`, `WEBHOOK_TIMEOUT_SECONDS`, `WEBHOOK_DISABLE_AFTER_FAILURES`, `WEBHOOK_ALLOW_PRIVATE_URLS` | No | Private webhook URLs are refused in production |
| Dialling | `DIAL_STARTS_PER_TICK`, `PLATFORM_MAX_CONCURRENT_CALLS`, `MIN_CREDIT_BALANCE_INR`, `DIALLER_POLL_SECONDS` | No | |
| WhatsApp | `WHATSAPP_MODE`, `_PHONE_NUMBER_ID`, `_ACCESS_TOKEN`, `_BUSINESS_ACCOUNT_ID`, `_APP_SECRET`, `_VERIFY_TOKEN`, `_FLOWS`, `_ASSISTANT` | Token, secret | `recording` mode in tests |
| Worker | `WORKER_POLL_SECONDS`, `WORKER_BATCH_SIZE`, `WORKER_CONCURRENCY`, `ASSISTANT_DEBOUNCE_SECONDS` | No | |

All names carry the `REACHLOOP_` prefix. **Rotation (Planned):** API keys on demand; `AGENT_TOKEN_KEY` by deploying a second key that verifies alongside the first for one hard-stop interval; WhatsApp tokens by system-user token replacement; workspace data keys by re-wrapping under a new KMS key version.

## 5. Build, test and release pipeline

```mermaid
flowchart LR
    PR["Pull request"] --> L["Lint and format<br/>ruff check, ruff format --check"]
    L --> MIG["alembic upgrade head<br/>alembic check"]
    MIG --> IMP["Agent tools import"]
    IMP --> T["pytest: unit, integration<br/>against Postgres, retrieval eval"]
    T --> OE["Offline evaluations<br/>analyser and conversations oracles"]
    OE --> FE["Frontend: typecheck, oxlint,<br/>vitest, prettier, build"]
    FE --> SEC["Dependency and image scan,<br/>SBOM"]
    SEC --> REV["Code review,<br/>merge to main"]
    REV --> IMG["Build one image,<br/>tag with commit SHA"]
    IMG --> STG["Deploy to staging:<br/>migration job, then processes"]
    STG --> LIVE{"Prompt, model, template<br/>or retrieval changed?"}
    LIVE -->|yes| LE["Live evaluations<br/>must pass gates"]
    LIVE -->|no| SMK["Smoke: staff test call,<br/>WhatsApp round trip"]
    LE --> SMK
    SMK --> APR["Release approval"]
    APR --> PROD["Production:<br/>migration, then rolling deploy"]
    PROD --> WATCH["Watch SLO burn<br/>for 1 hour"]
    WATCH -->|"burn alert"| RB["Roll back image"]
```

| Stage | Status |
| --- | --- |
| Lint, migration check, agent-tools import, pytest (386 tests), offline evaluations | Built (`.github/workflows/ci.yml`) |
| Frontend checks in CI: formatting, types, lint, tests, production build | Built |
| Data API contract check: a unit test fails while `data-api.openapi.json` is out of date | Built |
| Dependency and image scanning, SBOM | **Planned** |
| Container images (`backend/Dockerfile`, `frontend/Dockerfile`) and the Compose `stack` profile | Built |
| Staging and production deploys | **Planned** |
| Live evaluation gate | Runnable by hand today (spends model credit); to be required in the release job for changes that touch prompts, models, templates or retrieval |

**Principles:** build once and promote the same image; every change goes through review; configuration differs by environment, code does not; rollbacks are an image tag change, which is why migrations must stay backward compatible (next section).

## 6. Database migrations

Alembic, numbered `0001`–`0015` today. Rules:

1. **Expand, then contract.** A release adds columns, tables or nullable fields that the previous release ignores. Removing or renaming happens in a later release, after no running code reads the old shape. This keeps rollback to the previous image safe.
2. **Migrations run as a separate job** with the schema-owner role before the new processes start. The application role cannot alter the schema.
3. **`alembic check` in CI** fails any model change without a migration.
4. **Grants and RLS policies live in migrations** (0002 onward), so every new table gets its policy in the same change.
5. **Large backfills run as batched jobs**, not inside the migration transaction.
6. **Embedding width is fixed at 1024.** A model of another width needs a migration and a re-embed job.

## 7. Rolling out each process

| Process | Strategy | Why it is safe |
| --- | --- | --- |
| API | Rolling update, readiness probe, connection draining | Stateless. Sarvam tool calls and webhooks retry on connection failure |
| Journey worker | Rolling update; on SIGTERM stop leasing and finish current jobs | A killed job's lease expires and another worker takes it; idempotency keys prevent double effects; an interrupted send becomes `delivery_unknown`, not a duplicate |
| Dialler | Stop the old instance, start the new one (one active instance) | Live calls run on Sarvam, not in the dialler; results arrive at the API. A gap of one tick delays dials by seconds |
| Sarvam agent app | Commit a new app version in Sarvam; raise `REACHLOOP_SARVAM_APP_VERSION` | Calls in progress keep their version. **Planned:** route a share of campaigns to the new version first, compare outcomes and tool error rates, then promote |
| Prompts and models | New prompt version or registry version; live evaluations; then change the setting | The version is recorded on every outcome and usage line, so effects can be compared |
| Web console | Upload the build to the CDN with immutable asset names | |

## 8. Backup and disaster recovery

Proposed targets, to confirm with the first customers.

| Item | Target | Mechanism |
| --- | --- | --- |
| Database RPO | ≤ 5 minutes | Managed point-in-time recovery, continuous WAL archiving |
| Database RTO | ≤ 1 hour | Multi-AZ failover (minutes); restore from PITR for logical damage |
| Object storage | Versioned, 30-day delete protection | Bucket versioning and lifecycle rules |
| Keys | KMS keys cannot be deleted without a waiting period | KMS deletion window; workspace key destruction is the erasure mechanism and is audited |
| Restore drill | Quarterly | Restore to staging, run the integration suite against it |
| Region loss | Calling stops; no data leaves India | Residency rules out cross-border failover; recover in-region |

## 9. Delivery plan and gates

```mermaid
flowchart LR
    P1["Phase 1<br/>Foundations<br/>built"] --> G1{"Gate 1<br/>test calls in 3 languages<br/>within latency budget"}
    G1 --> P2["Phase 2<br/>MVP loop<br/>built"]
    P2 --> G2{"Gate 2<br/>evaluations pass,<br/>native-speaker and legal review"}
    G2 --> P3["Phase 3<br/>Design-partner pilots"]
    P3 --> G3{"Gate 3<br/>pilot targets met"}
    G3 --> P4["Phase 4<br/>Scale"]
```

| Phase | Scope | State |
| --- | --- | --- |
| 1. Foundations | Data model with RLS, imports, compliance checks, voice spike | Built; Gate 1 calls not run |
| 2. MVP loop | Agent tools, dialler, analyser, playbook, knowledge, WhatsApp conversations and assistant, billing, analytics, evaluations, web console | Built; Gate 2 open |
| 3. Pilots | Production environment, DND scrub adapter, KMS and object storage, embeddings server, observability, evaluation sets grown from reviewed pilot calls | **Planned** |
| 4. Scale | Temporal workflows, dialler sharding, read replicas and partitioning, SMS and email channels, partner apps on the data API | **Planned**. Inbound calls, the data API with webhooks, the Redis cache and the platform admin console were brought forward and are built |

### What blocks Gate 1 and Gate 2

These need accounts or people, not code:

1. **The calling number's declaration and legal advice.** The current number, +91 80642 71393, is an 080 landline that calls under the series waiver for the platform's number (12 December 2026). It needs its real DLT declaration reference and legal advice on the waiver, or a declared 140- or 1600-series number instead.
2. The **agent app set up on Sarvam Voice Agents** and a public HTTPS address for the API.
3. **Live evaluation runs** with a working Sarvam key and a BGE-M3 embeddings server; then the analyser baseline.
4. The **platform WhatsApp Business number**, a system-user token, approved templates and published Flows.
5. **Native-speaker review** of all Hindi and Malayalam text.
6. **Legal review**: A2P declarations, consent capture, the AI disclosure wording, DPDP processor terms, whether a WhatsApp "call me back" counts as consent after the 7-day window.

### Engineering work before the first pilot

| Item | Why |
| --- | --- |
| KMS key wrapper and managed object storage adapters | Production refuses to start without them |
| Operator DND scrub adapter and daily re-scrub job | The local table treats unknown numbers as not registered |
| Measure the post-call figure check's false-alarm rate on live calls | The check (built) reads Sarvam's English transcript |
| Pass the WhatsApp assistant's live evaluation gate | The set and gate exist; no live run has passed |
| OpenTelemetry SDK, collector and alerts in [architecture §13](01-system-architecture.md#13-observability) | Operate against SLOs |
| Generic `Idempotency-Key` header on POST routes | Safe client retries beyond the flows already idempotent by design |
| Task assignment to counsellors | Tasks are workspace-wide today |
| Staging environment and deploy jobs | Release pipeline |

## 10. Production readiness checklist

A launch review signs off each line. **Planned** process; owners to be named.

| Area | Check |
| --- | --- |
| Architecture | This document reviewed; data flows and residency confirmed per vendor |
| Security | Threat model reviewed; penetration test of public routes; secrets in the secrets manager; no default credentials; least-privilege IAM |
| Privacy | DPDP processor agreement; retention rules configured; erasure flow tested end to end |
| Compliance | Declared numbers per series; DND scrub live; calling windows verified in IST; legal sign-off on disclosure wording |
| Reliability | SLOs and alerts live; runbooks below rehearsed; restore drill passed |
| Capacity | Load test at 300 concurrent calls with a stub agent API caller; database headroom ≥ 50% |
| Quality | All live evaluation gates pass; native-speaker review complete |
| Operations | On-call rota; escalation contacts at Sarvam and Meta; status page |
| Cost | Rate card reconciled with the first invoices; cost-per-minute alert set |
| Rollback | Previous image and prompt versions deployable in under 15 minutes |

## 11. Runbooks

Short forms; full runbooks live beside the alert that pages for them. **Planned.**

| Situation | Detect | Act |
| --- | --- | --- |
| Run paused: credit exhausted | Audit event `campaign_run.paused`; run shows paused in the console | Confirm payment, `reachloop.cli top-up`, resume the run |
| Run paused: opt-out spike | Audit event; opt-outs > 2% of ≥ 50 answered | Review recent transcripts and the script with the workspace before resuming |
| Sarvam outage or 402 insufficient credits | Rising platform-failed attempts | Dialler retries without using attempts; pause runs if it persists; top up Sarvam credits |
| Model provider outage | Gateway error rate, job lag | Fallback route engages; analyses queue for review after retries; nothing lost |
| Dead-lettered jobs | Alert on any new failed job | Read the audit event, fix the cause, re-schedule the job |
| Pick-up rate drop on a caller ID | Pick-up rate vs 7-day average | Possible spam flagging: rotate number, check calling volume per number |
| WhatsApp template rejected or paused | Template sync status | Revise wording in `templates.yaml`, resubmit; playbook sends are blocked until approved |
| Suspected data exposure | Any | Breach runbook: detect, contain, assess, notify the institution with facts for its DPDP notification |
| Data-principal erasure request | Workspace request | Delete contact, transcripts and messages; keep only the opt-out hash |
| Redis unreachable | `/readyz` shows `"cache": "unreachable"`; "cache read failed" warning | Nothing breaks: answers come from Postgres. Restore the cache service; entries rebuild themselves |
| Workspace deleted | Workspace request | Also run `reachloop.cli cache purge --workspace <id>`; otherwise its cached passages expire within 24 hours |
| A school's webhook endpoint paused | 50 failed deliveries in a row; endpoint shows disabled | The school fixes its receiver, presses **Resume**, then catches up from the event feed |
| Data key may have leaked | Workspace report, or reads from unexpected addresses | Revoke it in Settings > Data sharing (immediate), issue a new one, and read the workspace's audit log for what it read |
| Workspace must stop at once (non-payment, abuse, a school's request) | Platform admin decision | Suspend it with a reason in the Platform area: keys refused, no calls, jobs held. Reactivate to resume; nothing is lost |
| Vendor incident needs every call or message stopped | Any | **Pause everywhere** on Platform > Controls for calls and/or WhatsApp, with a reason; resume when clear. Held work goes out after resume |
| Platform key lost or leaked | Any | Revoke it from Platform admins or `reachloop.cli revoke-platform-admin --id <id>`; check the platform log for its actions |

## 12. Unit economics

From `costs/rate_card.yaml` (`rates-2026-12-09-sarvam-agents`), before GST. Sarvam and telephony rates are estimates until the first invoices.

| Line | Price | Basis |
| --- | --- | --- |
| Price to the workspace | ₹5.00 per connected minute | Billed per second |
| Sarvam voice agent | ₹3.50 per connected minute | Published pay-as-you-go; 60 s pulse assumed |
| Telephony line | ₹0.50 per connected minute | Assumed |
| Analysis and assistant model calls | Per token (`llm/models.yaml`, introductory to 31 Dec 2026) | Small per call |
| WhatsApp | ₹0.115 utility, ₹0.8631 marketing per message | Session replies free |

At these rates the voice lines cost about ₹4.00 per connected minute, a gross margin near 20% on voice before model and messaging costs. The design target is ₹2.5 or less at scale. Levers: negotiated Sarvam volume pricing, a per-second billing pulse, and, if needed, returning to a self-run pipeline at volume. `reachloop.cli costs summary --campaign <id>` reports the measured figure per campaign.
