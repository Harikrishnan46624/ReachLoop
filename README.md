# ReachLoop

AI voice agents call every contact on a list in their own language, label each call with an outcome, and send the right follow-up on WhatsApp. The product and technical design are in [DOCS/](DOCS/).

## Status: Phase 2, MVP loop, built; Gate 2 open

The roadmap in the technical design has four phases. Phases 1 and 2 are built, and every part that does not need a vendor account is tested. The voice agent, the SIP dialler and the WhatsApp adapter are written against the vendors' real SDKs and APIs, but they have not yet placed a call or sent a message, because those accounts do not exist yet.

| Phase 1 item | State |
| --- | --- |
| Data model | Done: every entity in the design, with row-level security per workspace |
| Contact imports | Done: CSV and Excel upload, column mapping, E.164 numbers, de-duplication, minor flag, DND and opt-out checks, WhatsApp opt-in column |
| Compliance checks | Done: calling windows, retry bands, 7-day enquiry clock, DND, opt-out, caller-ID series, publish gate |
| Voice spike for Gate 1 (test calls in 3 languages inside the latency budget) | Ready to run, not run: needs a working Sarvam key and an outbound SIP trunk in LiveKit |
| Two SIP trunks signed, caller IDs declared | Business task, outside the code |

| Phase 2 item | State |
| --- | --- |
| Agent, answering-machine detection, tools | Built: LiveKit Agents worker with Sarvam speech-to-text, model and text-to-speech; answering-machine detection; eight tools validated and logged by the agent API; figure grounding on every sentence; dialler with run approval, pacing, retries and credit checks. Not yet exercised on a live call |
| Analyser, playbook | Done: model gateway, versioned prompt, analyser with schema and evidence checks, review queue, playbook planner, journey worker |
| Knowledge | Done: document upload (PDF, Word, Excel, CSV, text), chunking, embeddings, hybrid search, fact-sheet drafting with a figure check, human approval |
| WhatsApp, tasks | Built: Cloud API adapter, template sync, signed webhooks, delivery statuses, inbound replies (STOP, call me back, free text), opt-in captured at import or on the call. Counsellor tasks done. Not yet connected to a real number |
| Billing and reporting | Done: prepaid credits at ₹5 per connected minute, per-second billing, campaign funnel, CSV export; cost to serve recorded for every step and rolled up per journey and campaign |
| Evaluation suite | Built: analyser (18 labelled calls), retrieval (20 questions) and conversation (8 situations × 3 languages) evaluations with release gates. Offline modes pass and run in CI; the live runs need a working Sarvam key |
| Gate 2: evaluation passes, legal review | Open: needs the live evaluation runs, native-speaker review and the legal sign-off |

### What Gate 2 still needs

These need accounts or people, not code:

1. **A working Sarvam API key**, then the live evaluations: `python -m reachloop.evals.conversations`, `python -m reachloop.evals.call_analysis` and, with a BGE-M3 embeddings server, `python -m reachloop.evals.retrieval`. Review the analyser's mistakes, then write its baseline with `--write-baseline`.
2. **An outbound SIP trunk in LiveKit** on Indian numbers declared for the campaign (140-series for promotional, 1600-series for service), its id in `REACHLOOP_LIVEKIT_SIP_TRUNK_IDS`; then the Gate 1 test calls in English, Hindi and Malayalam, measuring turn latency against the 900 ms p50 target.
3. **A WhatsApp Business number** on the Cloud API or a provider with the same API, with the follow-up templates approved.
4. **Native-speaker review** of everything written in Hindi and Malayalam: the opening lines in the Admissions template, the STOP and "call me back" phrases in `domain/replies.py`, the counsellor and farewell lines in `agent/behaviour.py`, the conversation scenarios and the Hindi and Malayalam analyser cases. Listen to the chosen voices in `agent/voices.yaml` on narrowband calls.
5. **Legal review**, including whether a "call me back" reply on WhatsApp counts as consent for a call after the 7-day enquiry window, and the AI disclosure wording.

## Run it locally

You need Docker and Python 3.12.

