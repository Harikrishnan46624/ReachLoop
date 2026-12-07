# ReachLoop

AI voice agents call every contact on a list in their own language, label each call with an outcome, and send the right follow-up on WhatsApp. The product and technical design are in [DOCS/](DOCS/).

## Status: Phase 1, Foundations (weeks 1–4)

The roadmap in the technical design has four phases. This repository is at the start of the first.

| Phase 1 item | State |
| --- | --- |
| Data model | Done: every entity in the design, with row-level security per workspace |
| Contact imports | Done: CSV and Excel upload, column mapping, E.164 numbers, de-duplication, minor flag, DND and opt-out checks |
| Compliance checks | Done: calling windows, retry bands, 7-day enquiry clock, DND, opt-out, caller-ID series, publish gate |
| Voice spike for Gate 1 (test calls in 3 languages inside the latency budget) | Not started: needs LiveKit, Sarvam and SIP trunk accounts |
| Two SIP trunks signed, caller IDs declared | Business task, outside the code |

## Run it locally

You need Docker and Python 3.12.

```powershell
docker compose up -d postgres          # PostgreSQL 16 with pgvector, on port 5434

cd backend
py -3.12 -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
copy .env.example .env                 # then fill in the two keys, as the file explains
.venv\Scripts\alembic upgrade head
.venv\Scripts\python -m reachloop.cli create-workspace --name "Greenfield Academy"
.venv\Scripts\uvicorn reachloop.api.app:create_app --factory --reload
```

The last command but one prints an owner API key, shown only once. Open http://127.0.0.1:8000/docs and authorise with `Bearer <key>`.

A first session through the API:

1. `POST /v1/campaigns` with `{"name": "2027-28 intake"}` creates a draft from the Admissions template.
2. `POST /v1/contact-imports` (multipart: `file`, `campaign_id`) returns a suggested column mapping.
3. `POST /v1/contact-imports/{id}/commit` with the mapping returns a report of every rejected or duplicate row.
4. `GET /v1/campaigns/{id}/eligibility` shows how many contacts could be dialled right now, and why the rest cannot.
5. `POST /v1/campaigns/{id}/versions/1/publish` lists everything still missing: institution name, A2P declaration, a declared 140-series caller ID, an approved knowledge set and approved WhatsApp templates.

## Tests

```powershell
cd backend
.venv\Scripts\pytest                   # 172 tests
.venv\Scripts\ruff check src tests migrations
```

Unit tests need nothing. Integration tests run against the `reachloop_test` database in the Compose service and skip if it is down. They check that the database itself enforces workspace isolation and append-only history, and they drive the whole import-to-publish flow over HTTP.

## Layout

```
docker-compose.yml          PostgreSQL with pgvector for development
infra/postgres/init.sql     Creates the restricted application role and the test database
backend/
  migrations/               Alembic: 0001 schema, 0002 row-level security, grants, append-only triggers
  src/reachloop/
    domain/                 Pure rules with no I/O, so every rule is unit-tested
      compliance/           Legal and campaign windows in IST, retry bands, dial eligibility
      campaigns/            The five-part CampaignSpec, outcome JSON Schema, publish checks, templates
      imports/              File reader, column mapping, row cleaning, minor flag
      phone.py languages.py
    templates/admissions/   The launch template as YAML; a new industry is a new file
    db/                     SQLAlchemy models and workspace-scoped sessions
    services/               Use cases: imports, campaigns, opt-outs, workspaces
    api/                    FastAPI app and the v1 routes
    security/crypto.py      Per-workspace data keys, field encryption, phone and API-key hashing
    cli.py                  Admin commands: create workspaces and API keys
  tests/unit, tests/integration
```

## Where each rule is enforced

| Rule | Where |
| --- | --- |
| Calls start 09:00–21:00 IST, with room to finish before 21:00 | `domain/compliance/windows.py`, checked in `eligibility.py` |
| A campaign window can only narrow the legal window | `CallingRules` validation |
| 7 days of contact after a verifiable enquiry, unless explicit consent exists | `eligibility.py`; each import row is stored as a consent record with its proof |
| DND and sector blocking for promotional campaigns; results older than 24 hours are not trusted | `eligibility.py`; imports record the DND status |
| One opt-out blocks every channel; it is never deleted | `services/opt_outs.py`; the database role has no DELETE on `opt_outs` |
| 140-series numbers for promotional campaigns, 1600-series for service; caller IDs must be declared | Publish checks and dial eligibility |
| AI disclosure and recording notice open every call, spoken verbatim | The template's `disclosure.opening`, required for every persona language |
| Children: the agent speaks only to a parent | `subject_is_minor` from date of birth, then grade, then the template default |
| Tenant isolation | Row-level security on every table, plus composite `(workspace_id, id)` foreign keys |
| Phone numbers encrypted; lookups by keyed hash | `security/crypto.py`; uploads are encrypted before storage |
| Published versions and audit events cannot change | Database triggers, and no UPDATE or DELETE grant |

## Decisions to review

- **Python and FastAPI for the control plane**, so it shares code and models with the LiveKit Agents worker and the Temporal workers.
- **Embeddings are 1024-wide**, which fits multilingual models such as BGE-M3. Choosing an embedding model of another width needs a migration.
- **Voices are logical names** (`asha_en`). The agent will map them to vendor speakers, so a vendor change leaves campaign data alone.
- **The Hindi and Malayalam opening lines** in the Admissions template need review by native speakers before the pilot.
- **Service campaigns** also keep to 09:00–21:00 as a conservative default.
- **Students count as minors** in the Admissions template unless a date of birth shows they are 18 or older.

## Known gaps before any real call

- **DND scrub:** `TableDndRegistry` reads a local table and treats an unknown number as not registered. It must be replaced by the operator scrub and a daily re-scrub job.
- **Production adapters:** the app refuses to start with `REACHLOOP_ENV=prod` until KMS key wrapping and Mumbai-region object storage exist.
- **Idempotency-Key header:** not implemented generically yet. Import commit and opt-out are naturally idempotent.
- **Knowledge ingestion and fact-sheet approval:** not built; the tables exist. Publishing needs an approved knowledge set, so today one is created directly in the database.
- **WhatsApp template status:** an admin sets it by hand until the provider sync exists.

## Next

1. Gate 1 voice spike: a LiveKit Agents worker with Sarvam speech-to-text, language model and text-to-speech placing outbound SIP test calls in English, Hindi and Malayalam, measuring turn latency against the 900 ms p50 target.
2. DND scrub adapter and daily re-scrub.
3. Knowledge ingestion, hybrid retrieval and fact-sheet approval.
