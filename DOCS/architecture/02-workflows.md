# ReachLoop workflows and flowcharts

| | |
| --- | --- |
| Status | Living document; matches the code on `dev` as of 9 December 2026 |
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
8. [Call result, billing and retries](#8-call-result-billing-and-retries)
9. [Post-call analysis](#9-post-call-analysis)
10. [Journey jobs](#10-journey-jobs)
11. [Sending a WhatsApp template](#11-sending-a-whatsapp-template)
12. [Inbound WhatsApp](#12-inbound-whatsapp)
13. [The WhatsApp assistant](#13-the-whatsapp-assistant)
14. [Personal data flow](#14-personal-data-flow)

---

## 1. End-to-end journey

### Contact journey map

[![ReachLoop contact journey from enquiry to campus visit](diagrams/reachloop-contact-journey.png)](diagrams/reachloop-contact-journey.png)

Eight stages across five swimlanes (contact, institution staff, voice agent, platform, WhatsApp). The 21 numbered steps follow the main path; dashed orange paths loop back to the dialler. The two strips underneath show the rules checked and the records written at each stage. Open the [SVG](diagrams/reachloop-contact-journey.svg) to zoom.

### The loop in brief

The whole loop for one contact, from upload to a booked visit.

```mermaid
flowchart LR
    A["Staff upload<br/>enquiry list"] --> B["Import:<br/>clean, consent,<br/>DND, opt-out"]
    B --> C["Campaign published<br/>and run approved"]
    C --> D["Dialler checks<br/>eligibility and<br/>places call"]
    D --> E["Voice agent<br/>converses, uses tools"]
    E --> F["Result webhook:<br/>status, seconds,<br/>transcript"]
    F --> G["Bill connected<br/>seconds"]
    F --> H["Analyse call:<br/>validated outcome"]
    H -->|"confident"| I["Playbook:<br/>WhatsApp, tasks,<br/>recalls"]
    H -->|"low confidence"| J["Review queue"]
    J --> I
    I --> K["Contact replies<br/>on WhatsApp"]
    K --> L["Rules or assistant<br/>answer; book visit<br/>or callback"]
    L --> D
    I --> M["Counsellor task<br/>for hot leads"]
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

## 3. Contact import

`POST /v1/contact-imports`, then `POST /v1/contact-imports/{id}/commit`. Implemented in `services/contact_imports.py` and `domain/imports/rows.py`.

```mermaid
flowchart TD
    U["Upload CSV or Excel<br/>with campaign_id"] --> S["Encrypt and store file"]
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
```

Phone numbers are stored encrypted with a keyed hash for lookup. Only student name and mobile are required (template 1.3.0); a row without an enquiry date takes the date the uploader states for the file, or is imported but blocked with `NO_CONSENT`.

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
    H -->|yes| I["status: approved<br/>audited"]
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
    c3 -->|yes| c4{"Series matches type:<br/>140 promotional,<br/>1600 service?"}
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

A campaign that attaches caller IDs never falls back to the platform number, even when none of them is active.

## 6. Dialler tick

`python -m reachloop.dialler`, every 2 seconds. Implemented in `services/dialler.py` (`Dialler.tick`) and `domain/compliance/eligibility.py`.

```mermaid
flowchart TD
    T["Tick"] --> RUNS["Load running campaigns"]
    RUNS --> CAP["Platform slots =<br/>min(starts per tick,<br/>300 - live calls)"]
    CAP --> EACH{"For each run"}
    EACH --> SW["Sweep attempts with no result<br/>after 10 min: platform failure"]
    SW --> CR{"Credit above minimum?"}
    CR -->|no| PA["Pause run, audit"]
    CR -->|yes| OS{"Opt-outs above 2%<br/>of at least 50 answered?"}
    OS -->|yes| PA
    OS -->|no| FREE["Free slots =<br/>min(share, campaign max - live)"]
    FREE --> PICK["Pick due contacts:<br/>requested callbacks first,<br/>then newest enquiries"]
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
    S->>P: AI disclosure and recording notice, verbatim
    loop Each turn
        P->>S: speech
        S->>S: speech to text, model, text to speech
        opt Tool needed
            S->>A: POST /v1/agent/attempts/{id}/tools/{name}<br/>Bearer per-attempt token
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
| `lookup_knowledge` | Hybrid search over the approved set, 1 s budget; nothing found creates a counsellor task with the question |
| `list_visit_slots` | Open slots at least 2 hours ahead, at most 3 |
| `book_visit` | Only a slot from the last list, within capacity, once per call |
| `schedule_callback` | Within 14 days and inside the calling windows |
| `switch_language` | Only a language the campaign offers |
| `mark_do_not_call` | Blocks the number on every channel |
| `record_whatsapp_opt_in` | Records consent with the call as proof |
| `end_call` | Says goodbye and hangs up even if the API does not answer |

## 8. Call result, billing and retries

`POST /v1/webhooks/sarvam/calls`. Implemented in `services/agent_calls.py`, `services/billing.py`, `domain/calls/`.

```mermaid
flowchart TD
    W["Result webhook"] --> TOK{"Token in metadata<br/>valid for this attempt?"}
    TOK -->|no| R401["Rejected, nothing stored"]
    TOK -->|yes| DUP{"Result already<br/>recorded?"}
    DUP -->|yes| OK200["200, no change"]
    DUP -->|no| ST{"Status"}
    ST -->|connected| CH["Charge connected seconds<br/>at ₹5/min, per second,<br/>keyed on attempt"]
    CH --> COST["Usage lines: agent and line<br/>per connected minute"]
    COST --> OUT{"Outcome from tool log"}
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

## 9. Post-call analysis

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
    CF -->|yes| OUTC["Outcome: valid"]
    RQ --> HUM["Reviewer corrects<br/>POST /v1/outcomes/{id}/review"]
    HUM --> OUTC2["Outcome: reviewed"]
    OUTC --> PB["Plan playbook steps<br/>as journey_jobs"]
    OUTC2 --> PB
    OUTC --> MEM["Assistant updates<br/>contact memory"]
```

| Outcome | At once | Later |
| --- | --- | --- |
| Hot lead | Visit confirmation on WhatsApp; counsellor task due in 15 minutes | Visit reminder the day before |
| Warm lead | Brochure and fees on WhatsApp | Recall in 3 days |
| Unclear | Nothing | Retry in an unused band; review if low confidence |
| Not interested | Thank-you; reason recorded | No more calls |
| Unreached after last attempt | "Call me back" template | Callback if the button is pressed |
| Do not call | Number blocked on every channel | Nothing |

## 10. Journey jobs

`journey_jobs.status`. Workers lease due jobs through `claim_journey_jobs()` with `FOR UPDATE SKIP LOCKED`, so several workers run safely in parallel. Implemented in `services/journeys.py`.

```mermaid
stateDiagram-v2
    [*] --> scheduled: planned with idempotency key
    scheduled --> running: leased by a worker
    running --> done: effect applied
    running --> skipped: no longer applies,<br/>e.g. contact opted out or booking cancelled
    running --> scheduled: retryable error, backoff;<br/>or window closed, next window
    running --> scheduled: lease expired, worker died
    running --> failed: 8 attempts, dead-lettered and audited
    done --> [*]
    skipped --> [*]
    failed --> [*]
```

Job kinds: `analyse_call`, `playbook_step`, `whatsapp_reply`, `assistant_turn`.

Each planned step runs `offset_minutes` after the outcome is recorded (or around the visit, for steps anchored to `visit_slot`). A step's `only_if` conditions are tested against the call's fields when it is planned. One that fails is stored as `skipped` (`condition_not_met`), so the follow-up depends on what the person said: a booked visit gets the confirmation, and an application request without a visit gets the brochure. Implemented in `domain/followups.py` (`plan_steps`, `condition_holds`).

## 11. Sending a WhatsApp template

`playbook_step` job. Implemented in `services/journeys.py` (`_send_whatsapp`) and `domain/followups.py` (`send_blocks`).

```mermaid
flowchart TD
    J["playbook_step leased"] --> B{"send_blocks:<br/>opt-in, approved template,<br/>no opt-out?"}
    B -->|blocked| SK["skipped, reason recorded"]
    B -->|ok| WIN{"09:00-21:00 IST and<br/>under 3 messages in 24 h?"}
    WIN -->|no| NEXT["Rescheduled to next<br/>allowed time"]
    WIN -->|yes| NUM{"Workspace has its<br/>own connected number?"}
    NUM -->|yes| OWN["Send from own number,<br/>own token"]
    NUM -->|no| PLAT["Send from platform number;<br/>record whatsapp_sends row"]
    OWN --> ROW["Write messages row first"]
    PLAT --> ROW
    ROW --> SEND["Graph API send"]
    SEND -->|accepted| ST["status: sent, provider id;<br/>usage line"]
    SEND -->|"crash before reply"| UNK["Marked delivery unknown;<br/>never re-sent"]
    ST --> HOOK["Status webhooks:<br/>delivered, read, replied"]
```

## 12. Inbound WhatsApp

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

Reply ids such as `visit_slot:<id>` and `visit_people:<id>:<n>` carry their own state, so the conversation keeps none between messages; every id is checked before use.

## 13. The WhatsApp assistant

`assistant_turn` job. Implemented in `services/assistant.py`, `domain/assistant.py`, `domain/grounding.py`; prompt in `prompts/whatsapp_assistant/`.

```mermaid
sequenceDiagram
    autonumber
    participant W as Worker
    participant DB as PostgreSQL
    participant K as Knowledge search
    participant M as Model gateway
    participant C as Conversation rules
    participant P as Contact

    W->>DB: load campaign goal, script, rules,<br/>facts on record, notes, recent turns
    W->>K: retrieve passages for the question
    W->>M: whatsapp_assistant route, strict JSON
    M-->>W: reply, action, notes, confidence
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

The same memory (`conversation_turns`, `contact_memories`) is read by the next call's context and updated after each analysed call, so chat and calls share one history.

## 14. Personal data flow

Where personal data enters, where it is encrypted, and who can read it.

```mermaid
flowchart LR
    subgraph IN["Enters"]
        f["Uploaded list"]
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
    end
    f --> ph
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
```