```powershell
docker compose up -d postgres          # PostgreSQL 16 with pgvector, on port 5434
copy .env.example .env                 # fill in the two required keys; everything else is optional

cd backend
py -3.12 -m venv .venv
.venv\Scripts\pip install -e ".[dev,agent]"   # "agent" adds the LiveKit and Sarvam SDKs
.venv\Scripts\alembic upgrade head
.venv\Scripts\python -m reachloop.cli create-workspace --name "Greenfield Academy"
.venv\Scripts\python -m reachloop.cli top-up --workspace <id> --amount 500 --ref dev-1
```

Then run each process in its own terminal:

| Process | Command | What it does |
| --- | --- | --- |
| API | `.venv\Scripts\uvicorn reachloop.api.app:create_app --factory --reload` | The v1 API, the agent API and the WhatsApp webhook |
| Worker | `.venv\Scripts\python -m reachloop.worker` | Analyses calls, runs playbook steps, sends WhatsApp messages |
| Dialler | `.venv\Scripts\python -m reachloop.dialler` | Picks due contacts for running campaigns and dispatches one agent job per call |
| Agent | `.venv\Scripts\python -m reachloop.agent.livekit_worker start` | The voice agent; one LiveKit job per call |

`create-workspace` prints an owner API key, shown only once. Open http://127.0.0.1:8000/docs and authorise with `Bearer <key>`. Credit can only be added with the `top-up` command, after payment; no API key can add credit to its own workspace.

Each process runs safely with no vendor settings. With no Sarvam key, every analysis falls back to human review after its retries. With `REACHLOOP_WHATSAPP_MODE=recording`, the worker records messages instead of sending them. With no LiveKit variables, the dialler records its jobs and places no call. The dialler and the agent read `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` and the Sarvam key from the environment or from `.env`. Settings come from the environment first, then from `.env` at the repository root or in `backend/` (the one in `backend/` wins where both set a value). The API, the worker and the dialler refuse to start with `REACHLOOP_ENV=prod` until production key management and object storage exist.

## A campaign end to end

1. `POST /v1/campaigns` with `{"name": "2027-28 intake"}` creates a draft from the Admissions template.
2. `POST /v1/contact-imports` (multipart: `file`, `campaign_id`) returns a suggested column mapping; `POST /v1/contact-imports/{id}/commit` with the mapping returns a report of every rejected or duplicate row.
3. `POST /v1/knowledge-sets`, then upload the prospectus and fee sheet to `/documents`. `/fact-sheet/generate` drafts the facts the agent may state; a fact whose figures are not in its source passage is dropped. A person checks and edits them (`PUT /fact-sheet`) and approves the set (`/approve`). Calls use only approved knowledge.
4. `POST /v1/visit-slots` opens campus-visit slots with a capacity; the agent books only these.
5. Register a caller ID (`POST /v1/caller-ids`), connect WhatsApp (`PUT /v1/whatsapp-account`, `POST /v1/whatsapp-templates/sync`), and set `knowledge.knowledge_set_id` and `caller_id_ids` in the campaign draft (`PATCH /v1/campaigns/{id}/draft`).
6. `POST /v1/campaigns/{id}/versions/1/publish` freezes the version, or lists everything still missing.
7. `POST /v1/campaigns/{id}/runs` starts calling. This is the approval step, audited with the caller's identity; it checks the declared caller ID, approved knowledge, voices for every language and a credit balance above the minimum.
8. The dialler places calls inside the legal and campaign windows, newest enquiries and requested callbacks first, and retries unanswered calls in the next time band. Pause, resume or stop with `/runs/current/{action}`.
9. `GET /v1/campaigns/{id}/analytics` shows the funnel from contacts to booked visits, with spend and cost per booked visit; `/export.csv` gives one row per contact with masked numbers.

## During a call

1. The dialler opens a call attempt, signs a token that works only for that attempt and expires shortly after the call's hard stop, and dispatches a LiveKit job with the attempt id, the token and the agent API's URL. The agent holds no database credentials.
2. The agent fetches its context from `GET /v1/agent/attempts/{id}/context`: instructions from the prompt `voice_agent@1.0.0`, the approved knowledge pack, the verbatim opening line, voices, tools, time limits and SIP trunks. Every context read is audited.
3. It starts answering-machine detection and places the SIP call, trying the fallback trunk if the primary fails. A machine or voicemail is hung up on without a message.
4. With a person on the line it speaks the AI disclosure and recording notice verbatim, then converses. Each sentence the model writes is checked before it is spoken: a figure that is not in the knowledge pack, the call context or a tool result is replaced with "a counsellor will confirm".
5. Tool calls go to `POST /v1/agent/attempts/{id}/tools/{name}`, which validates the arguments against a strict schema, applies the rules and logs the call:

