# ReachLoop workflows and flowcharts

| | |
| --- | --- |
| Status | Living document; matches the code on `dev` as of 16 December 2026 |
| Audience | Engineers implementing or debugging a flow; reviewers checking where a rule runs |
| Companion documents | [System architecture](01-system-architecture.md) · [Implementation and deployment](03-implementation-and-deployment.md) |

Every diagram names the module that implements it, so a diagram and its code can be checked side by side. Diagrams are Mermaid and render on GitHub and in VS Code.

## Contents

1. [End-to-end journey](#1-end-to-end-journey)
2. [Campaign lifecycle](#2-campaign-lifecycle)
3. [Contact import](#3-contact-import)
4. [Knowledge ingestion and approval](#4-knowledge-ingestion-and-approval)
5. [Publish and run approval](#5-publish-and-run-approval)
6. [Dialler tick](#6-dialler-tick)
7. [During a call](#7-during-a-call)
8. [Knowledge search and the cache](#8-knowledge-search-and-the-cache)
9. [Incoming calls](#9-incoming-calls)
10. [Call result, billing and retries](#10-call-result-billing-and-retries)
11. [Post-call analysis](#11-post-call-analysis)
12. [Planning follow-ups: delays and conditions](#12-planning-follow-ups-delays-and-conditions)
13. [Journey jobs](#13-journey-jobs)
14. [Sending a WhatsApp follow-up](#14-sending-a-whatsapp-follow-up)
15. [Inbound WhatsApp](#15-inbound-whatsapp)
16. [The WhatsApp assistant](#16-the-whatsapp-assistant)
17. [Data events and webhooks](#17-data-events-and-webhooks)
18. [Platform holds: suspending and pausing](#18-platform-holds-suspending-and-pausing)
19. [Personal data flow](#19-personal-data-flow)

---

## 1. End-to-end journey

### Contact journey map

[![ReachLoop contact journey from enquiry to campus visit](diagrams/reachloop-contact-journey.png)](diagrams/reachloop-contact-journey.png)

Eight stages across six swimlanes (contact, institution staff, voice agent, platform, WhatsApp, the school's own systems). The 23 numbered steps follow the main path; dashed orange paths loop back to the dialler. A contact can also start by calling the school's line (step 1b). The two strips underneath show the rules checked and the records written at each stage. Open the [SVG](diagrams/reachloop-contact-journey.svg) to zoom.

Staff see the same journey for one person in the console: **People** opens a contact's timeline of calls (with transcripts), WhatsApp messages, follow-ups and tasks across every campaign (`GET /v1/contacts/{id}`), and **Calls** lists every call (`GET /v1/calls`).

### The loop in brief

The whole loop for one contact, from upload to a booked visit.

```mermaid
flowchart LR
    A["Staff upload<br/>enquiry list"] --> B["Import:<br/>clean, consent,<br/>DND, opt-out"]
    IN["Person calls<br/>the school's line"] --> E
    B --> C["Campaign published<br/>and run approved"]
    C --> D["Dialler checks<br/>eligibility and<br/>places call"]
    D --> E["Voice agent<br/>converses, uses tools"]
    E --> F["Result webhook:<br/>status, seconds,<br/>transcript"]
    F --> G["Bill connected<br/>seconds"]
    F --> FC["Figure check:<br/>unsourced figure,<br/>review task"]
    F --> H["Analyse call:<br/>validated outcome"]
    H -->|"confident"| I["Playbook: steps<br/>with delays and<br/>conditions"]
    H -->|"low confidence"| J["Review queue"]
    J --> I
    I --> K["WhatsApp: free inside<br/>the service window,<br/>else a template"]
    K --> L["Contact replies;<br/>rules or assistant<br/>answer, book visit<br/>or callback"]
    L --> D
    I --> M["Counsellor task<br/>for hot leads"]
    F -.-> X["Data events and<br/>webhooks to the<br/>school's own systems"]
    H -.-> X
    L -.-> X
```

## 2. Campaign lifecycle

`campaigns.status` and `campaign_runs.status`. Implemented in `services/campaigns.py` and `services/dialler.py`.

```mermaid
stateDiagram-v2
    [*] --> draft: POST /v1/campaigns from a template
    draft --> draft: PATCH draft
    draft --> published: publish passes all checks
    published --> running: person approves a run
    running --> paused: pause, credit exhausted, opt-out spike
    paused --> running: resume, re-checked
    running --> completed: every contact done
    running --> published: stop
    paused --> published: stop
    completed --> archived
    published --> archived
```

- Publishing **freezes** the draft as an immutable `campaign_versions` row. The draft stays editable (guarded by a revision number against lost updates) and publishing it again creates the next version; the campaign type cannot change after the first publish. Calls always reference the version they were dialled under.
- A run is the approval step. Starting, pausing, resuming and stopping are audited with the caller's identity.
- A platform admin's hold (a suspended workspace, or calls paused everywhere) does not change a run's status. The dialler simply starts no call while it lasts ([section 18](#18-platform-holds-suspending-and-pausing)).
- Test calls and the inbound line run on archived copies (`[test] <name>`, `[inbound] <name>`), so they never touch the real campaign's versions, contacts or results.

## 3. Contact import

`POST /v1/contact-imports`, then `POST /v1/contact-imports/{id}/commit`. Implemented in `services/contact_imports.py` and `domain/imports/rows.py`.

```mermaid
flowchart TD
    U["Upload CSV or Excel, or type<br/>contacts in, with campaign_id"] --> S["Encrypt and store file"]
    S --> R["Read header and sample rows"]
    R --> M["Suggest column mapping"]
    M --> UI["Staff confirm mapping<br/>and stated enquiry date"]
    UI --> C["Commit"]
    C --> row{"For each row"}
    row --> N{"Valid mobile?<br/>normalise to E.164"}
    N -->|no| REJ["Rejected row<br/>with reason"]
    N -->|yes| D{"Duplicate in file<br/>or campaign?"}
    D -->|yes| DUP["Duplicate row"]
    D -->|no| OO{"On opt-out list?"}
    OO -->|yes| BLK["Imported, blocked"]
    OO -->|no| DND["Record DND status"]
    DND --> MIN["Minor flag:<br/>date of birth, then grade,<br/>then template default"]
    MIN --> CON["Consent record<br/>with proof: enquiry date<br/>or stated date"]
    CON --> WA["WhatsApp opt-in<br/>if the column says so"]
    WA --> OK["Contact enrolled<br/>campaign_contacts: pending"]
    REJ --> REP["Import report"]
    DUP --> REP
    BLK --> REP
    OK --> REP
    REP --> HIST["Batch kept in the<br/>campaign's import history"]
```

Phone numbers are stored encrypted with a keyed hash for lookup. Only student name and mobile are required (template 1.3.0 onward); a row without an enquiry date takes the date the uploader states for the file, or is imported but blocked with `NO_CONSENT`. A campaign takes any number of batches; `GET /v1/campaigns/{id}/contact-imports` lists them.

## 4. Knowledge ingestion and approval

`/v1/knowledge-sets`. Implemented in `services/knowledge.py` and `knowledge/`.

```mermaid
flowchart TD
    A["Create knowledge set<br/>status: draft"] --> B["Upload documents<br/>prospectus, fee sheet"]
    B --> C["Parse, chunk, embed<br/>usage lines recorded"]
    C --> D["Generate fact sheet<br/>sarvam-105b"]
    D --> E{"Each fact's figures<br/>in its source passage?"}
    E -->|no| X["Fact dropped"]
    E -->|yes| F["Draft fact sheet"]
    F --> G["Staff edit<br/>PUT /fact-sheet"]
    G --> H{"Approve?"}
    H -->|yes| I["status: approved<br/>audited; never changes again,<br/>so its searches can be cached"]
    H -->|not yet| G
    I --> J["Usable by campaigns,<br/>calls and the assistant"]
    I --> K["Revise: new draft version"]
    K --> G
    I --> L["status: retired"]
```

## 5. Publish and run approval

Publish: `POST /v1/campaigns/{id}/versions/{n}/publish` (`domain/campaigns/publish_checks.py`). Run: `POST /v1/campaigns/{id}/runs` (`services/dialler.py`).

```mermaid
flowchart TD
    P["Publish requested"] --> c1{"Draft spec valid?<br/>five parts complete,<br/>disclosure for every<br/>persona language"}
    c1 -->|no| FAIL["Refused, with every<br/>missing item listed"]
    c1 -->|yes| c0{"Institution named;<br/>workspace A2P declared;<br/>service type only if regulated"}
    c0 -->|no| FAIL
    c0 -->|yes| c3{"Calling number:<br/>own caller IDs active and declared,<br/>or platform number declared"}
    c3 -->|no| FAIL
    c3 -->|yes| c4{"Series matches type:<br/>140 promotional, 1600 service?<br/>(waived for the platform number<br/>when PLATFORM_CALLER_ANY_SERIES)"}
    c4 -->|no| FAIL
    c4 -->|yes| c5{"Knowledge set attached<br/>and approved? Playbook's<br/>WhatsApp templates approved?"}
    c5 -->|no| FAIL
    c5 -->|yes| PUB["Version frozen<br/>status: published"]

    PUB --> R["Run requested by a person"]
    R --> r0{"Published, and no run<br/>already running or paused?"}
    r0 -->|no| RF["Refused"]
    r0 -->|yes| r1{"Calling number still<br/>active and declared?<br/>Knowledge still approved?"}
    r1 -->|no| RF
    r1 -->|yes| r2{"Voice for every language?"}
    r2 -->|no| RF
    r2 -->|yes| r3{"Credit above minimum?"}
    r3 -->|no| RF
    r3 -->|yes| RUN["Run: running<br/>audit event with actor"]
```

A campaign that attaches caller IDs never falls back to the platform number, even when none of them is active. The series waiver (`REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true`, decided 12 December 2026) applies to the platform's number only; it must still be declared.

## 6. Dialler tick

`python -m reachloop.dialler`, every 2 seconds. Implemented in `services/dialler.py` (`Dialler.tick`) and `domain/compliance/eligibility.py`. Runs come from `dialler_runs()`, which marks those under a platform hold.

```mermaid
flowchart TD
    T["Tick"] --> RUNS["Load running and paused runs<br/>with their platform holds"]
    RUNS --> SW["For every run: sweep attempts<br/>with no result 10 min after<br/>the hard stop: platform failure"]
    SW --> CAP["Platform slots =<br/>min(starts per tick,<br/>300 - live calls)"]
    CAP --> HELD{"Run running, and its<br/>workspace not suspended<br/>and calls not paused?"}
    HELD -->|no| NONE["Start nothing<br/>for this run"]
    HELD -->|yes| EACH{"For each run, in<br/>rotating order"}
    EACH --> CR{"Credit above minimum?"}
    CR -->|no| PA["Pause run, audit"]
    CR -->|yes| OS{"Opt-outs above 2%<br/>of at least 50 answered?"}
    OS -->|yes| PA
    OS -->|no| FREE["Free slots =<br/>min(share, campaign max - live)"]
    FREE --> PICK["Pick due contacts:<br/>requested callbacks first,<br/>then newest enquiries;<br/>skip anyone on a call<br/>in any campaign"]
    PICK --> EL{"Eligible now?"}
    EL --> W1["09:00-21:00 IST and<br/>campaign window,<br/>room to finish"]
    EL --> W2["Retry band unused,<br/>attempts left"]
    EL --> W3["Within 7 days of enquiry<br/>or explicit consent"]
    EL --> W4["Not DND for promotional;<br/>DND result under 24 h"]
    EL --> W5["No opt-out"]
    EL -->|"all pass"| OPEN["Open call_attempt,<br/>sign per-attempt token"]
    EL -->|"any fails"| SKIP["Skip or schedule later"]
    OPEN --> CTX["Build and audit call context:<br/>instructions, knowledge pack,<br/>contact, memory, opening line"]
    CTX --> DISP["Sarvam Instant Outbound:<br/>app, version, caller number,<br/>connection, agent variables"]
    DISP -->|"connection refused"| RETRY["Re-send once"]
    DISP -->|"accepted"| LIVE["Call live"]
    EACH --> DONE{"All contacts done?"}
    DONE -->|yes| COMP["Run completed"]
```

Until all six `REACHLOOP_SARVAM_*` calling settings are set, the dialler records its jobs and places no call.

## 7. During a call

Implemented in `channels/sarvam_voice.py`, `agent/sarvam_tools.py` (runs on Sarvam) and `api/agent_routes.py` with `services/agent_calls.py`.

```mermaid
sequenceDiagram
    autonumber
    participant D as Dialler
    participant S as Sarvam Voice Agents
    participant P as Contact
    participant A as Agent API
    participant DB as PostgreSQL

    D->>DB: open call_attempt, sign token
    D->>S: POST outbounds: app, number, opening line,<br/>call_instructions, attempt id, token
    S->>P: dials
    P-->>S: answers
    S->>P: {{opening_line}}: AI disclosure and<br/>recording notice, verbatim
    loop Each turn, replies kept to about 25 words
        P->>S: speech
        S->>S: speech to text, model, text to speech
        opt Tool needed
            S->>A: POST /v1/agent/tools/{name}<br/>per-attempt token in X-ReachLoop-Token
            A->>A: verify token, validate arguments,<br/>apply rules
            A->>DB: log tool_invocation, apply effect
            A-->>S: result
        end
        S->>P: reply
    end
    S->>A: end_call tool
    S->>P: goodbye, hang up
    S->>A: POST /v1/webhooks/sarvam/calls<br/>status, seconds, transcript, token in metadata
```

| Tool | Rule applied by the API |
| --- | --- |
| `lookup_knowledge` | Hybrid search over the approved set, through the cache, 1 s budget ([section 8](#8-knowledge-search-and-the-cache)); nothing found creates a counsellor task with the question |
| `list_visit_slots` | Open slots at least 2 hours ahead, at most 3 |
| `book_visit` | Only a slot from the last list, within capacity, once per call |
| `schedule_callback` | Within 14 days and inside the calling windows |
| `switch_language` | Only a language the campaign offers |
| `mark_do_not_call` | Blocks the number on every channel |
| `record_whatsapp_opt_in` | Records consent with the call as proof |
| `end_call` | Says goodbye and hangs up even if the API does not answer |

Sarvam's first message must be `{{opening_line}}` in the app: Sarvam has ignored the dialler's first-message override so far. The app's own call-length limit (5 minutes) is the only thing that ends a long call; a result more than 30 seconds past the campaign's hard stop is flagged `over_max_length`.

## 8. Knowledge search and the cache

Used by `lookup_knowledge` during calls and by the WhatsApp assistant. Implemented in `KnowledgeService.search_cached` (`services/knowledge.py`) and `knowledge/`. See the [caching guide](../guides/caching.md).

```mermaid
flowchart TD
    Q["Question from a call<br/>or a WhatsApp message"] --> AP{"Knowledge set<br/>approved or retired?"}
    AP -->|"no, a draft"| SRCH
    AP -->|yes| KEY["Key: workspace, set,<br/>SHA-256 of the normalised question,<br/>embedding model, reranker, count"]
    KEY --> CB{"Redis configured<br/>and circuit closed?"}
    CB -->|no| SRCH
    CB -->|yes| GET{"Entry in Redis?<br/>at most 100 ms"}
    GET -->|hit| HIT["Passages from the cache;<br/>no embedding cost"]
    GET -->|"miss or timeout"| SRCH["Hybrid search in PostgreSQL:<br/>embed query (1 s budget on calls),<br/>vector + full text, RRF,<br/>optional reranker"]
    SRCH --> FB{"Fell back to full text,<br/>or reranker failed?"}
    FB -->|yes| ANS["Answer, not cached"]
    FB -->|no| PUT["Answer; store for 24 h<br/>if the set is approved"]
    HIT --> OUT["Top passages"]
    ANS --> OUT
    PUT --> OUT
```

- **Fails open.** Without `REACHLOOP_REDIS_URL`, or while Redis is down, every search runs in PostgreSQL. Five failures in a row open a circuit breaker for 30 seconds. `/readyz` reports the cache but never fails on it.
- **No personal data.** Only passages from approved documents are cached, keyed by a hash; the question itself is never stored. Calls and WhatsApp share entries.

## 9. Incoming calls

A workspace answers calls to the platform's number with one campaign. Implemented in `services/inbound_calls.py`, `api/phone_routes.py` and the Sarvam webhooks; set up under **Phone > Incoming calls** in the console. See the [voice calls guide](../guides/voice-calls.md#incoming-calls).

```mermaid
sequenceDiagram
    autonumber
    participant P as Caller
    participant S as Sarvam inbound deployment
    participant A as API (on-start)
    participant DB as PostgreSQL

    Note over A,DB: Switching the line on snapshots the campaign's draft<br/>into an archived "[inbound] name" copy (every publish<br/>check except the calling number's)
    P->>S: calls the platform's number
    S->>A: POST /v1/webhooks/sarvam/inbound/start<br/>X-ReachLoop-Key, caller and dialled numbers
    A->>DB: line for the dialled number? credit above minimum?
    alt No line, credit low or bad number
        A-->>S: variables that close the call politely, no attempt
        S->>P: "this line cannot take calls"
    else Answer
        A->>DB: contact for the caller (made on first call),<br/>open inbound attempt, sign token, audit
        A-->>S: call_instructions (voice_agent_inbound),<br/>opening_line, attempt id, token
        S->>P: "Thanks for calling ..., I'm an AI assistant,<br/>this call is recorded. How can I help?"
        loop Each turn
            S->>A: tool calls with the token, as on outbound calls
        end
        S->>A: POST /v1/webhooks/sarvam/inbound<br/>result, token in the final variables
        A->>DB: recorded like an outbound call:<br/>transcript, charge, analysis, follow-ups
    end
```

Callers are never dialled back automatically. Only one workspace can answer a given number, and while `REACHLOOP_SARVAM_INBOUND_KEY` is unset every incoming call is refused.

## 10. Call result, billing and retries

`POST /v1/webhooks/sarvam/calls` (outbound) and `/v1/webhooks/sarvam/inbound`. Implemented in `services/agent_calls.py`, `services/billing.py`, `domain/calls/`, `domain/grounding.py`.

```mermaid
flowchart TD
    W["Result webhook"] --> TOK{"Token in metadata<br/>valid for this attempt?"}
    TOK -->|no| R401["Rejected, nothing stored"]
    TOK -->|yes| DUP{"Result already<br/>recorded?"}
    DUP -->|"yes, real result"| OK200["200, no change"]
    DUP -->|"swept placeholder,<br/>token still valid"| LATE["Late result replaces<br/>the placeholder"]
    DUP -->|no| ST{"Status"}
    LATE --> ST
    ST -->|connected| CH["Charge connected seconds<br/>at ₹5/min, per second,<br/>keyed on attempt"]
    CH --> COST["Usage lines: agent and line<br/>per connected minute;<br/>over_max_length flag if long"]
    COST --> FIG{"Every spoken figure<br/>in a source?"}
    FIG -->|no| FT["Review task for a counsellor;<br/>call.unsourced_figures audited"]
    FIG -->|yes| OUT
    FT --> OUT{"Outcome from tool log"}
    OUT -->|"do-not-call"| DNC["Stop calling contact"]
    OUT -->|"callback, no visit booked"| CB["Schedule callback"]
    OUT -->|"otherwise"| AJ["Queue analyse_call job"]
    ST -->|"no answer or busy"| NB["Uses an attempt;<br/>next unused time band"]
    ST -->|"failed: Sarvam or carrier side"| PF["No attempt used;<br/>retry after 2 min"]
    ST -->|"failed: other"| OF["Uses an attempt"]
    NB --> LAST{"Attempts left?"}
    OF --> LAST
    LAST -->|no| UNR["Unreached: playbook<br/>call-me-back WhatsApp"]
    LAST -->|yes| SCH["Scheduled for retry"]
```

The figure check compares every figure the agent spoke with the knowledge pack, the call context, the opening, the campaign's own text, the tool results and the person's own words. Sarvam runs the model, so a figure cannot be replaced before it is spoken; this check catches it after the call. Each recorded result writes a `call.completed` (or `call.updated`) data event ([section 17](#17-data-events-and-webhooks)).

## 11. Post-call analysis

`analyse_call` job. Implemented in `analysis/call_analyser.py`, `domain/calls/analysis.py`, `services/journeys.py`.

```mermaid
flowchart TD
    J["analyse_call job leased"] --> PR["Fill prompt call_analyser@1.0.0:<br/>transcript, tool log, outcome schema"]
    PR --> GW["Model gateway: sarvam-105b,<br/>60 s timeout, retries, fallback"]
    GW -->|"provider error"| RT{"Attempts < 5?"}
    RT -->|yes| BO["Retry with backoff"]
    BO --> GW
    RT -->|no| UN["Store unanalysed;<br/>review task"]
    GW --> V1{"Valid JSON against<br/>outcome schema?"}
    V1 -->|no| REP{"Repaired once<br/>already?"}
    V1 -->|yes| V2{"Evidence rules hold<br/>for the label?"}
    V2 -->|no| REP
    REP -->|no| FIX["Ask once more<br/>with the errors"]
    FIX --> V1
    REP -->|yes| RQ["Review queue"]
    V2 -->|yes| CF{"Confidence at or<br/>above threshold?"}
    CF -->|no| RQ
    CF -->|yes| OUTC["Outcome: valid<br/>event call.analysed"]
    RQ --> HUM["Reviewer corrects<br/>POST /v1/outcomes/{id}/review"]
    HUM --> OUTC2["Outcome: reviewed<br/>event call.reviewed"]
    OUTC --> PB["Plan playbook steps<br/>(section 12)"]
    OUTC2 --> PB
    OUTC --> MEM["Assistant updates contact<br/>memory; if the person wrote<br/>in the last 24 h, sends what<br/>the call promised"]
```

## 12. Planning follow-ups: delays and conditions

When an outcome is recorded, the campaign's playbook for its label becomes dated `journey_jobs`. Implemented in `domain/followups.py` (`plan_steps`, `condition_holds`) and `services/journeys.py`.

```mermaid
flowchart TD
    O["Outcome valid or reviewed:<br/>label and extracted fields"] --> PL["Playbook steps<br/>for the label"]
    PL --> EACH{"For each step"}
    EACH --> AN{"Anchor"}
    AN -->|outcome| T1["Run at outcome time<br/>+ offset_minutes"]
    AN -->|visit_slot| T2["Run relative to the<br/>booked visit time"]
    T2 --> PAST{"Anchor time<br/>already passed?"}
    PAST -->|yes| SK1["skipped: anchor_passed"]
    PAST -->|no| COND
    T1 --> COND{"only_if conditions hold<br/>on the call's fields?<br/>is_set, equals, includes"}
    COND -->|no| SK2["skipped: condition_not_met"]
    COND -->|yes| JOB["journey_job: scheduled,<br/>idempotency key per step"]
    JOB --> ACT{"Action"}
    ACT --> A1["send_whatsapp<br/>(section 14)"]
    ACT --> A2["create_task<br/>for a counsellor"]
    ACT --> A3["recall or retry_call:<br/>schedule a call"]
    ACT --> A4["stop_calling, mark_invalid,<br/>block_contact"]
```

The Admissions template (`templates/admissions/v1.7.0.yaml`):

| Outcome | Steps |
| --- | --- |
| Hot lead | `visit_confirmation` after 10 min *only if* a visit was booked; `brochure_and_fees` after 10 min *only if* no visit was booked; counsellor task due in 15 min; `visit_reminder` the day before the visit (anchored to the slot) |
| Warm lead | `brochure_and_fees` after 10 min; recall in 3 days |
| Unclear | Retry the call in an unused band |
| Not interested | `thank_you` after 10 min; stop calling |
| Not a lead | Marked invalid |
| Not reached after the last attempt | `call_me_back` after 10 min |
| Do not call | Number blocked on every channel |

Every send still waits for message hours, so a delay never puts a message outside 09:00–21:00 IST.

## 13. Journey jobs

`journey_jobs.status`. Workers lease due jobs through `claim_journey_jobs()` with `FOR UPDATE SKIP LOCKED`, so several workers run safely in parallel. Implemented in `services/journeys.py`.

```mermaid
stateDiagram-v2
    [*] --> scheduled: planned with idempotency key
    [*] --> skipped: condition_not_met or anchor_passed at planning
    scheduled --> running: leased by a worker
    running --> done: effect applied
    running --> skipped: no longer applies,<br/>e.g. contact opted out or booking cancelled
    running --> scheduled: retryable error, backoff;<br/>or window closed, next window
    running --> scheduled: held by a platform admin,<br/>checked again in 5 min, no attempt used
    running --> scheduled: lease expired, worker died
    running --> failed: 8 attempts, dead-lettered and audited
    done --> [*]
    skipped --> [*]
    failed --> [*]
```

Job kinds: `analyse_call`, `playbook_step`, `whatsapp_reply`, `assistant_turn`. The same worker loop also leases `webhook_deliveries` ([section 17](#17-data-events-and-webhooks)) and prunes data events older than 30 days.

## 14. Sending a WhatsApp follow-up

`playbook_step` job. Implemented in `services/journeys.py` (`_send_whatsapp`, `free_window_open`) and `domain/followups.py` (`send_blocks`).

```mermaid
flowchart TD
    J["playbook_step leased"] --> H{"Workspace suspended<br/>or WhatsApp paused?"}
    H -->|yes| HOLD["Held: rescheduled<br/>in 5 min, no attempt used"]
    H -->|no| B{"send_blocks:<br/>opt-in, approved template,<br/>no opt-out?"}
    B -->|blocked| SK["skipped, reason recorded"]
    B -->|ok| WIN{"09:00-21:00 IST and<br/>under 3 messages in 24 h?"}
    WIN -->|no| NEXT["Rescheduled to next<br/>allowed time"]
    WIN -->|yes| NUM{"Workspace has its<br/>own connected number?"}
    NUM -->|yes| OWN["Send from own number,<br/>own token"]
    NUM -->|no| PLAT["Send from platform number;<br/>record whatsapp_sends row"]
    OWN --> FREE{"Person wrote to this number<br/>and the service window has<br/>10+ minutes left?"}
    PLAT --> FREE
    FREE -->|yes| SESS["Session message: same words,<br/>quick replies as buttons (or a list);<br/>free, no cost line"]
    FREE -->|no| TPL["Approved template;<br/>usage line"]
    SESS --> ROW["Write messages row first"]
    TPL --> ROW
    ROW --> SEND["Graph API send"]
    SEND -->|accepted| ST["status: sent, provider id"]
    SEND -->|"crash before reply"| UNK["Marked delivery unknown;<br/>never re-sent"]
    ST --> HOOK["Status webhooks:<br/>delivered, read, replied"]
```

A step sent free inside the window still counts toward the 3-a-day limit, because it is a follow-up the platform started. Replies to the person's own messages (`whatsapp_reply`) are free and do not count.

## 15. Inbound WhatsApp

`POST /v1/webhooks/whatsapp`. Implemented in `services/inbound.py`, `services/conversations.py`, `domain/replies.py`.

```mermaid
flowchart TD
    W["Webhook"] --> SIG{"X-Hub-Signature-256<br/>valid?"}
    SIG -->|no| R401["Rejected"]
    SIG -->|yes| STORE["Store encrypted<br/>inbound_events"]
    STORE --> SEEN{"Event already<br/>processed?"}
    SEEN -->|yes| NOOP["No change"]
    SEEN -->|no| ROUTE{"Which number<br/>received it?"}
    ROUTE -->|"workspace's own"| WS["That workspace"]
    ROUTE -->|"platform number"| SH{"Route by whatsapp_sends"}
    SH -->|"status update"| S1["Workspace that sent it"]
    SH -->|"reply quoting a message"| S2["Its sender"]
    SH -->|"STOP"| S3["Every workspace that<br/>messaged the person"]
    SH -->|"other"| S4["Workspace that messaged<br/>the person last"]
    WS --> KNOWN{"Known contact?"}
    S1 --> KIND
    S2 --> KNOWN
    S3 --> KNOWN
    S4 --> KNOWN
    KNOWN -->|no| DROP["Dropped"]
    KNOWN -->|yes| KIND{"What is it?"}
    KIND -->|"delivery status"| UPD["Update message status"]
    KIND -->|"STOP, Hindi or<br/>Malayalam forms"| OPT["Opt out on every channel"]
    KIND -->|"call me back"| CB["Callback at next<br/>calling time"]
    KIND -->|"button, list choice,<br/>Flow, greeting"| RULES["Rule answer:<br/>slots, booking, directions,<br/>brochure, menu"]
    KIND -->|"typed text"| AS{"Assistant on and<br/>not paused?"}
    AS -->|yes| AT["Queue assistant_turn<br/>after 4 s debounce"]
    AS -->|no| TASK["Counsellor task;<br/>thank-you at most every 12 h"]
    RULES --> REPLY["Queue whatsapp_reply job"]
```

Reply ids such as `visit_slot:<id>` and `visit_people:<id>:<n>` carry their own state, so the conversation keeps none between messages; every id is checked before use. Each incoming message also opens or extends the 24-hour service window that lets playbook steps go out free ([section 14](#14-sending-a-whatsapp-follow-up)).

## 16. The WhatsApp assistant

`assistant_turn` job. Implemented in `services/assistant.py`, `domain/assistant.py`, `domain/grounding.py`; prompt in `prompts/whatsapp_assistant/` (1.2.0).

```mermaid
sequenceDiagram
    autonumber
    participant W as Worker
    participant DB as PostgreSQL
    participant K as Knowledge search (cached)
    participant M as Model gateway
    participant C as Conversation rules
    participant P as Contact

    W->>DB: load campaign goal, script, rules,<br/>facts on record, compact notes, recent turns
    W->>K: retrieve passages for the question
    W->>M: whatsapp_assistant route, strict JSON
    M-->>W: reply (at most 400 characters), action, notes, confidence
    W->>W: check schema, then rules,<br/>then every figure against sources
    alt Breaks a rule
        W->>M: once more, with the errors
        M-->>W: repaired answer
    end
    alt Usable and confidence at least 40%
        W->>C: run action through the buttons' own code
        C->>DB: book call or visit, update notes
        W->>P: reply via whatsapp_reply job
    else Failure, retry exhausted or low confidence
        W->>DB: counsellor task
        W->>P: standard thank-you
    end
```

The same memory (`conversation_turns`, `contact_memories`) is read by the next call's context and updated after each analysed call, so chat and calls share one history. Staff can pause the assistant for one person (`PUT /v1/contacts/{id}/assistant`). They can also reply by hand inside the 24-hour window (`POST /v1/contacts/{id}/whatsapp`, with text or a document from the library). That reply is written to the same timeline as the counsellor's, and documents sent are kept on record for both agents.

## 17. Data events and webhooks

How a workspace's own systems (CRM, ERP, warehouse) learn about changes. Implemented in migration 0014 (triggers and `emit_data_event()`), `services/data_events.py`, `services/webhooks.py` and `api/data_routes.py`. See the [data API guide](../guides/data-api.md).

```mermaid
sequenceDiagram
    autonumber
    participant APP as API or worker
    participant DB as PostgreSQL
    participant W as Worker (deliveries)
    participant R as School's receiver
    participant S as School's sync job

    APP->>DB: change a shared row (contact, enrolment,<br/>call, outcome, visit)
    DB->>DB: trigger: data_events row in the same transaction,<br/>one webhook_deliveries row per active endpoint<br/>subscribed to the type
    W->>DB: lease due deliveries (SKIP LOCKED)
    W->>W: re-resolve the host, public addresses only
    W->>R: POST ids only, ReachLoop-Signature<br/>HMAC-SHA256 over timestamp and body
    alt 2xx within 10 s
        R-->>W: ok
        W->>DB: delivered
    else Error, timeout or non-2xx
        W->>DB: retry at 1 m, 5 m, 30 m, 1 h ... 24 h,<br/>after 50 failures in a row, endpoint disabled
    end
    S->>APP: GET /v1/data/events?cursor=... (rld_ key)
    APP-->>S: events in commit order, next_cursor
    S->>APP: GET /v1/data/calls?ids=... (scopes apply)
    APP-->>S: objects, phone and transcript only with<br/>their scopes, never for opted-out people, audited
```

| Event | Meaning |
| --- | --- |
| `contact.created`, `contact.updated` | A contact was added or its shared details changed |
| `contact.opted_out`, `contact.erased` | Stop contacting the person; delete the copy |
| `enrolment.updated` | Campaign progress changed |
| `call.completed`, `call.updated` | A call ended, or a late result changed it |
| `call.analysed`, `call.reviewed` | The outcome is ready, or a person corrected it |
| `visit.booked`, `visit.cancelled` | A campus visit was booked or cancelled |

The feed pages by transaction id below the oldest running transaction, so a cursor never moves past a change that is still being written. Events are kept 30 days.

## 18. Platform holds: suspending and pausing

A platform admin can suspend one workspace or pause calls or WhatsApp for every workspace. Implemented in `services/platform.py`, `services/holds.py`, `dialler_runs()` and `platform_holds()` (migration 0015). See the [platform admin guide](../guides/platform-admin.md).

```mermaid
flowchart TD
    ADM["Platform admin, rlp_ key<br/>reason required, platform log"] --> SUS["Suspend a workspace"]
    ADM --> PC["Pause all outbound calls"]
    ADM --> PW["Pause all WhatsApp sends"]
    SUS --> K["Workspace's console and<br/>data keys refused: 403"]
    SUS --> D["Dialler starts no call;<br/>calls already ringing finish"]
    SUS --> WJ["Worker holds every job:<br/>nothing analysed or sent"]
    PC --> D
    PC --> TC["Test calls refused"]
    PW --> WS["Worker holds follow-ups, replies<br/>and assistant turns; analysis<br/>and counsellor tasks carry on"]
    WJ --> RE["Held jobs re-checked every 5 min<br/>without using a retry attempt"]
    WS --> RE
    RE --> GO["Run after reactivation or resume"]
    ADM --> OPEN["Open as owner: short-lived<br/>support key (5 min to 4 h),<br/>written reason"]
    OPEN --> LOG["Recorded in the workspace's<br/>own log and the platform log"]
```

Platform requests run with `app.platform = 'on'`, which lets read-only `platform_read` policies count and sum across workspaces. Any write still runs with that workspace's id set, so row-level security confines it.

## 19. Personal data flow

Where personal data enters, where it is encrypted, and who can read it.

```mermaid
flowchart LR
    subgraph IN["Enters"]
        f["Uploaded list,<br/>typed contacts"]
        ic["Inbound caller's number"]
        d["Documents"]
        t["Call transcript"]
        m["WhatsApp messages"]
    end
    subgraph ENC["Encrypted on write<br/>AES-256-GCM, workspace key"]
        ph["Phone numbers<br/>+ keyed hash"]
        bl["Uploads, documents"]
        tr["Transcripts"]
        ib["Webhook bodies,<br/>conversation turns, notes"]
    end
    subgraph OUT["Read by"]
        ag["Voice agent:<br/>one call's context only"]
        an["Analyser and assistant:<br/>fields the script uses"]
        st["Staff by role:<br/>transcript reads audited"]
        ex["Exports: numbers masked,<br/>audited"]
        op["Operator cost exports:<br/>ids only"]
        da["Data API, by scope:<br/>phones and transcripts audited,<br/>withheld after opt-out"]
        sa["Platform admin support key:<br/>time-limited, logged in the<br/>workspace's own log"]
    end
    f --> ph
    ic --> ph
    f --> bl
    d --> bl
    t --> tr
    m --> ib
    ph --> ag
    tr --> an
    ib --> an
    tr --> st
    ph --> ex
    ph --> op
    ph --> da
    tr --> da
    ph --> sa
    tr --> sa
```

Webhooks to a school's systems carry ids only, never personal data; the school fetches details through the data API, where its key's scopes apply. Redis never holds personal data: only passages from approved documents, keyed by a hash of the question.
