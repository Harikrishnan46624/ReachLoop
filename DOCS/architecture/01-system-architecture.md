# ReachLoop system architecture

| | |
| --- | --- |
| Status | Living document. Describes the system as built on `dev` (Phases 1 and 2) and the target production topology |
| Last reviewed | 16 December 2026 |
| Audience | Engineers building and operating ReachLoop; reviewers approving its launch |
| Companion documents | [Workflows and flowcharts](02-workflows.md) · [Implementation and deployment](03-implementation-and-deployment.md) · [Product idea and technical design](../) |

Each statement is marked **Built** (in the code and covered by tests), **Built, not live** (in the code, tested with fakes, never run against the vendor), or **Planned** (designed, not built).

### The whole system on one page

[![ReachLoop complete system architecture](diagrams/reachloop-architecture.png)](diagrams/reachloop-architecture.png)

Actors (staff, platform admins, the operator, contacts and a school's own systems), edge, the three processes and the shared package, data stores including the optional Redis cache, cross-cutting concerns, and every external service with the direction of each interaction. Open the [SVG](diagrams/reachloop-architecture.svg) to zoom. The sections below break it down.

## Contents

1. [Context and scope](#1-context-and-scope)
2. [Goals, non-goals and service targets](#2-goals-non-goals-and-service-targets)
3. [Architecture principles](#3-architecture-principles)
4. [System context](#4-system-context)
5. [Containers](#5-containers)
6. [The three planes](#6-the-three-planes)
7. [Backend components](#7-backend-components)
8. [Data architecture](#8-data-architecture)
9. [AI and model architecture](#9-ai-and-model-architecture)
10. [Security, privacy and compliance](#10-security-privacy-and-compliance)
11. [Reliability](#11-reliability)
12. [Scalability and performance](#12-scalability-and-performance)
13. [Observability](#13-observability)
14. [Technology stack](#14-technology-stack)
15. [Key decisions and alternatives considered](#15-key-decisions-and-alternatives-considered)
16. [Risks and open questions](#16-risks-and-open-questions)
17. [Glossary](#17-glossary)

---

## 1. Context and scope

ReachLoop is a multi-tenant platform that runs outbound calling campaigns with AI voice agents. An agent calls every contact on a list in the contact's language, the platform labels each call with a validated outcome, and a playbook sends the right follow-up on WhatsApp or hands the contact to a person.

The launch use case is **college admissions in India**: an institution uploads its enquiry list, the agent answers questions about courses and fees from approved documents, books campus visits, and the institution's counsellors pick up the hot leads.

**In scope:** contact import with consent capture, campaign configuration from templates, compliant outbound dialling, answering calls to the platform's number with a campaign's agent, the in-call agent's tools, post-call analysis, follow-up playbooks with delays and conditions, WhatsApp conversations and the WhatsApp assistant, knowledge ingestion and retrieval with a shared search cache, billing on prepaid credits, analytics, the staff web console, a read-only data API with signed webhooks for each workspace's own systems, and a platform admin console.

**Out of scope for the MVP:** warm transfer during a call, WhatsApp calling, SMS and email channels, third-party apps that ask a workspace for access, markets outside India.

### Actors

| Actor | Interacts through | What they do |
| --- | --- | --- |
| Workspace staff (owner, admin, campaign manager, counsellor, reviewer, viewer) | Web console, REST API | Set up campaigns, approve knowledge and runs, review outcomes, work tasks |
| Contact (a parent or student) | Phone call (outbound, or calling the school's line), WhatsApp | Talks to the agent, taps buttons, writes messages, opts out |
| Platform admin | The same console's Platform area, with a platform key (`rlp_`) | Runs every workspace: creates and suspends workspaces, adds or corrects credit, issues and revokes keys, pauses calls or WhatsApp platform-wide, opens a workspace for support ([guide](../guides/platform-admin.md)) |
| Platform operator | CLI (`reachloop.cli`), schema-owner database role | Creates the first platform admin, creates workspaces, adds credit after payment, submits WhatsApp templates, analyses cost to serve, purges cache entries |
| Sarvam Voice Agents | Agent API, result webhook | Hosts the voice agent and the telephony for each call |
| Meta WhatsApp Cloud API | Graph API, signed webhooks | Delivers messages and status updates |
| A workspace's own systems (CRM, ERP, warehouse) | Data API (`/v1/data`) with a scoped data key; signed outbound webhooks | Read the workspace's contacts, calls, outcomes and visits; hear about changes ([guide](../guides/data-api.md)) |

## 2. Goals, non-goals and service targets

### Goals

1. **One engine, many templates.** A new industry is a new campaign template (configuration), not new code. Every campaign has five parts: contacts, goal and script, knowledge and tools, outcome schema, follow-up playbook.
2. **Compliance by construction.** Indian telecom (TRAI) and data protection (DPDP Act) rules run in code at four choke points (import, publish, dial and send), so no campaign setting can produce a call or message that the rules forbid.
3. **A validated outcome for every call.** Label, sub-label, confidence, extracted fields, summary and next action, checked against the campaign's JSON Schema and evidence rules.
4. **Grounded answers only.** The agent and the WhatsApp assistant state only facts from approved knowledge or tool results.
5. **Cost to serve of ₹2.5 or less per connected minute at scale**, against a price of ₹5 per minute.

### Non-goals

- A single speech-to-speech model. The pipeline stays cascaded until one model handles Indian languages and tool calls reliably.
- Free-text outbound messages generated by a model outside WhatsApp's 24-hour service window. Outbound messages are approved templates.
- Self-service sign-up and card payments. The operator creates workspaces and adds credit.

### Service targets

These are the design targets. Production service level objectives (SLOs) are proposed in [section 11](#11-reliability).

| Attribute | Target | Measured as |
| --- | --- | --- |
| Campaign throughput | 30 concurrent calls per campaign; a 10,000-contact list in two 9-hour calling days | `calling.max_concurrent_calls` in the campaign spec |
| Platform concurrency | 300 concurrent calls at the end of the pilot | `REACHLOOP_PLATFORM_MAX_CONCURRENT_CALLS` |
| Call-plane availability | 99.5% of calling-window minutes | Dial attempts not failed by the platform ÷ all dial attempts |
| Turn latency | p50 ≤ 900 ms, p95 ≤ 1,500 ms | Now inside Sarvam's hosted agent; ReachLoop no longer measures it (see [section 16](#16-risks-and-open-questions)) |
| Label accuracy | ≥ 90% | Analyser label matches a reviewer on a weekly sample |
| Unclear share | ≤ 15% | Calls labelled Unclear ÷ connected calls |
| Hot-lead hand-off | Under 15 minutes | Hot label to counsellor task acknowledged |
| Time to first call | Under 5 minutes | Upload accepted to first dial |
| Data residency | Contact data, recordings and transcripts stored in India | Database and storage regions |

## 3. Architecture principles

Each principle names where the code enforces it.

| Principle | What it means here | Enforced in |
| --- | --- | --- |
| **Rules live in code, not prompts** | Models propose; deterministic code decides. Every tool argument, outcome and assistant action is validated before it takes effect | `domain/`, `api/agent_routes.py`, `domain/assistant.py` |
| **A pure domain core** | Compliance windows, eligibility, playbook planning, grounding and reply rules have no I/O, so every rule is unit-tested | `domain/` |
| **Tenant isolation in the database** | Postgres row-level security on every workspace table, composite `(workspace_id, id)` foreign keys, and a restricted application role with no `BYPASSRLS` | Migration 0002, `db/session.py`, `infra/postgres/init.sql` |
| **Least privilege for the agent** | The hosted agent holds no database credentials. It acts on one call through a per-attempt HMAC token | `security/agent_tokens.py` |
| **People approve what is hard to undo** | Publishing a campaign, starting a run, approving knowledge, adding credit. Each approval is audited | `services/campaigns.py`, `services/dialler.py`, `services/knowledge.py`, `cli.py` |
| **Exactly-once effects on money, at-most-once on messages** | Charges are keyed on the attempt; a WhatsApp message row is written before the provider call, so a crash yields `delivery_unknown`, never a duplicate | `services/billing.py`, `services/journeys.py` |
| **Everything that changes behaviour is versioned** | Campaign versions are immutable; prompts, the model registry and the rate card carry versions; every usage line records the price list that priced it | `prompts/`, `llm/models.yaml`, `costs/rate_card.yaml` |
| **Vendors behind adapters** | Voice, WhatsApp, models, embeddings and DND lookups sit behind small interfaces with recording or fake stand-ins, so every process runs and tests with no vendor account | `channels/`, `llm/providers.py`, `knowledge/embeddings.py` |
| **Fail closed** | Missing knowledge, a missing declaration or low credit blocks a run; a failed analysis goes to human review; production refuses to start without KMS and object storage | Publish checks, `runtime.py` |

## 4. System context

```mermaid
flowchart LR
    staff["Workspace staff<br/>web console"]
    admin["Platform admin<br/>console Platform area"]
    operator["Platform operator<br/>CLI"]
    contact["Contact<br/>phone and WhatsApp"]
    own["A school's own systems<br/>CRM, ERP, warehouse"]

    subgraph RL["ReachLoop platform, Mumbai region"]
        core["Control plane, dialler<br/>and journey worker"]
    end

    sarvamVA["Sarvam Voice Agents<br/>hosted agent and telephony"]
    sarvamLLM["Sarvam model API<br/>sarvam-105b"]
    wa["Meta WhatsApp<br/>Cloud API"]
    emb["Embeddings server<br/>BGE-M3, OpenAI-compatible"]

    staff -->|"HTTPS, workspace key rl_"| core
    admin -->|"HTTPS, platform key rlp_"| core
    operator -->|"schema-owner role"| core
    own -->|"data API, scoped key rld_"| core
    core -->|"signed webhooks, ids only"| own
    core -->|"place call: Instant Outbound API"| sarvamVA
    sarvamVA -->|"inbound on-start, tool calls,<br/>per-call token"| core
    sarvamVA -->|"call result webhooks"| core
    sarvamVA <-->|"PSTN call, either direction"| contact
    core -->|"analysis, fact sheets, assistant"| sarvamLLM
    core -->|"templates and session replies"| wa
    wa -->|"signed webhooks"| core
    wa <-->|"messages"| contact
    core -->|"embed documents and queries"| emb
```

## 5. Containers

```mermaid
flowchart TB
    subgraph clients["Clients"]
        web["Web console<br/>React 19, Vite, TanStack Query<br/>workspace and Platform areas"]
        cli["Operator CLI<br/>reachloop.cli"]
        own["A school's own systems<br/>CRM, ERP, warehouse"]
    end

    subgraph runtime["ReachLoop runtime, stateless processes"]
        api["API<br/>FastAPI on Uvicorn<br/>v1, data API, platform API,<br/>agent API, webhooks"]
        dialler["Dialler<br/>polling loop"]
        worker["Journey worker<br/>leases journey_jobs<br/>and webhook_deliveries"]
    end

    subgraph data["State"]
        pg[("PostgreSQL 16 + pgvector<br/>system of record, RLS")]
        obj[("Object store<br/>uploads, documents, exports")]
        redis[("Redis or Valkey<br/>knowledge-search cache,<br/>optional, fail-open")]
    end

    subgraph vendors["External services"]
        sva["Sarvam Voice Agents"]
        llm["Sarvam model API"]
        wa["WhatsApp Cloud API"]
        emb["Embeddings server"]
    end

    web -->|"/v1 REST"| api
    own -->|"/v1/data"| api
    worker -->|"signed webhooks"| own
    cli --> pg
    api --> pg
    api --> obj
    dialler --> pg
    worker --> pg
    api -.-> redis
    worker -.-> redis
    dialler -.-> redis
    dialler -->|"place call"| sva
    sva -->|"tools and results"| api
    worker -->|"analyse, assist"| llm
    api -->|"fact sheet drafting"| llm
    worker -->|"send"| wa
    wa -->|"webhooks"| api
    api --> emb
    worker --> emb
```

| Container | Responsibility | Technology | State | Scales by | Status |
| --- | --- | --- | --- | --- | --- |
| Web console | Staff UI: campaigns, imports, people and their journeys (calls with transcripts and WhatsApp messages in one timeline), every call, knowledge, review queue, tasks, visits, data sharing, settings. With a platform key, the Platform area: overview, workspaces, controls and health, admins, platform log | React 19, TypeScript, Vite, Tailwind, TanStack Query, React Router | API key in session storage | Static files on a CDN | Built |
| API | v1 REST API, data API (`/v1/data`), platform API (`/v1/platform`), agent API (`/v1/agent/tools/{name}`, `/v1/agent/attempts/{id}/...`), WhatsApp and Sarvam webhooks including the inbound on-start call | Python 3.14, FastAPI, Pydantic v2, SQLAlchemy 2 async, asyncpg | None | Replicas behind a load balancer | Built |
| Dialler | Picks due contacts for running campaigns, checks eligibility and platform holds, places calls, sweeps stale attempts, pauses runs on low credit or an opt-out spike | Python asyncio loop, 2 s tick | None; all state in Postgres | One active instance per region today; partition by campaign later | Built, not live |
| Journey worker | Runs `analyse_call`, `playbook_step`, `whatsapp_reply` and `assistant_turn` jobs; delivers signed webhooks; prunes data events hourly | Python asyncio, `FOR UPDATE SKIP LOCKED` leasing, concurrency 5 per process | None | Add processes | Built |
| PostgreSQL | All workspace data, knowledge chunks and embeddings, jobs, data events, ledger, audit, platform admin tables | PostgreSQL 16, pgvector, row-level security | System of record | Vertical, then read replica and partitioning | Built |
| Redis or Valkey | Knowledge-search results of approved sets, keyed by a hash; daily hit counters. No personal data | Redis 7.4 (`redis:7.4-alpine` in Compose) | Cache only, rebuildable | One replica in a second zone | Built (optional); managed **Planned** |
| Object store | Encrypted uploads, knowledge documents, exports | Local filesystem (`var/objects`) in development | Blobs | Managed, Mumbai region | Development only; production adapter **Planned** |
| Operator CLI | First platform admin, workspaces, credit top-ups, WhatsApp template submission, cost analysis, cache stats and purge | Python | None | n/a | Built |

## 6. The three planes

The platform has three planes with different latency and failure profiles.

| Plane | Purpose | Latency budget | Components | Failure behaviour |
| --- | --- | --- | --- | --- |
| **Control plane** | Owns data, configuration, scheduling and approvals | Interactive (hundreds of ms) | API, Postgres, web console, CLI | Requests fail fast; nothing calls or sends without a committed row |
| **Real-time call loop** | Holds the conversation | Sub-second per turn | Sarvam Voice Agents, the agent API's tool endpoints | A slow knowledge lookup falls back to full-text search inside a 1 s budget; `end_call` hangs up even if the API does not answer |
| **Post-call loop** | Labels the call and drives follow-ups | Seconds to minutes | Journey worker, model gateway, WhatsApp adapter | Jobs retry with backoff; after 8 failures a job is dead-lettered and audited; an analysis that fails 5 times goes to human review |

## 7. Backend components

The backend is one Python package, `reachloop`, deployed as three processes (API, dialler, worker) from the same image. Dependencies point inward: `api` → `services` → `domain`; adapters (`channels`, `llm`, `knowledge`, `cache`, `security`, `storage`) are injected into services.

```mermaid
flowchart TB
    subgraph edge["Edge"]
        api["api/<br/>FastAPI routes, schemas, auth deps:<br/>workspace, data, platform, agent, webhooks"]
        procs["worker.py · dialler.py · cli.py"]
    end
    subgraph app["Use cases"]
        services["services/<br/>imports, campaigns, dialler, agent calls,<br/>inbound calls, test calls, journeys,<br/>conversations, assistant, knowledge,<br/>billing, analytics, usage, contact views,<br/>data keys, data events, webhooks,<br/>platform, holds"]
        analysis["analysis/<br/>call analyser"]
    end
    subgraph core["Pure rules, no I/O"]
        domain["domain/<br/>compliance, campaigns, calls, imports,<br/>followups, grounding, replies, assistant"]
    end
    subgraph adapters["Adapters"]
        channels["channels/<br/>Sarvam voice, WhatsApp Cloud,<br/>recording stand-ins"]
        llm["llm/<br/>registry, gateway, providers"]
        knowledge["knowledge/<br/>parse, chunk, embed, hybrid search"]
        cache["cache.py<br/>Redis client, circuit breaker,<br/>fail-open"]
        security["security/<br/>data keys, hashing, agent tokens"]
        storage["storage/<br/>object store"]
    end
    db["db/<br/>models, workspace-scoped sessions"]
    assets["prompts/ · templates/ · costs/ · channels/library/"]

    api --> services
    procs --> services
    services --> domain
    services --> analysis
    analysis --> domain
    services --> channels
    services --> llm
    services --> knowledge
    services --> cache
    services --> security
    services --> storage
    services --> db
    llm --> assets
    services --> assets
```

| Package | Responsibility | Key modules |
| --- | --- | --- |
| `domain/compliance` | Legal window 09:00–21:00 IST, campaign windows, retry bands, the 7-day enquiry clock, DND, caller-ID series, dial eligibility | `windows.py`, `eligibility.py`, `rules.py` |
| `domain/campaigns` | The five-part `CampaignSpec`, outcome JSON Schema, publish checks | `spec.py`, `publish_checks.py` |
| `domain/calls` | Transcript format, evidence rules, call results and retry outcomes | `analysis.py` |
| `domain/imports` | File reading, column mapping, row cleaning, E.164 numbers, minor flag | `rows.py` |
| `domain/followups.py` | Playbook planning with delays (`offset_minutes`), anchors and `only_if` conditions; WhatsApp send blocks, 24-hour window, 3 messages a day | `plan_steps`, `condition_holds` |
| `domain/grounding.py` | Which figures a sentence states, which a source supports | |
| `domain/replies.py` | What a tap, list choice, Flow or typed STOP asks for | |
| `agent/` | Tool schemas, call behaviour, the tool classes uploaded to Sarvam, voice map | `contract.py`, `behaviour.py`, `sarvam_tools.py`, `voices.yaml` |
| `services/` | Use cases and transactions | `dialler.py`, `agent_calls.py`, `inbound_calls.py`, `test_calls.py`, `journeys.py`, `conversations.py`, `assistant.py`, `inbound.py`, `knowledge.py`, `billing.py`, `contact_views.py` |
| `services/` data sharing | Data keys and scopes, the change feed, the read-only data API, webhook endpoints and deliveries | `data_keys.py`, `data_events.py`, `data_api.py`, `webhooks.py` |
| `services/` platform | Platform admins, workspaces across tenants, credit corrections, support access, suspensions and pause switches | `platform.py`, `holds.py` |
| `llm/` | Model registry, routes with fallbacks, token budgets, usage lines, OpenTelemetry spans | `gateway.py`, `models.yaml` |
| `knowledge/` | PDF, Word, Excel, CSV and text parsing; chunking; embeddings; hybrid search with reciprocal rank fusion | |
| `security/` | AES-256-GCM per-workspace data keys wrapped by a key-encryption key; HMAC-SHA256 keyed hashes; per-attempt tokens | `crypto.py`, `agent_tokens.py` |
| `channels/` | `SarvamVoiceClient`, WhatsApp Cloud adapter, recording stand-ins, template and Flow library | `sarvam_voice.py`, `whatsapp_cloud.py`, `library/` |
| `cache.py` | Shared Redis client with timeouts and a circuit breaker; knowledge-search entries and hit counters | used by `KnowledgeService.search_cached` |
| `evals/` | Analyser, retrieval, conversation and WhatsApp assistant evaluation runners with release gates | |

## 8. Data architecture

### Stores

| Store | Holds | Notes | Status |
| --- | --- | --- | --- |
| PostgreSQL 16 + pgvector | Every workspace entity, knowledge chunks with 1024-wide embeddings and full-text vectors, jobs, data events, ledger, audit, platform admin tables | RLS on `workspace_id`; Alembic migrations 0001–0015 | Built |
| Object storage (S3-compatible, Mumbai) | Uploads, documents, exports | Encrypted with the workspace data key; lifecycle rules enforce retention | Local adapter built; managed **Planned** |
| Redis (or Valkey) | Knowledge-search results of approved sets, keyed by workspace, set and a hash of the question; daily hit counters. No personal data | Optional and fail-open: without it answers come from Postgres ([caching guide](../guides/caching.md)). Rate counters and concurrency tokens can move here later | Built (cache); managed **Planned** |
| Temporal | Campaign-run and journey workflows | `journey_jobs` and the dialler loop map onto it | **Planned** when volume requires |

### Entities

43 tables, grouped by purpose:

| Group | Tables | Notes |
| --- | --- | --- |
| Tenancy and access | `workspaces`, `users`, `memberships`, `api_keys` | Six roles: owner, admin, campaign manager, counsellor, reviewer, viewer. A console key has a role; a data key (`kind = 'data'`) has scopes, a purpose, an expiry and an optional IP allowlist |
| Data sharing | `data_events`, `webhook_endpoints`, `webhook_deliveries` | Triggers write an event with each change to shared data; the feed pages by transaction id; deliveries are leased and retried like journey jobs |
| Contacts and consent | `contacts`, `consent_records`, `opt_outs`, `dnd_registry`, `contact_imports` | Phone encrypted, looked up by keyed hash; opt-outs cannot be deleted |
| Campaigns | `campaigns`, `campaign_versions`, `campaign_contacts`, `campaign_runs` | The draft is editable under a revision number; each publish freezes an immutable version that pins the template version |
| Numbers | `caller_ids`, `inbound_lines`, `whatsapp_accounts`, `whatsapp_templates`, `whatsapp_sends` | Own numbers or the platform's; `inbound_lines` says which workspace and campaign answer a number; `whatsapp_sends` routes replies on the shared number |
| Calling | `call_attempts`, `call_transcripts`, `tool_invocations`, `outcomes` | One encrypted transcript per call, with its times and counts in clear; transcripts and tool invocations are append-only |
| Knowledge | `knowledge_sets`, `knowledge_documents`, `knowledge_chunks` | Calls use only approved sets |
| Visits and tasks | `visit_slots`, `visit_bookings`, `tasks` | |
| Messaging and memory | `messages`, `inbound_events`, `conversation_turns`, `contact_memories` | Webhook bodies and turns encrypted |
| Jobs | `journey_jobs` | Idempotency key per step; lease, attempts, dead letter |
| Money and audit | `credit_ledger`, `usage_records`, `audit_events` | Ledger and audit are append-only; usage lines carry journey and step |
| Platform | `platform_admins`, `platform_audit_events`, `platform_controls`, `workspace_suspensions` | Reachable only in platform sessions (`app.platform = 'on'`); the platform log is append-only; the dialler and worker read holds through `dialler_runs()` and `platform_holds()` |

```mermaid
erDiagram
    WORKSPACE ||--o{ CONTACT : owns
    WORKSPACE ||--o{ CAMPAIGN : owns
    WORKSPACE ||--o{ KNOWLEDGE_SET : owns
    CAMPAIGN ||--|{ CAMPAIGN_VERSION : "freezes"
    CAMPAIGN ||--o{ CAMPAIGN_RUN : "approved runs"
    CAMPAIGN ||--o{ CAMPAIGN_CONTACT : enrols
    CONTACT ||--o{ CAMPAIGN_CONTACT : "enrolled in"
    CONTACT ||--o{ CONSENT_RECORD : "proves consent"
    CAMPAIGN_CONTACT ||--o{ CALL_ATTEMPT : "dialled as"
    CALL_ATTEMPT ||--o| CALL_TRANSCRIPT : "recorded as"
    CALL_ATTEMPT ||--o{ TOOL_INVOCATION : logs
    CALL_ATTEMPT ||--o| OUTCOME : "labelled by"
    OUTCOME ||--o{ JOURNEY_JOB : "plans"
    JOURNEY_JOB ||--o{ MESSAGE : sends
    JOURNEY_JOB ||--o{ TASK : creates
    CONTACT ||--o{ CONVERSATION_TURN : "timeline"
    CONTACT ||--o| CONTACT_MEMORY : "notes"
    KNOWLEDGE_SET ||--o{ KNOWLEDGE_CHUNK : "indexed as"
    CALL_ATTEMPT ||--o{ USAGE_RECORD : "costs"
    WORKSPACE ||--o{ CREDIT_LEDGER : "balance"
    WORKSPACE ||--o| INBOUND_LINE : "answers a number"
    INBOUND_LINE }o--|| CAMPAIGN : "with an archived copy of"
    WORKSPACE ||--o{ API_KEY : "console, data and support keys"
    WORKSPACE ||--o{ DATA_EVENT : "change feed"
    WORKSPACE ||--o{ WEBHOOK_ENDPOINT : "receivers"
    WEBHOOK_ENDPOINT ||--o{ WEBHOOK_DELIVERY : "attempts"
    DATA_EVENT ||--o{ WEBHOOK_DELIVERY : "fans out to"
    WORKSPACE ||--o{ WORKSPACE_SUSPENSION : "held by"
```

### Integrity and immutability

- **Composite foreign keys** `(workspace_id, id)` make a cross-workspace reference impossible even for code that forgets a filter.
- **Append-only tables**: published campaign versions, audit events, the platform log, tool invocations, call transcripts and the credit ledger. The application role has no `UPDATE` or `DELETE` grant on them, and triggers guard versions, audit events and tool logs.
- **Opt-outs are never deleted**; the role has no `DELETE` on `opt_outs`. An erasure request keeps only the phone hash so the number is never called again.

### Retention (proposed, to confirm in legal review)

Recordings 90 days · transcripts 180 days · outcomes for the campaign plus one year · audit events three years. Erasing a workspace destroys its wrapped data key, which makes every archive encrypted under it unreadable.

## 9. AI and model architecture

### Where models are used

| Purpose | Model | Route settings | Output contract | Fallback |
| --- | --- | --- | --- | --- |
| In-call conversation | `sarvam-105b-conversations`, run by Sarvam Voice Agents | Prompt `voice_agent` 1.3.0 (outbound) or `voice_agent_inbound` 1.2.0, sent as `{{call_instructions}}` | Eight tools with strict argument schemas; replies of about 25 words | Tool calls re-validated by the agent API; figures checked after the call |
| Call analysis | `sarvam-105b` (reasoning low) | 60 s timeout, 3 retries, 40k input, 2k output tokens, temperature 0.2 | The campaign's outcome JSON Schema plus evidence rules; one repair attempt | After 5 attempts: `unanalysed`, human review |
| Fact-sheet drafting | `sarvam-105b` | 120 s timeout, 6k output tokens, temperature 0.1 | Facts with source passages; a fact whose figures are not in its passage is dropped | A person edits and approves |
| WhatsApp assistant | `sarvam-105b`, then `sarvam-105b-conversations` | Prompt `whatsapp_assistant` 1.2.0; route with fallback | Strict JSON: reply of at most 400 characters, one action from a fixed list, compact notes, confidence | Below 40% confidence or after a retry: counsellor task |
| Embeddings | BGE-M3 (1024-wide) over an OpenAI-compatible server | Query budget 1 s during calls | Vectors | Full-text search |

### Model gateway

`llm/gateway.py` is the single path to every model:

- **Registry and routes** in `llm/models.yaml`: providers, model ids, prices per million tokens, and per-purpose routes listing a primary and fallbacks. A model change is a new registry version and a passing evaluation.
- **Timeouts, retries with backoff, and fallbacks** per route; **token budgets** checked before the request.
- **A usage line for every billed request**, retries included, attributed to workspace, campaign, contact and step, with the registry version that priced it.
- **An OpenTelemetry span** per request (`llm <purpose>`) with purpose, workspace and source attributes.

### Retrieval-augmented generation

```mermaid
flowchart LR
    up["Upload<br/>PDF, Word, Excel, CSV, text"] --> enc["Encrypt and store"]
    enc --> parse["Parse to text"]
    parse --> chunk["Chunk"]
    chunk --> embed["Embed<br/>BGE-M3, 1024-d"]
    embed --> idx[("knowledge_chunks<br/>vector + tsvector")]
    idx --> draft["Draft fact sheet<br/>model + figure check"]
    draft --> review{"Person reviews<br/>and approves"}
    review -->|approved| pack["Knowledge pack<br/>for calls and chat"]

    q["Question"] --> cache{"Redis hit?<br/>approved sets only"}
    cache -->|"hit"| top
    cache -->|"miss, or Redis off"| qe["Embed query<br/>1 s budget"]
    cache -->|"miss, or Redis off"| fts["Full-text search"]
    qe --> vs["Vector search"]
    vs --> rrf["Reciprocal rank fusion"]
    fts --> rrf
    rrf --> rr["Optional reranker"]
    rr --> top["Top 3 passages;<br/>stored 24 h unless<br/>the search fell back"]
    idx -.-> vs
    idx -.-> fts
```

Searches filter on workspace and approved knowledge set inside the same SQL query, under row-level security. Results of approved sets are cached in Redis under the workspace, the set and a hash of the normalised question; the [caching guide](../guides/caching.md) has the rules, and [02 §8](02-workflows.md#8-knowledge-search-and-the-cache) the flow.

### Guardrails

| Risk | Control |
| --- | --- |
| Hallucinated figures | Fact sheets keep only facts whose figures appear in the source passage. The assistant's sentences are checked figure by figure against the pack and tool results; an unsourced sentence is replaced. The in-call agent cannot be corrected while it speaks; after each call every figure it spoke is checked against its sources, and a counsellor gets a review task for any without one |
| Prompt injection from callers or messages | Both prompts treat the caller as data; tool arguments are validated against strict schemas and checked again by the API; injection cases are in the evaluations |
| Invalid structured output | JSON Schema validation, evidence rules, one repair with the errors, then human review |
| Unsafe actions | The model picks an action from a fixed list; code runs it through the same checks as a button tap. Stopping calls or messages is only offered as buttons for the person to confirm |
| Fixed legal wording | The AI disclosure and recording notice are template text spoken verbatim before the model runs |

### Evaluation gates

| Evaluation | Dataset | Offline mode (CI) | Live gate |
| --- | --- | --- | --- |
| Analyser | 18 labelled calls | `--oracle` | Label accuracy ≥ 90%, no invalid answer, ≤ 1 point below baseline |
| Retrieval | 20 questions | `--offline` with a hashing embedder | Recall@3 ≥ 0.9, p95 ≤ 300 ms |
| Conversations | 9 situations × 3 languages | `--oracle` with a simulated control plane | ≥ 90% pass, no unsourced figure, ≤ 5% invalid tool calls, ≤ 10% replies over 35 words, ≤ 5% with a stock chatbot phrase |
| WhatsApp assistant | 19 labelled messages | `--oracle` | ≥ 85% of cases pass, ≥ 90% right action, call time and language, no unsourced figure, ≤ 5% invalid answers, ≤ 10% replies over 400 characters. Not yet passed live |

Prompts live in `prompts/<name>/` as versioned YAML, separate from code. Any change to a prompt, model, template or retrieval setting runs the live evaluations before release.

## 10. Security, privacy and compliance

### Threat model

| Threat | Impact | Controls |
| --- | --- | --- |
| A query leaks another workspace's data | Breach of every tenant | RLS on every table with `app.workspace_id` set per transaction; composite foreign keys; restricted role `reachloop_app` with `NOBYPASSRLS`; isolation tests in the integration suite |
| A compromised or misbehaving voice agent | Reads or changes data | No database credentials; HMAC-SHA256 token scoped to one attempt, expiring shortly after the call's hard stop; every tool call validated and logged |
| Forged webhooks | Fake results, fake opt-ins, billing fraud | WhatsApp: `X-Hub-Signature-256` with the app secret before storage. Sarvam (unsigned): accepted only with the per-attempt token echoed from call metadata; charges keyed on the attempt |
| Prompt injection | Agent states false facts or takes actions | See guardrails above |
| Stolen database dump | Personal data exposed | Phone numbers, transcripts, uploads, webhook bodies and conversation turns encrypted with AES-256-GCM under a per-workspace data key; lookups by keyed hash |
| Insider misuse | Bulk export of contacts | Transcript reads and exports are audited; exports mask numbers; role checks per route |
| A workspace adds its own credit | Free calling | Credit only through the operator CLI after payment; no API key can top up |
| Lost or leaked API key | Workspace takeover | Keys hashed at rest (`rl_` prefix), shown once; console keeps it in session storage by default |
| Lost or leaked data key | Bulk read of a workspace's data | Read-only; scoped, with phone numbers and transcripts in separate audited scopes; required expiry; optional IP allowlist; `rld_` prefix for secret scanners; revocable at once in the console |
| Lost or leaked platform key | Reads and changes across every workspace | `rlp_` keys open only `/v1/platform/*`; hashed at rest; optional IP allowlist; revocable from the console or CLI; every action in the append-only platform log; support access to a workspace is time-limited and logged in that workspace's own log |
| Webhook used to reach internal services (SSRF) | Reads the cloud metadata service or internal APIs | Public HTTPS only; every resolved address checked at each delivery and the request pinned to it; no redirects; bodies carry ids only |

### Key management

```mermaid
flowchart LR
    kek["Key-encryption key<br/>local master key in dev<br/>cloud KMS in production"] -->|wraps| dk["Workspace data key<br/>AES-256, one per workspace"]
    dk -->|"AES-GCM"| fields["Encrypted fields and blobs"]
    hk["Phone hash key"] -->|"HMAC-SHA256"| hash["Keyed phone hash<br/>for lookups and opt-outs"]
```

Production refuses to start (`REACHLOOP_ENV=prod`) until the KMS key wrapper and managed object storage adapters exist.

### Compliance rules and where they run

| Rule | Import | Publish | Run approval | Dial | Send |
| --- | :---: | :---: | :---: | :---: | :---: |
| Calls 09:00–21:00 IST, campaign window narrows only | | | | ✓ | |
| 7 days after a verifiable enquiry unless explicit consent | ✓ consent record | | | ✓ | |
| DND and sector blocking (promotional) | ✓ | | | ✓ | |
| 140-series promotional, 1600-series service; caller ID declared | | ✓ | ✓ | ✓ | |
| One opt-out blocks every channel | ✓ | | | ✓ | ✓ |
| A person approves every run | | | ✓ | | |
| AI disclosure and recording notice, verbatim, every persona language | | ✓ | | ✓ spoken first | |
| Minors: speak only to a parent | ✓ flag | | | ✓ context | |
| WhatsApp: opt-in, approved template, 09:00–21:00, ≤ 3 per 24 h | | | | | ✓ |

Under the DPDP Act the institution is the data fiduciary and ReachLoop its processor.

## 11. Reliability

### Failure modes

| Failure | Detection | Behaviour |
| --- | --- | --- |
| Sarvam refuses the connection when placing a call | HTTP error | Retried; a request is re-sent only if the connection was refused, so a contact is never dialled twice |
| A call's result never arrives | Attempt with no result after 10 minutes | The dialler sweeps it as a platform failure; retried without using the contact's attempts |
| Carrier or Sarvam-side failure | Result status and reason | Retried after 2 minutes without using an attempt |
| No answer or busy | Result status | Next unused time band; uses an attempt |
| Model provider down | Gateway errors | Route fallback; analysis retried with backoff, then `unanalysed` and human review; the assistant hands off to a counsellor |
| Embeddings slow during a call | 1 s budget exceeded | Full-text search only |
| Worker dies mid-job | Lease expiry | Job leased again by another worker; idempotency keys prevent double effects |
| Worker dies mid-send | Message row exists without provider id | Marked `delivery_unknown`, never re-sent |
| Job keeps failing | 8 attempts | Dead-lettered and audited |
| Credit exhausted | Balance check per tick | Run paused and audited |
| Opt-out spike | > 2% of at least 50 answered calls | Run paused and audited |
| Webhook redelivered | Stored event id | No change on replay |
| Redis unreachable | Timeouts, circuit breaker; `/readyz` shows `"cache": "unreachable"` | Searches run in Postgres; at most a few requests wait one 100 ms timeout; `/readyz` stays ready |
| A school's webhook receiver down | Non-2xx, timeouts | Retries from 1 minute to 24 hours; after 50 failures in a row the endpoint is paused; the school catches up from the event feed |
| Workspace suspended, or calls or WhatsApp paused platform-wide | Platform hold | The dialler starts no call; held jobs wait without using a retry attempt and are checked every 5 minutes |
| Late call result after a sweep | Result for a swept attempt, token still valid | Replaces the placeholder, so the transcript, charge and analysis are kept |
| Database unavailable | Connection errors | All three processes stop making progress; nothing is lost because no effect happens without a committed row |

### Proposed SLOs for production

| SLO | Objective | Window | Error budget policy |
| --- | --- | --- | --- |
| API availability (non-5xx, excluding webhooks) | 99.9% | 28 days | Freeze feature releases when 50% of budget is spent in 7 days |
| Call-plane availability | 99.5% of calling-window minutes | 28 days | Page on 2% budget burn in 1 hour |
| Analysis freshness | 95% of connected calls analysed within 5 minutes | 7 days | Ticket |
| Hot-lead hand-off | 95% of hot leads have a task within 2 minutes | 7 days | Page |
| WhatsApp send success | 99% of due template sends accepted by the provider | 7 days | Ticket |

## 12. Scalability and performance

| Dimension | Today | Next step | Trigger |
| --- | --- | --- | --- |
| API | Stateless replicas | Horizontal autoscaling on CPU and p95 latency | Any production load |
| Journey worker | `SKIP LOCKED` leasing, concurrency 5 per process | More processes; split queues by job kind | Analysis freshness SLO at risk |
| Dialler | One loop; caps from `max_concurrent_calls` (per campaign) and `platform_max_concurrent_calls` (300); `dial_starts_per_tick` paces starts | Leader election with a Postgres advisory lock for failover; shard campaigns across instances | > 300 concurrent calls or a regional HA requirement |
| Concurrent calls | Bound by Sarvam account capacity | Enterprise agreement with reserved capacity | 300-call peak |
| Database | Single primary | Read replica for analytics; time partitioning for `usage_records`, `tool_invocations`, `audit_events`, `conversation_turns`, `call_transcripts`; HNSW index on embeddings | Write IOPS or table size |
| Workflows | Jobs table and polling loop | Temporal workflows per run and per journey | Complex timers or cross-service sagas |
| Caching | Provider prompt cache for the static prompt prefix; Redis cache of knowledge-search results shared by calls and WhatsApp | Shared rate counters in Redis; a semantic cache only if `cache stats` shows low hit rates on reworded questions | Search latency on calls, or hit rates |

**Capacity reference.** A 10,000-contact campaign is about 27,000 channel-minutes including ringing and retries (about 1.8 dial attempts per contact). At 30 concurrent calls this fits into two 9-hour calling days. Ten such campaigns at once is the 300-call pilot peak.

## 13. Observability

| Signal | Today | Planned |
| --- | --- | --- |
| Logs | Python `logging` per process | JSON logs with `workspace_id`, `campaign_id`, `attempt_id`, `job_id`; phone numbers and names redacted in the collector |
| Traces | OpenTelemetry API spans around every model request (no exporter configured) | OpenTelemetry SDK and collector; one trace per call attempt linking dial, tool calls, analysis and messages; LLM traces in Langfuse with prompt and model versions |
| Metrics | Usage lines and the funnel in Postgres; cache hit rates (`reachloop.cli cache stats`); the platform area's health screen (database, cache, worker queue, calls, messages, webhooks) | Prometheus-style metrics: dial rate, pick-up rate per caller ID, tool error rate, job lag, dead letters, credit burn |
| Audit | `audit_events` for approvals, exports, transcript reads, data-API reads of phones and transcripts, reviews, opt-outs, run pauses, support access; `platform_audit_events` for every platform admin action | Export to a tamper-evident store |
| Cost | `usage_records` per step; `reachloop.cli costs` | Dashboard of cost per connected minute by campaign |

### Alerts to wire

| Signal | Alert when |
| --- | --- |
| Dial failures | Platform-failed share of attempts above 2% for 15 minutes |
| Pick-up rate per caller ID | Falls sharply against its 7-day average (spam flagging) |
| Vendor errors | Rise in 429, 503 or 402 (insufficient credits) from Sarvam |
| Job lag | Oldest due `journey_jobs` row older than 5 minutes |
| Dead letters | Any new dead-lettered job |
| Quality drift | Unclear share above 15%, or review-queue items older than 4 hours |
| Cost | Campaign cost per connected minute above ₹2.5 at scale |
| Opt-outs | Opt-out rate above 2% (also pauses the run automatically) |

## 14. Technology stack

| Layer | Choice | Why |
| --- | --- | --- |
| Language and runtime | Python 3.14, asyncio | One language for API, workers, evaluations and the agent's tools; strong AI ecosystem |
| Web framework | FastAPI, Pydantic v2, Uvicorn | Typed schemas double as validation and OpenAPI docs |
| Data access | SQLAlchemy 2 (async), asyncpg, Alembic | Async I/O; migrations checked against models in CI (`alembic check`) |
| Database | PostgreSQL 16 with pgvector | One store for relational data, vectors and full text; RLS for tenancy |
| Cache | Redis 7.4 (or Valkey), optional | Shares knowledge-search results across processes and channels; fails open |
| Voice | Sarvam Voice Agents (hosted agent and telephony), Bulbul voices | Indian languages, telephony and agent hosting from one vendor |
| Models | `sarvam-105b`, `sarvam-105b-conversations` via an OpenAI-compatible API | Indian-language quality; behind the gateway for provider switching |
| Embeddings | BGE-M3 via an OpenAI-compatible server | Multilingual, 1024-wide |
| Messaging | WhatsApp Cloud API (Graph), templates, interactive messages, Flows | Where parents in India respond |
| Cryptography | `cryptography` (AES-GCM), HMAC-SHA256 | Standard primitives |
| Frontend | React 19, TypeScript, Vite, Tailwind CSS 4, TanStack Query, React Router (data router, screens loaded on demand), Vitest with MSW and axe, Oxlint | Fast build, typed API client, type-aware and accessibility linting |
| Quality | pytest (386 tests), Ruff lint and format, GitHub Actions | |
| Local infrastructure | Docker Compose (`pgvector/pgvector:pg16`) | |

## 15. Key decisions and alternatives considered

| Decision | Alternatives considered | Why this one | Revisit when |
| --- | --- | --- | --- |
| **Hosted voice agent on Sarvam Voice Agents** (9 Dec 2026) | Own pipeline on LiveKit Agents with Sarvam STT, LLM and TTS | No agent workers or SIP trunk to run; one vendor for Indian telephony and speech | Per-sentence grounding, latency measurement or cost at scale need control of the pipeline |
| **Agent reaches the platform over HTTP with a per-call token** | Database credentials in the agent | A compromised agent sees one call at most | Never |
| **A jobs table instead of Temporal** | Temporal from day one | Fewer moving parts for the MVP; idempotency keys and leases give the needed guarantees | Multi-step sagas or volume beyond one database |
| **pgvector hybrid search** | A separate vector database | One store, one transaction, RLS applies to vectors too | Corpus beyond a few million chunks per region |
| **Row-level security plus composite keys** | Application-only filtering; database per tenant | Defence in depth at low operational cost | A customer needs physical isolation |
| **Rules engine around a model for WhatsApp** | Free-form model replies | Taps and STOP never reach the model; actions go through tested code | |
| **At-most-once WhatsApp sends** | At-least-once with provider de-duplication | A duplicate message to a parent is worse than a rare unknown delivery | Provider offers idempotency keys |
| **Voices as logical names** (`asha_en`) | Vendor speaker ids in campaign data | A vendor change leaves campaign data alone | |
| **Polling dialler** | Event-driven scheduler | Simple, restart-safe, all state in Postgres | Sub-second scheduling or > 300 concurrent calls |
| **Data events written by database triggers; webhooks carry ids only** | Events emitted from application code; full objects in webhooks | A trigger cannot be forgotten by a new code path; an id-only webhook cannot leak personal data | Partner apps need push of full objects |
| **Redis as an optional, fail-open cache of approved knowledge only** | No cache; a semantic cache | Exact matches on immutable sets never go stale and hold no personal data | `cache stats` shows low hit rates on reworded questions |
| **Platform admins inside the same console and database, under read-only cross-tenant policies** | A separate admin service with its own database | One codebase; writes still run under the workspace's own row-level security | A regulator or customer requires separation of duties |

## 16. Risks and open questions

| Risk | Impact | Mitigation |
| --- | --- | --- |
| The calling number (+91 80642 71393) is an 080 landline, neither 140- nor 1600-series | Calls rely on the series waiver for the platform's number (12 December 2026), and its declaration reference is a placeholder | Legal advice on the waiver, then the real DLT declaration reference; or a declared 140- or 1600-series number |
| No figure check while the hosted agent speaks | An unsourced figure can reach a caller | Built: every spoken figure is checked against its sources after the call, and a counsellor gets a review task. It reads Sarvam's English transcript, so its false-alarm rate is unknown until live calls |
| No answering-machine detection result from Sarvam | Machine-answered calls are billed and analysed as connected | Voicemail off in the app; quiet-caller nudges hang up in about 15 s; analyser labels them |
| Transcript is Sarvam's English rendering; turn latency not measured by ReachLoop | Analysis quality in Hindi and Malayalam; latency SLO unverifiable | Measure in Gate 1 calls; request native transcripts |
| Vendor paths never run live | Defects found in Gate 1 | Gate 1 test calls in three languages before pilots |
| DND scrub uses a local table | Promotional calls to registered numbers | Operator scrub adapter and daily re-scrub (**Planned**) |
| WhatsApp assistant's live evaluation has not passed its gate | Regressions on prompt or model change | Run it live and pass the gate before a real number goes live; native-speaker review of its Hindi and Malayalam cases |
| Webhooks and the data API have had no outside integrator | Integration defects found by the first school | A pilot workspace's CRM team builds against `DOCS/reference/data-api.openapi.json` and a test endpoint |
| Cost lines are estimates | Margin unknown | Reconcile `costs/rate_card.yaml` with first invoices |

Open questions are tracked in [Decisions and known gaps](../reference/decisions-and-known-gaps.md) and in the [technical design](../).

## 17. Glossary

| Term | Meaning |
| --- | --- |
| Workspace | One customer institution; the unit of tenancy, billing and encryption |
| Campaign version | An immutable, published snapshot of a campaign's five parts |
| Run | An approved period of calling for a campaign version |
| Call attempt | One dial of one contact |
| Outcome | The analyser's (or a reviewer's) label for a connected call |
| Playbook | Outcome-driven follow-up steps: messages, tasks, recalls |
| Journey | Everything that happens to one contact in one campaign |
| Journey job | One durable unit of post-call work with an idempotency key |
| Knowledge pack | The approved fact sheet and passages a call may use |
| 140 / 1600 series | Indian number series for promotional and regulated service calls |
| DND | India's Do Not Disturb registry |
| Service window | WhatsApp's 24 hours after a person's last message, when free-form replies are allowed; playbook steps then go out free as session messages |
| Inbound line | The platform's number answered by one workspace's campaign agent |
| Data key | A read-only, scoped, expiring `rld_` key for a workspace's own systems |
| Data event | A row in the change feed, written by a trigger with each change to shared data |
| Platform hold | A suspended workspace, or calls or WhatsApp paused for every workspace |