| Tool | Rule |
| --- | --- |
| `lookup_knowledge` | Hybrid search over the approved set with a 1-second budget; nothing found creates a counsellor task with the question |
| `list_visit_slots` | Open slots at least 2 hours ahead, at most 3 |
| `book_visit` | Only a slot from the last list, within capacity, once per call |
| `schedule_callback` | Within 14 days and inside the calling windows |
| `switch_language` | Only to a language the campaign offers; speech recognition and voice switch with it |
| `mark_do_not_call` | Blocks the number on every channel |
| `record_whatsapp_opt_in` | Records consent with the call as proof |
| `end_call` | Says goodbye and hangs up |

6. The agent wraps up at the soft time limit and hangs up at the hard limit, then reports one result to `POST /v1/agent/attempts/{id}/result` with the transcript, tool log, latency and token, audio and character usage. If the agent API is down it retries; if the result is rejected it reports a minimal fallback, so a call is never lost.
7. The control plane records the result, charges connected seconds at ₹5 a minute (billed per second, rounded up to the paisa), and stores the usage. A charge is keyed on the attempt, so a repeated report never charges twice.

The dialler also sweeps attempts with no result after 10 minutes as platform failures, pauses a run when credit runs out, and pauses it when more than 2% of at least 50 answered calls opt out.

## After a call

1. A connected call queues an `analyse_call` job. The worker fills in the prompt `call_analyser@1.0.0`, asks the model for JSON in the campaign's outcome schema, checks the answer against the schema and then against the template's evidence rules, and asks for one repair if either check fails.
2. A valid outcome at or above the template's confidence threshold starts the playbook. Any other outcome goes to the review queue, and its follow-ups wait for a person.
3. Each playbook step is a row in `journey_jobs` with its own idempotency key. Steps send WhatsApp templates, create counsellor tasks, schedule recalls or stop calling.
4. WhatsApp webhooks are checked against the app secret's signature and stored encrypted before processing, so a redelivered event changes nothing. Delivery statuses update the message. Replies are handled by rules with no model: STOP and its Hindi and Malayalam forms block the number everywhere, "call me back" books a callback, and any other text becomes a counsellor task.

## Cost to serve

Every vendor cost is a line in `usage_records`, written in the same transaction as the work it pays for. Each line names its journey (campaign and contact) and its step (the call attempt, the journey job, or both for an analysis):

| Step | Lines |
| --- | --- |
| A dial, answered or not | Speech-to-text; text-to-speech per voice model; the in-call model; LiveKit agent session, SIP leg and noise cancellation (ringing included); the SIP trunk (answered time) |
| A knowledge lookup during the call | The query's embedding |
| `analyse_call` | Each billed model request, retries included |
| A WhatsApp playbook step | The message |
| Knowledge-set work (no journey) | Document embeddings, staff searches, fact-sheet drafting |

Token prices sit in `llm/models.yaml`; every other price is in `costs/rate_card.yaml`, taken from the technical design's pilot cost model. Each line keeps its quantity, unit and the version of the price list that priced it, so it can be re-priced later, for example at self-hosted LiveKit rates. Give a price list a new version when a price changes.

These are the platform's own figures (vendor prices and margin), so the workspace API does not expose them; the operator reads them with the CLI, as the schema owner:

```powershell
.venv\Scripts\python -m reachloop.cli costs summary --campaign <id>                   # totals, unit costs, cost by kind and by step
.venv\Scripts\python -m reachloop.cli costs journey --campaign <id> --contact <id>    # one journey, step by step, line by line
.venv\Scripts\python -m reachloop.cli costs export --level steps --out steps.csv      # lines, steps, journeys or campaigns
```

`--workspace`, `--campaign`, `--since` and `--until` narrow an export. Exports carry ids, never names or phone numbers. Each journey and campaign row puts the cost beside what the workspace was charged and the margin. The campaign's cost per connected minute (every line but WhatsApp, divided by answered minutes) is the design's cost-to-serve measure: about ₹3.85 in the pilot setup, with a target of ₹2.5 or less at scale.

## API

| Area | Routes |
| --- | --- |
| Campaigns | `/v1/templates`, `/v1/campaigns`, `/draft`, `/versions/{n}/publish`, `/eligibility` |
| Contacts | `/v1/contact-imports`, `/commit`, `/v1/opt-outs` |
| Running | `/v1/campaigns/{id}/runs`, `/runs/current/{pause,resume,stop}`, `/v1/credits` |
| Knowledge | `/v1/knowledge-sets`, `/documents`, `/fact-sheet/generate`, `/fact-sheet`, `/approve`, `/revise`, `/search` |
| Visits | `/v1/visit-slots`, `/v1/visit-bookings` |
| Results | `/v1/calls/{id}`, `/transcript` (audited), `/v1/review-queue`, `/v1/outcomes/{id}/review`, `/v1/tasks` |
| Reporting | `/v1/campaigns/{id}/analytics`, `/export.csv` (audited) |
| Workspace | `/v1/workspace`, `/v1/caller-ids`, `/v1/whatsapp-account`, `/v1/whatsapp-templates`, `/sync` |
| Agent (per-call token) | `/v1/agent/attempts/{id}/context`, `/tools/{name}`, `/result` |
| Webhooks | `GET` and `POST /v1/webhooks/whatsapp` |

## Tests, CI and evaluations

```powershell
cd backend
.venv\Scripts\pytest                   # 310 tests
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
.venv\Scripts\alembic check            # the migrations match the models
```

Unit tests need nothing. Integration tests run against the `reachloop_test` database in the Compose service and skip if it is down. They check that the database itself enforces workspace isolation and append-only history, and drive whole flows over HTTP: import to publish; the post-call loop (hot lead, low-confidence review, unanswered retries, do-not-call, a model outage); and the MVP loop (run approval, dialler, every agent tool, billing, analytics and export, stale attempts, dispatch failures, running out of credit, WhatsApp webhooks and template sync, knowledge approval and search, cross-workspace isolation).

`.github/workflows/ci.yml` runs lint, the migration check, an import check of the agent worker, every test and the offline evaluations on each push and pull request.

| Evaluation | Offline (CI, free) | Live (by hand) | Live gate |
| --- | --- | --- | --- |
| Analyser: `reachloop.evals.call_analysis` | `--oracle` checks the 18 labelled calls and the scoring | Runs the analysis model | Label accuracy ≥ 90%, no invalid answer, no more than 1 point below `baseline.json` |
| Retrieval: `reachloop.evals.retrieval` | `--offline` with the hashing embedder; also an integration test | Needs the BGE-M3 embeddings server | Recall@3 ≥ 0.9, p95 ≤ 300 ms |
| Conversations: `reachloop.evals.conversations` | `--oracle` checks the scenarios and the simulated control plane | Runs the voice agent's model with the production prompt, knowledge pack and tool schemas | ≥ 90% of scenarios pass, no unsourced figure, ≤ 5% invalid tool calls, ≤ 10% replies over 60 words |

Run the live evaluations on every change to a prompt, a model, a template or the retrieval settings. They spend model credit and print the cost. The conversation evaluation stops at once if the provider rejects the key. Each conversation scenario fixes the caller's lines and checks the tools called and avoided, that the call ends when it should, the figures stated and the length of every reply. The scenarios cover a visit booking, a fee in the knowledge pack, a fee not in it, a callback, do-not-call, a wrong number, a language switch and a prompt injection, each in English, Hindi and Malayalam.

## Layout

```
docker-compose.yml          PostgreSQL with pgvector for development
infra/postgres/init.sql     Creates the restricted application role and the test database
.github/workflows/ci.yml    Lint, migrations, tests and offline evaluations
backend/
  migrations/               Alembic: 0001 schema, 0002 row-level security, 0003 post-call loop, 0004 MVP loop,
                            0005 journey costs
  evals/                    Datasets and gates: call_analysis/, retrieval/, conversations/
  src/reachloop/
    domain/                 Pure rules with no I/O, so every rule is unit-tested
      compliance/           Legal and campaign windows in IST, retry bands, dial eligibility
      campaigns/            The five-part CampaignSpec, outcome JSON Schema, publish checks, templates
      calls/                Transcript format, evidence rules, call results and retry outcomes
      imports/              File reader, column mapping, row cleaning, minor flag
      followups.py          Playbook planning, WhatsApp send checks, message window
      grounding.py          Which figures a sentence states and which a source supports
      replies.py            Inbound WhatsApp reply rules
    agent/                  The voice agent: tool schemas, behaviour and grounding, agent API client,
                            LiveKit worker, voice map
    knowledge/              Document parsing, chunking, embeddings, hybrid search, fact sheets
    channels/               WhatsApp Cloud API adapter and the recording stand-in
    llm/                    Model registry (models.yaml), providers, gateway with retries and fallbacks
    costs/                  The rate card (rate_card.yaml): vendor prices for everything but model tokens
    prompts/                Versioned prompts as YAML, one folder per prompt
    analysis/               The call analyser
    evals/                  Evaluation runners
    db/                     SQLAlchemy models and workspace-scoped sessions
    services/               Use cases: imports, campaigns, runs and the dialler, agent calls, calls,
                            journeys, reviews, knowledge, WhatsApp, billing, analytics, opt-outs,
                            usage lines and cost analysis
    api/                    FastAPI app: the v1 routes, the agent API and webhooks
    security/               Per-workspace data keys, field encryption, hashing, per-call agent tokens
    cli.py worker.py dialler.py   Admin commands; the journey worker; the dialler loop
  tests/unit, tests/integration
```

## Where each rule is enforced

| Rule | Where |
| --- | --- |
| Calls start 09:00–21:00 IST, with room to finish before 21:00 | `domain/compliance/windows.py`, checked in `eligibility.py` before every dial |
| A campaign window can only narrow the legal window | `CallingRules` validation |
| 7 days of contact after a verifiable enquiry, unless explicit consent exists | `eligibility.py`; each import row is stored as a consent record with its proof |
| DND and sector blocking for promotional campaigns; results older than 24 hours are not trusted | `eligibility.py`; imports record the DND status |
| One opt-out blocks every channel; it is never deleted | `services/opt_outs.py`; the database role has no DELETE on `opt_outs` |
| 140-series numbers for promotional campaigns, 1600-series for service; caller IDs must be declared | Publish checks, run approval and dial eligibility |
| A person approves every run | `POST /v1/campaigns/{id}/runs`, audited with the caller's identity |
| AI disclosure and recording notice open every call, spoken verbatim | The template's `disclosure.opening`, required for every persona language; the agent speaks it before the model runs |
| Children: the agent speaks only to a parent | `subject_is_minor` from date of birth, then grade, then the template default; in the call context |
| The agent states only approved facts | Approved knowledge only; every sentence's figures checked against the pack, the call context and tool results (`agent/behaviour.py`) |
| What a caller says cannot instruct the agent or the analyser | Tool arguments validated against strict schemas and checked again by the agent API; both prompts treat the caller as data; injection cases in both evaluations |
| A call's token reaches only that call | `security/agent_tokens.py`; the agent API rejects other attempts |
| Calling stops without credit or on an opt-out spike | The dialler pauses the run and audits why |
| WhatsApp only with an opt-in, an approved template and no opt-out | `send_blocks` in `domain/followups.py`, checked again just before each send |
| WhatsApp messages go out 09:00–21:00 IST, at most 3 per contact in 24 hours | `domain/followups.py`; a message outside the window waits for the next one |
| Webhooks come from the provider | `X-Hub-Signature-256` checked with the app secret before anything is stored |
| An outcome below the confidence threshold, or without the evidence its label needs, never triggers follow-ups by itself | `domain/calls/analysis.py`, `analysis/call_analyser.py`; it waits in the review queue |
| Every transcript read and export is audited | `GET /v1/calls/{id}/transcript`, `GET /v1/campaigns/{id}/export.csv` |
| Tenant isolation | Row-level security on every table, plus composite `(workspace_id, id)` foreign keys |
| Phone numbers encrypted; lookups by keyed hash | `security/crypto.py`; uploads, transcripts, WhatsApp tokens and webhook bodies are encrypted before storage |
| Published versions, audit events, tool logs and the credit ledger cannot change | The application role has no UPDATE or DELETE grant on them; triggers also guard versions, audit events and tool logs |

## Decisions to review

- **Python and FastAPI for the control plane**, so it shares code and models with the LiveKit Agents worker.
- **The agent calls the control plane over HTTP** with a per-call token instead of reaching the database, so a compromised agent process can see one call at most.
- **Embeddings are 1024-wide**, which fits multilingual models such as BGE-M3. Choosing an embedding model of another width needs a migration. The hashing embedder is a development stand-in and is refused in production.
- **Hybrid retrieval**: vector and full-text search merged by reciprocal rank fusion, with an optional reranker. If embedding the question takes longer than its budget during a call, the search falls back to full text.
- **Voices are logical names** (`asha_en`), mapped to Sarvam speakers in `agent/voices.yaml`, so a vendor change leaves campaign data alone. Malayalam uses Bulbul v3, which has a Malayalam voice.
- **The in-call model is `sarvam-105b-conversations`; the analyser and fact-sheet model is `sarvam-105b`**, set in `llm/models.yaml` with their prices. The prices are introductory until 2026-12-31. Changing a model or a prompt means a new entry or version and a passing evaluation.
- **A jobs table instead of Temporal, for now.** `journey_jobs` holds every analysis and playbook step with an idempotency key; workers lease due jobs with `FOR UPDATE SKIP LOCKED` and retry with backoff, and a job that fails 8 times is dead-lettered and audited. The dialler is a polling loop for the same reason. Both map onto Temporal when the volume calls for it.
- **WhatsApp sends are at most once.** A message row is written before the provider is called; if the worker dies mid-send the message is marked `delivery_unknown` rather than sent twice.
- **Failed calls are retried after 2 minutes**; unanswered calls wait for the next time band.
- **Reviewers are held to the outcome schema, not to the evidence rules**, because a person may know something the transcript does not show.
- **An analysis that fails after 5 attempts** is stored as `unanalysed` and sent to review, so a model outage delays follow-ups but never loses a call.
- **The Hindi and Malayalam text** throughout is a draft until native speakers review it (see "What Gate 2 still needs").
- **Service campaigns** also keep to 09:00–21:00 as a conservative default.
- **Students count as minors** in the Admissions template unless a date of birth shows they are 18 or older.

## Known gaps before any real call

- **Never run live:** the LiveKit worker, the SIP dialling path, answering-machine detection and the WhatsApp Cloud API adapter are written against the vendors' SDKs and documented APIs and tested with fakes. Expect fixes during the Gate 1 test calls.
- **DND scrub:** `TableDndRegistry` reads a local table and treats an unknown number as not registered. It must be replaced by the operator scrub and a daily re-scrub job.
- **Production adapters:** the API, worker and dialler refuse to start with `REACHLOOP_ENV=prod` until KMS key wrapping and Mumbai-region object storage exist.
- **Embeddings server:** production retrieval needs an OpenAI-compatible embeddings server with BGE-M3, and the retrieval evaluation's live gate must pass on it.
- **No evaluation baselines:** the analyser's `baseline.json` and the first live conversation and retrieval reports come from the first live runs.
- **Idempotency-Key header:** not implemented generically. Imports, opt-outs, bookings, charges and agent results are idempotent by design.
- **Tasks are workspace-wide:** they are not yet assigned to a counsellor.
- **No web app in CI:** the checks cover the backend only.
- **Cost lines are estimates until invoices arrive:** the SIP trunk rate is assumed (₹0.50 a minute) pending quotes, and LiveKit and trunk time is measured by the agent, not read from the vendors' bills. Reconcile both against the first invoices, then correct `costs/rate_card.yaml`.

## Next

1. Get a working Sarvam key, an outbound SIP trunk and a WhatsApp number; run the Gate 1 test calls and the live evaluations.
2. Native-speaker review and legal sign-off for Gate 2.
3. DND scrub adapter and daily re-scrub; KMS and object storage adapters; the embeddings server.
4. Phase 3 pilots: grow the evaluation sets from reviewed pilot calls.
