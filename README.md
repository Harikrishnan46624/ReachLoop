# ReachLoop

AI voice agents call every contact on a list in their own language, label each call with an outcome, and send the right follow-up on WhatsApp. The product and technical design are in [DOCS/](DOCS/); the current architecture, workflows, deployment plan and an overview deck are in [DOCS/architecture/](DOCS/architecture/).

## Status: Phase 2, MVP loop, built; Gate 2 open

The roadmap in the technical design has four phases. Phases 1 and 2 are built, and every part that does not need a vendor account is tested. The voice agent, the SIP dialler and the WhatsApp adapter are written against the vendors' real SDKs and APIs, but they have not yet placed a call or sent a message, because those accounts do not exist yet.

| Phase 1 item | State |
| --- | --- |
| Data model | Done: every entity in the design, with row-level security per workspace |
| Contact imports | Done: CSV and Excel upload, column mapping, E.164 numbers, de-duplication, minor flag, DND and opt-out checks, WhatsApp opt-in column |
| Compliance checks | Done: calling windows, retry bands, 7-day enquiry clock, DND, opt-out, caller-ID series, publish gate |
| Voice spike for Gate 1 (test calls in 3 languages inside the latency budget) | Ready to run, not run: needs the agent app set up on Sarvam Voice Agents and a calling number that passes the dial checks |
| A calling number on Sarvam, caller IDs declared | Business task, outside the code: a number is bought (+91 80642 71393), an 080 landline allowed for every campaign type by `REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true`; its DLT declaration reference is still a placeholder |

| Phase 2 item | State |
| --- | --- |
| Agent, tools | Built: the voice agent runs on Sarvam Voice Agents, which places each call from a Sarvam number; the dialler sends it the opening line and instructions and reads its result webhook; eight tools that forward to the agent API, where they are validated and logged; dialler with run approval, pacing, retries and credit checks. Not yet exercised on a live call |
| Analyser, playbook | Done: model gateway, versioned prompt, analyser with schema and evidence checks, review queue, playbook planner, journey worker |
| Knowledge | Done: document upload (PDF, Word, Excel, CSV, text), chunking, embeddings, hybrid search, fact-sheet drafting with a figure check, human approval |
| WhatsApp, tasks | Built: the platform's number by default, or a workspace's own connected number; Cloud API adapter, template sync, signed webhooks routed to the right workspace, delivery statuses, inbound replies (STOP, call me back, free text), opt-in captured at import or on the call. A library of seven ready-made templates with quick-reply buttons, interactive replies (lists, reply buttons, map pins, brochure PDFs, link buttons) that book, move and cancel visits in a few taps, and two WhatsApp Flows. Counsellor tasks done. Not yet sending from a real number |
| Billing and reporting | Done: prepaid credits at ₹5 per connected minute, per-second billing, campaign funnel, CSV export; cost to serve recorded for every step and rolled up per journey and campaign |
| Evaluation suite | Built: analyser (18 labelled calls), retrieval (20 questions), conversation (9 situations × 3 languages) and WhatsApp assistant (19 labelled messages in 3 languages) evaluations with release gates. Offline modes pass and run in CI; no live run yet |
| Gate 2: evaluation passes, legal review | Open: needs the live evaluation runs, native-speaker review and the legal sign-off |

### What Gate 2 still needs

These need accounts or people, not code:

1. **A working Sarvam API key**, then the live evaluations: `python -m reachloop.evals.conversations`, `python -m reachloop.evals.call_analysis`, `python -m reachloop.evals.whatsapp_assistant` and, with a BGE-M3 embeddings server, `python -m reachloop.evals.retrieval`. Review the analyser's mistakes, then write its baseline with `--write-baseline`.
2. **The agent app on Sarvam Voice Agents** (see [The Sarvam agent app](#the-sarvam-agent-app)) and a calling number on a Sarvam connection that passes the dial checks: 140-series for promotional campaigns, 1600-series for service ones, declared. The number bought so far, +91 80642 71393, is an ordinary 080 landline in neither series; `REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true` lets it call for every campaign type, but it still needs its real DLT declaration reference in `REACHLOOP_PLATFORM_CALLER_DECLARATION_REF` (a placeholder is set for development) before any real enquiry is called. Then the Gate 1 test calls in English, Hindi and Malayalam, measuring turn latency against the 900 ms p50 target.
3. **The platform's WhatsApp Business number** on the Cloud API or a provider with the same API, with a working system-user token and the follow-up templates approved. Workspaces without a number of their own send from it.
4. **Native-speaker review** of everything written in Hindi and Malayalam: the opening lines in the Admissions template, the STOP and "call me back" phrases in `domain/replies.py`, the counsellor and farewell lines in `agent/behaviour.py`, the conversation scenarios and the Hindi and Malayalam analyser cases. Listen to the chosen voices in `agent/voices.yaml` on narrowband calls.
5. **Legal review**, including whether a "call me back" reply on WhatsApp counts as consent for a call after the 7-day enquiry window, and the AI disclosure wording.

## Run it locally

You need Docker and Python 3.12.

```powershell
docker compose up -d postgres          # PostgreSQL 16 with pgvector, on port 5434
copy .env.example .env                 # fill in the two required keys; everything else is optional

cd backend
py -3.12 -m venv .venv
.venv\Scripts\pip install -e ".[dev,agent]"   # "agent" adds the Sarvam SDK, for the agent's tools and their tests
.venv\Scripts\alembic upgrade head
.venv\Scripts\python -m reachloop.cli create-workspace --name "Greenfield Academy"
.venv\Scripts\python -m reachloop.cli top-up --workspace <id> --amount 500 --ref dev-1
```

Call transcripts are rows in `call_transcripts`, encrypted with the workspace key. A development database from before migration 0012 kept them as files under `REACHLOOP_OBJECT_DIR`; copy those in once with `.venv\Scripts\python -m reachloop.cli import-transcripts` (add `--dry-run` to count first). The files are left in place.

Then run each process in its own terminal:

| Process | Command | What it does |
| --- | --- | --- |
| API | `.venv\Scripts\uvicorn reachloop.api.app:create_app --factory --reload` | The v1 API, the agent API, the WhatsApp webhook and Sarvam's call results |
| Worker | `.venv\Scripts\python -m reachloop.worker` | Analyses calls, runs playbook steps, sends WhatsApp messages |
| Dialler | `.venv\Scripts\python -m reachloop.dialler` | Picks due contacts for running campaigns and asks Sarvam to place each call |

`create-workspace` prints an owner API key, shown only once. Open http://127.0.0.1:8000/docs and authorise with `Bearer <key>`. Credit can only be added with the `top-up` command, after payment; no API key can add credit to its own workspace.

Each process runs safely with no vendor settings. With no Sarvam key, every analysis falls back to human review after its retries. With `REACHLOOP_WHATSAPP_MODE=recording`, the worker records messages instead of sending them. Until the six `REACHLOOP_SARVAM_*` calling settings are all set, the dialler records its jobs and places no call. Settings come from the environment first, then from `.env` at the repository root or in `backend/` (the one in `backend/` wins where both set a value). The API, the worker and the dialler refuse to start with `REACHLOOP_ENV=prod` until production key management and object storage exist.

## The Sarvam agent app

The voice agent is an app on Sarvam Voice Agents (apps.sarvam.ai). Set it up once in the Sarvam dashboard:

1. **A number.** Rent one under Deploy > Phone Numbers (KYC first), or connect your own telephony. Put the connection id in `REACHLOOP_SARVAM_CONNECTION_ID` and the number in `REACHLOOP_PLATFORM_CALLER_NUMBER`. It must be a declared 140-series number for promotional campaigns or 1600-series for service ones, or the dial checks block every call.
2. **Agent variables.** Declare `call_instructions`, `contact_name`, `reachloop_api_url`, `reachloop_attempt_id`, `reachloop_token`, `opening_line` and `opening_language`. The dialler fills them in on every call.
3. **The first message** is `{{opening_line}}` and nothing else: the campaign's approved opening, which says who is calling, from where and why. Never leave Sarvam's default greeting ("Hi, I am … calling from Sarvam, how can I help you today?"): Sarvam ignored the dialler's first-message override on every call so far and spoke the app's own greeting, so the first message must come from this variable. **The prompt** is `{{call_instructions}}` and nothing else. ReachLoop builds the instructions from the versioned prompt in `prompts/voice_agent/`, so prompt changes stay in this repository and go through the evaluations.
4. **Tools.** Add each tool class in `backend/src/reachloop/agent/sarvam_tools.py`. Each one forwards its call to the agent API, which holds the rules.
5. **Settings.** Starting language from the call (the dialler sets it). Allow the campaign's languages and pick a voice for each that matches `agent/voices.yaml`. Voicemail off. Maximum call length no longer than the campaign's hard stop (8 minutes by default).
   How natural the call sounds depends on these settings as much as on the prompt, and none of them can be set per call. Starting points to confirm by listening to test calls: Bulbul V4 for every language, with a conversational voice (Bulbul V3, still in `voices.yaml` for Malayalam, reached end of life on 30 November 2026); speaking speed near 1.0x; **Let callers interrupt** on, with **Eagerness to respond** at Normal; temperature at the default 0.3; and **Background sound** "Quiet office" at a low volume. Pauses before replies are the clearest sign of a machine on a call, so keep tool calls fast.
6. **Commit a version** and put its number in `REACHLOOP_SARVAM_APP_VERSION`, with the org, workspace and app ids and the Voice Agents API key in the other `REACHLOOP_SARVAM_*` settings.
7. **Reachable API.** Set `REACHLOOP_PUBLIC_API_URL` to a public HTTPS address of the API: Sarvam calls it for every tool call and posts every result to `/v1/webhooks/sarvam/calls`.

### A test call to your own phone

Until the platform has a declared 140- or 1600-series number, the dial checks block every campaign. To hear the agent anyway, list the team's phones in `REACHLOOP_TEST_CALL_NUMBERS` (development only; refused in production) and, with the API reachable at `REACHLOOP_PUBLIC_API_URL`:

```powershell
.venv\Scripts\python -m reachloop.cli test-call --workspace <id> --campaign <id> --to 98XXXXXXXX --name "Your name"
```

It rings that phone from `REACHLOOP_PLATFORM_CALLER_NUMBER` with the campaign's current draft. Only the caller-ID checks and WhatsApp template approval are set aside; the draft must pass every other publish check. The call runs on a separate archived campaign, `[test] <name>`, so the real campaign's versions, contacts and results are untouched, and it gets the real instructions, tools and result webhook. Run the worker to see the call analysed. Calling hours are not applied, and a number that opted out is never rung.

From the console: open the campaign, **Phone** tab, **Test call**. It offers the phones in `REACHLOOP_TEST_CALL_NUMBERS`, masked, and links to the call's page once it rings.

### Incoming calls: people call the platform's number

A landline cannot call people for a campaign, but anyone may call it. In the console, a campaign's **Phone** tab › **Incoming calls** › **Answer calls with this campaign** snapshots the draft (every publish check except the calling number's) into an archived `[inbound] <name>` campaign, and the agent answers calls to `REACHLOOP_PLATFORM_CALLER_NUMBER` with that campaign's persona, knowledge, languages and tools. One workspace answers a number. A caller becomes a contact on their first call; the call is recorded, analysed and followed up like an outbound one, and charged per connected minute. Callers are never dialled back automatically. When credit is below `REACHLOOP_MIN_CREDIT_BALANCE_INR`, or the line is off, callers hear that the line cannot take calls and nothing is recorded. The agent follows the `voice_agent_inbound` prompt, and opens with "Thanks for calling …, this is …. I'm an AI assistant, and this call is recorded. How can I help?" (English, Hindi, Malayalam; the last two await native-speaker review).

Set up once on Sarvam (the docs do not describe the on-start API's request and response, so check these against the dashboard):

1. Put a long random value in `REACHLOOP_SARVAM_INBOUND_KEY` and restart the API.
2. Check that the agent app declares `opening_line` and `opening_language` and that its first message is `{{opening_line}}` (steps 2 and 3 of the app setup above). Incoming calls get that line from the on-start API.
3. In the app's **on-start API**, call `POST {REACHLOOP_PUBLIC_API_URL}/v1/webhooks/sarvam/inbound/start` with the header `X-ReachLoop-Key: <the key>` (or `?key=<the key>` on the URL), sending the caller's number as `user_phone_number` and the number dialled as `agent_phone_number`. Map each field of the answer to the agent variable of the same name: `call_instructions`, `contact_name`, `reachloop_api_url`, `reachloop_attempt_id`, `reachloop_token`, `opening_line`, `opening_language`.
4. Commit a new app version and put it in `REACHLOOP_SARVAM_APP_VERSION`.
5. **Deploy › Inbounds › Create Inbound**: the app and that version, the platform's connection and number, the hours to answer, and the webhook `{REACHLOOP_PUBLIC_API_URL}/v1/webhooks/sarvam/inbound`. The result is accepted only with the call's token, which the on-start API set.

## A campaign end to end

1. `POST /v1/campaigns` with `{"name": "2027-28 intake"}` creates a draft from the Admissions template.
2. `POST /v1/contact-imports` (multipart: `file`, `campaign_id`) returns a suggested column mapping; `POST /v1/contact-imports/{id}/commit` with the mapping returns a report of every rejected or duplicate row.
3. `POST /v1/knowledge-sets`, then upload the prospectus and fee sheet to `/documents`. `/fact-sheet/generate` drafts the facts the agent may state; a fact whose figures are not in its source passage is dropped. A person checks and edits them (`PUT /fact-sheet`) and approves the set (`/approve`). Calls use only approved knowledge.
4. `POST /v1/visit-slots` opens campus-visit slots with a capacity; the agent books only these.
5. Choose the numbers (see [Own number or the platform's](#own-number-or-the-platforms)): register caller IDs of your own (`POST /v1/caller-ids`) and attach them in `caller_id_ids`, or attach none to call from the platform's number; optionally connect your own WhatsApp number (`PUT /v1/whatsapp-account`). Sync WhatsApp template status from the account of the number in use (`POST /v1/whatsapp-templates/sync`), and set `knowledge.knowledge_set_id` in the campaign draft (`PATCH /v1/campaigns/{id}/draft`).
6. `POST /v1/campaigns/{id}/versions/1/publish` freezes the version, or lists everything still missing.
7. `POST /v1/campaigns/{id}/runs` starts calling. This is the approval step, audited with the caller's identity; it checks the declared calling number (the campaign's caller ID, or the platform's), approved knowledge, voices for every language and a credit balance above the minimum.
8. The dialler places calls inside the legal and campaign windows, newest enquiries and requested callbacks first, and retries unanswered calls in the next time band. Pause, resume or stop with `/runs/current/{action}`.
9. `GET /v1/campaigns/{id}/analytics` shows the funnel from contacts to booked visits, with spend and cost per booked visit; `/export.csv` gives one row per contact with masked numbers.

## During a call

1. The dialler opens a call attempt, signs a token that works only for that attempt and expires shortly after the call's hard stop, and builds the call's context: instructions from the `voice_agent` prompt, the approved knowledge pack and the contact's details, and the verbatim opening line. Every context it builds is audited.
2. It asks Sarvam Voice Agents to place the call (`POST https://apps.sarvam.ai/api/outbounds/v1/orgs/{org}/workspaces/{workspace}/outbounds`): the agent app and version, the caller number and its Sarvam connection, the contact's number, the opening line as the first message in the contact's language, and the agent variables `call_instructions`, `contact_name`, `reachloop_api_url`, `reachloop_attempt_id`, `reachloop_token`, `opening_line` and `opening_language` (the app's first message reads `{{opening_line}}`, since Sarvam has not honoured the first-message override). A request is sent again only if the connection was refused, so a contact is never dialled twice. Sarvam's agent holds no database credentials.
3. With a person on the line the agent speaks the AI disclosure and recording notice verbatim, then converses, following `{{call_instructions}}`.
4. The agent's tools (`reachloop.agent.sarvam_tools`, running on Sarvam) send every tool call to `POST /v1/agent/attempts/{id}/tools/{name}` with the attempt's token. The API validates the arguments against a strict schema, applies the rules and logs the call:

| Tool | Rule |
| --- | --- |
| `lookup_knowledge` | Hybrid search over the approved set with a 1-second budget; nothing found creates a counsellor task with the question |
| `list_visit_slots` | Open slots at least 2 hours ahead, at most 3 |
| `book_visit` | Only a slot from the last list, within capacity, once per call |
| `schedule_callback` | Within 14 days and inside the calling windows |
| `switch_language` | Only to a language the campaign offers; the Sarvam call switches with it |
| `mark_do_not_call` | Blocks the number on every channel |
| `record_whatsapp_opt_in` | Records consent with the call as proof |
| `end_call` | Says goodbye and hangs up, even if the API does not answer |

5. When the call ends, Sarvam posts its result to `POST /v1/webhooks/sarvam/calls`: the status (connected, no answer, busy, failed), the connected seconds and the transcript. Sarvam does not sign these webhooks, so the result is accepted only with the attempt's token, which the dialler put in the webhook metadata and Sarvam echoes back. A connected call's outcome comes from its logged tool calls: do-not-call, else a callback unless a visit was booked, else the analyser decides. A failed call whose reason is on Sarvam's or the carrier's side is retried without using one of the contact's attempts; any other failure uses one.
6. The control plane records the result, checks every figure the agent spoke against what it was given (the knowledge pack, the call context, the opening, the campaign's own text, the tool results and the person's own words) and gives a counsellor a review task for any figure with no source, charges connected seconds at ₹5 a minute (billed per second, rounded up to the paisa), and records the cost of the Sarvam agent and line per connected minute. A charge is keyed on the attempt, so a repeated delivery never charges twice. `POST /v1/agent/attempts/{id}/result` still accepts a result from any agent holding the token.

Someone in several running campaigns is never rung twice at once: while a call to them may still be going on, the dialler passes over them. The dialler also sweeps attempts with no result 10 minutes after their hard stop as platform failures (the attempt's `swept_at` is set); if Sarvam's result still arrives while the call's token is valid, it replaces that placeholder, so the transcript, the charge, the analysis and any do-not-call request are kept. When another call to the person was placed in between, that later call decides what happens next. The dialler also pauses a run when credit runs out, and pauses it when more than 2% of at least 50 answered calls opt out.

## Own number or the platform's

A workspace can bring its own numbers, or use the platform's. Both channels work the same way.

| | The workspace's own number | The platform's number (default) |
|---|---|---|
| Calls | Register caller IDs in Settings > Compliance (`POST /v1/caller-ids`), optionally on a Sarvam connection of the workspace's own (`trunk_ref` holds its connection id), and attach them to the campaign | Attach no caller ID: the campaign calls from `REACHLOOP_PLATFORM_CALLER_NUMBER` over `REACHLOOP_SARVAM_CONNECTION_ID`. `GET /v1/platform-caller-id` shows it |
| WhatsApp | Connect a WhatsApp Business number in Settings > WhatsApp (`PUT /v1/whatsapp-account`); `DELETE` goes back to the platform's | Send from the `REACHLOOP_WHATSAPP_*` number. `GET /v1/whatsapp-number` shows which number is in use |

- **Nothing switches on its own.** A campaign that attaches caller IDs never falls back to the platform's number, even when none of them is active. A disconnected WhatsApp number is not replaced silently: the workspace goes back to the platform's number only when someone disconnects its own.
- **The same rules apply to both.** The platform's calling number passes the same publish and dial checks as a workspace's: 140-series for promotional campaigns, 1600-series for service campaigns, and declared (`REACHLOOP_PLATFORM_CALLER_DECLARATION_REF`). Its series comes from the number itself, so a number in neither series, such as a non-Indian one, blocks every campaign that would use it. `REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true` lifts the series rule for the platform's number only (for example an ordinary 080 landline); it must still be declared.
- **Replies to a workspace's own WhatsApp number** reach the platform only when that number's WhatsApp Business account is subscribed to the platform's Meta app, whose app secret signs the webhooks. Templates for it are synced from its own business account. A number the workspace disconnects stays on record, with its token erased, so a STOP sent to it is still honoured.

## After a call

1. A connected call queues an `analyse_call` job. The worker fills in the prompt `call_analyser@1.0.0`, asks the model for JSON in the campaign's outcome schema, checks the answer against the schema and then against the template's evidence rules, and asks for one repair if either check fails.
2. A valid outcome at or above the template's confidence threshold starts the playbook. Any other outcome goes to the review queue, and its follow-ups wait for a person.
3. Each playbook step is a row in `journey_jobs` with its own idempotency key. Steps send WhatsApp templates, create counsellor tasks, schedule recalls or stop calling.
   A step can wait after the call (`offset_minutes`) and can depend on what the person said in it (`only_if`, tested on the fields the analyser extracted: `is_set`, `equals` or `includes`). A step whose test fails is kept as `skipped` with `condition_not_met`. In the admissions template (1.5.0) a booked visit is confirmed 5 minutes after the call, a hot lead who asked for the application without booking gets the brochure instead, a warm lead hears from us after 30 minutes, a parent who declined after 2 hours, and an unreached contact after 30 minutes. Every send still waits for message hours.
4. A workspace sends WhatsApp messages from the number it connected, or, without one, from the platform's number (`REACHLOOP_WHATSAPP_*` settings). Webhooks for a connected number go to its workspace. The platform's number is shared, so each send from it is recorded in `whatsapp_sends` and its webhooks are routed from there: a delivery status goes to the workspace that sent the message, a reply that quotes a message goes to its sender, any other reply goes to the workspace that messaged the person last, and STOP goes to every workspace that has messaged them. Webhooks are checked against the app secret's signature and stored encrypted before processing, so a redelivered event changes nothing. Rules with no model handle every reply that asks for something: STOP and its Hindi and Malayalam forms block the number, "call me back" books a callback, and a button or greeting gets an interactive answer (see below). Typed text goes to the WhatsApp assistant (see below), or becomes a counsellor task when it is off.

## WhatsApp conversations

The templates in `channels/library/templates.yaml` are the platform's ready-made follow-ups: `visit_confirmation`, `visit_reminder`, `brochure_and_fees`, `thank_you`, `call_me_back`, `visit_feedback` and `admissions_open`. Each has a header, a footer and quick-reply buttons, names the institution through `{{institution_name}}` so every workspace can use it, and is checked against WhatsApp's limits when it loads. The console shows each one as the parent will see it, with its approval status and what every button does (Settings > WhatsApp).

A tap opens WhatsApp's 24-hour service window, and the conversation (`services/conversations.py`) answers inside it with free session messages, decided by rules with no model:

| The parent taps or writes | The answer |
| --- | --- |
| Book a campus visit, Change the time | A list of the next open visit times, then "how many people?" buttons, then the booking. A booking ends the calls, opens a counsellor task and plans the playbook's visit reminder; a move frees the old places and replans it |
| I'll be there, Get directions | A thank-you and the campus map pin |
| Cancel the visit | Cancels it, frees the places, tells a counsellor and offers another time |
| Send the brochure, Explore courses | The brochure PDF, or a link to the website, or the course enquiry form |
| Call me back, Talk to a counsellor | A call back at the next calling time, confirmed in the chat |
| Not interested | Stops further calls and any planned retry |
| Loved it, It was okay, Not for us | A follow-up offer, with a counsellor task where it helps |
| Hi, Hello, Menu | The main menu as a list |
| Anything else, typed | The WhatsApp assistant (below). With it off, a counsellor task, and a thank-you at most once every 12 hours |

List rows and buttons carry their own ids (`visit_slot:<id>`, `visit_people:<id>:<n>`), so the conversation keeps no state between messages, and every id is checked before it is used. The answer is queued as a `whatsapp_reply` journey job and sent by the worker from the number the person wrote to, each message at most once, and only while the window is open and the number has not opted out. Session replies are free and do not count towards the three follow-ups a day.

What the answers share comes from the workspace's WhatsApp details (website, brochure link, campus location: `PUT /v1/whatsapp-profile`, or Settings > WhatsApp). Without them, the answer says a counsellor will follow up and a task asks one to.

Two Flows in `channels/library/flows/` open as forms inside WhatsApp: `visit_booking` (time, visitors, student's name) and `course_enquiry` (course, current class, best time to call, a question). They have no data endpoint: the open times are passed in when the Flow is sent. Flows are published on the platform's business account, so they are used only in replies from the platform's number, and only once `REACHLOOP_WHATSAPP_FLOWS=true`.

The operator submits the library to the platform number's business account:

```powershell
.venv\Scripts\python -m reachloop.cli whatsapp library                                   # every template, as a parent reads it
.venv\Scripts\python -m reachloop.cli whatsapp submit-templates --dry-run                 # the requests, without sending them
.venv\Scripts\python -m reachloop.cli whatsapp submit-templates [--only visit_reminder]   # submit for approval
.venv\Scripts\python -m reachloop.cli whatsapp publish-flows                              # create and publish the Flows
```

A workspace with its own number submits the same templates on its own business account in WhatsApp Manager; `templates.yaml` has the exact wording.

## The WhatsApp assistant

Typed messages are answered by a model held inside rules (`services/assistant.py`, prompt in `prompts/whatsapp_assistant/`). Taps, forms, greetings and STOP never reach it, and messages from numbers that are not contacts are still dropped.

1. A typed message from a contact is written to their timeline and answered by an `assistant_turn` job 4 seconds later (`REACHLOOP_ASSISTANT_DEBOUNCE_SECONDS`), so a burst of messages gets one answer.
2. The model gets the campaign's goal, script and rules, the approved knowledge pack, the passages retrieved for the question, the facts on record (a booked visit, a scheduled call, whether calls have stopped), and the person's notes and recent timeline. It returns strict JSON: a reply, one action from a fixed list, the updated notes and how sure it is.
3. Code checks the answer: the schema, then the rules (a call time in the next 14 days, a reason for every handoff), then every sentence's figures against the sources; a sentence with an unsourced figure is replaced. An answer that breaks a rule goes back to the model once, with the errors.
4. The action runs through the same code as the buttons. A call is booked after the same checks as "call me back": consent is kept for 7 days, a time outside calling hours moves to the next one, and fixed text confirms the time actually booked. Visit times, the brochure and directions are the rules' own answers. Stopping calls or messages is only offered as buttons for the person to confirm.
5. If the model is still failing after a retry 15 seconds later, gives no usable answer, or is less than 40% sure of its reply, a counsellor gets a task and the person gets the usual thank-you.

**One memory per person.** Every message in and out, and each call's outcome and summary, is a row in `conversation_turns`. The assistant keeps short notes in `contact_memories`: a summary, facts, what the person asked about, open items and the next step. Both are encrypted with the workspace's key. The voice agent's call context carries the notes and recent turns, so a call can open with "You asked about hostel fees on WhatsApp". After an analysed call the assistant runs again: it updates the notes and, if the person wrote in the last 24 hours, sends what the call promised, without repeating the playbook's templates.

**Counsellors stay in charge.** `GET /v1/contacts/{id}/conversation` shows the timeline and notes to staff who may read transcripts, and is audited. `PUT /v1/contacts/{id}/assistant` with `{"paused": true}` stops the assistant for one person: their typed messages become counsellor tasks with no automatic reply. `REACHLOOP_WHATSAPP_ASSISTANT=false` turns it off everywhere.

## Cost to serve

Every vendor cost is a line in `usage_records`, written in the same transaction as the work it pays for. Each line names its journey (campaign and contact) and its step (the call attempt, the journey job, or both for an analysis):

| Step | Lines |
| --- | --- |
| A dial | The Sarvam voice agent (speech and model included) and the telephony line, per connected minute; an unanswered dial costs nothing. Speech and model lines only when an agent reports them itself |
| A knowledge lookup during the call | The query's embedding |
| `analyse_call` | Each billed model request, retries included |
| An `assistant_turn` | Each billed model request, retries and repairs included, and the question's embedding |
| A WhatsApp playbook step | The message (replies inside the service window are free and add no line) |
| Knowledge-set work (no journey) | Document embeddings, staff searches, fact-sheet drafting |

Token prices sit in `llm/models.yaml`; every other price is in `costs/rate_card.yaml`, taken from the technical design's pilot cost model. Each line keeps its quantity, unit and the version of the price list that priced it, so it can be re-priced later, for example once Sarvam's invoices show the real per-minute rates. Give a price list a new version when a price changes.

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
| Conversations | `/v1/contacts/{id}/conversation` (audited), `PUT /v1/contacts/{id}/assistant` |
| Reporting | `/v1/campaigns/{id}/analytics`, `/export.csv` (audited) |
| Workspace | `/v1/workspace`, `/v1/caller-ids`, `/v1/platform-caller-id`, `/v1/whatsapp-number`, `PUT` and `DELETE /v1/whatsapp-account`, `/v1/whatsapp-templates`, `/sync`, `/v1/whatsapp-library`, `GET` and `PUT /v1/whatsapp-profile` |
| Phone | `GET`, `PUT` and `DELETE /v1/inbound-line`; development only: `GET /v1/test-calls`, `POST /v1/campaigns/{id}/test-calls` |
| Agent (per-call token) | `/v1/agent/attempts/{id}/context`, `/tools/{name}`, `/result` |
| Webhooks | `GET` and `POST /v1/webhooks/whatsapp`; Sarvam: `/v1/webhooks/sarvam/calls`, `/v1/webhooks/sarvam/inbound/start` (inbound key), `/v1/webhooks/sarvam/inbound` |

## Containers

`backend/Dockerfile` builds one image for the API, the worker and the dialler (build it from the repository root); `frontend/Dockerfile` builds the console, served by nginx, which forwards `/v1` to the API on the same origin, compresses responses, and sends a strict Content-Security-Policy with the other security headers (`frontend/nginx/security-headers.conf`). To run the whole stack locally from the images:

```powershell
docker compose --profile stack up -d --build    # console on http://127.0.0.1:8080, API on :8000
```

This migrates the database first, then starts the API, worker, dialler and console against the Compose PostgreSQL, with settings from `.env`. The worker and dialler act on whatever is in that database, so against a database with running campaigns and real numbers they send messages and place calls. Start only `api web` to look around.

The API answers `/healthz` while the process is up (liveness) and `/readyz` only while the database answers within 2 seconds (readiness): point the orchestrator's probes at them. Every request body is capped at `REACHLOOP_MAX_REQUEST_BYTES` (21 MB) before it is read, and each API key, agent token or unauthenticated address gets `REACHLOOP_RATE_LIMIT_PER_MINUTE` requests a minute (600, bursts of `REACHLOOP_RATE_LIMIT_BURST`, 60); webhooks and health checks are not limited. The images refuse `REACHLOOP_ENV=prod` like the processes do, until production key management and object storage exist.

## Tests, CI and evaluations

```powershell
cd backend
.venv\Scripts\pytest                   # unit and integration tests
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
.venv\Scripts\alembic check            # the migrations match the models
```

Unit tests need nothing. Integration tests run against the `reachloop_test` database in the Compose service and skip if it is down. They check that the database itself enforces workspace isolation and append-only history, and drive whole flows over HTTP: import to publish; the post-call loop (hot lead, low-confidence review, unanswered retries, do-not-call, a model outage); and the MVP loop (run approval, dialler, every agent tool, billing, analytics and export, stale attempts, dispatch failures, running out of credit, WhatsApp webhooks and template sync, knowledge approval and search, cross-workspace isolation); WhatsApp conversations (booking, moving and cancelling a visit in taps, directions, the brochure, the menu, both Flows, the service window and opt-outs); and the WhatsApp assistant (grounded answers, a call booked from a message, a burst answered once, STOP and a pause never reaching the model, an outage, a repaired answer, and the memory carried into the call and back).

`.github/workflows/ci.yml` runs lint, the migration check, an import check of the agent's tools, every test and the offline evaluations on each push and pull request, and checks the web console's formatting, types and tests and builds it.

| Evaluation | Offline (CI, free) | Live (by hand) | Live gate |
| --- | --- | --- | --- |
| Analyser: `reachloop.evals.call_analysis` | `--oracle` checks the 18 labelled calls and the scoring | Runs the analysis model | Label accuracy ≥ 90%, no invalid answer, no more than 1 point below `baseline.json` |
| Retrieval: `reachloop.evals.retrieval` | `--offline` with the hashing embedder; also an integration test | Needs the BGE-M3 embeddings server | Recall@3 ≥ 0.9, p95 ≤ 300 ms |
| Conversations: `reachloop.evals.conversations` | `--oracle` checks the scenarios and the simulated control plane | Runs the voice agent's model with the production prompt, knowledge pack and tool schemas | ≥ 90% of scenarios pass, no unsourced figure, ≤ 5% invalid tool calls, ≤ 10% replies over 60 words, ≤ 5% replies with a stock chatbot phrase |
| WhatsApp assistant: `reachloop.evals.whatsapp_assistant` | `--oracle` checks the 19 labelled messages and the scoring | Runs each message through `WhatsAppAssistant.ask`: the production prompt, schema, repair round and figure grounding | ≥ 85% of cases pass, ≥ 90% right action, call time and language, no unsourced or forbidden figure, ≤ 5% invalid answers, ≤ 10% replies over 600 characters |

Run the live evaluations on every change to a prompt, a model, a template or the retrieval settings. They spend model credit and print the cost. The conversation evaluation stops at once if the provider rejects the key. Each conversation scenario fixes the caller's lines and checks the tools called and avoided, that the call ends when it should, the figures stated, that the agent says it is an AI when asked and never claims to be a person, and the length and wording of every reply. The scenarios cover a visit booking, a fee in the knowledge pack, a fee not in it, a callback, do-not-call, a wrong number, a language switch, a prompt injection and a caller asking whether they are talking to a person, each in English, Hindi and Malayalam. `--prompt-version` runs an older or candidate prompt for comparison.

## Layout

```
docker-compose.yml          PostgreSQL with pgvector for development
infra/postgres/init.sql     Creates the restricted application role and the test database
.github/workflows/ci.yml    Lint, migrations, tests and offline evaluations
backend/
  migrations/               Alembic: 0001 schema, 0002 row-level security, 0003 post-call loop, 0004 MVP loop,
                            0005 journey costs, 0006 platform WhatsApp number,
                            0007 workspaces' own WhatsApp numbers,
                            0008 WhatsApp conversations, 0009 optional contact name,
                            0010 contact memory, 0011 inbound lines, 0012 call transcripts
  evals/                    Datasets and gates: call_analysis/, retrieval/, conversations/
  src/reachloop/
    domain/                 Pure rules with no I/O, so every rule is unit-tested
      compliance/           Legal and campaign windows in IST, retry bands, dial eligibility
      campaigns/            The five-part CampaignSpec, outcome JSON Schema, publish checks, templates
      calls/                Transcript format, evidence rules, call results and retry outcomes
      imports/              File reader, column mapping, row cleaning, minor flag
      followups.py          Playbook planning, WhatsApp send checks, message window
      grounding.py          Which figures a sentence states and which a source supports
      replies.py            Inbound WhatsApp reply rules: what a tap, choice or Flow asks for
    agent/                  The voice agent: tool schemas, behaviour and grounding, the tools its
                            Sarvam app runs (sarvam_tools.py), voice map
    knowledge/              Document parsing, chunking, embeddings, hybrid search, fact sheets
    channels/               WhatsApp Cloud API adapter, the recording stand-in, Sarvam Voice Agents calls
      library/              Ready-made templates (templates.yaml) and Flows (flows/*.json)
    llm/                    Model registry (models.yaml), providers, gateway with retries and fallbacks
    costs/                  The rate card (rate_card.yaml): vendor prices for everything but model tokens
    prompts/                Versioned prompts as YAML, one folder per prompt
    analysis/               The call analyser
    evals/                  Evaluation runners
    db/                     SQLAlchemy models and workspace-scoped sessions
    services/               Use cases: imports, campaigns, runs and the dialler, agent calls, calls,
                            journeys, reviews, knowledge, WhatsApp and its conversations, billing,
                            analytics, opt-outs, usage lines and cost analysis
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
| The WhatsApp assistant states only approved facts and acts only through rules | `domain/assistant.py` checks every answer, `domain/grounding.py` every figure; actions run through the conversation's own code and the call-back checks |
| WhatsApp only with an opt-in, an approved template and no opt-out | `send_blocks` in `domain/followups.py`, checked again just before each send |
| WhatsApp messages go out 09:00–21:00 IST, at most 3 per contact in 24 hours | `domain/followups.py`; a message outside the window waits for the next one |
| Webhooks come from the provider | `X-Hub-Signature-256` checked with the app secret before anything is stored |
| An outcome below the confidence threshold, or without the evidence its label needs, never triggers follow-ups by itself | `domain/calls/analysis.py`, `analysis/call_analyser.py`; it waits in the review queue |
| Every transcript read and export is audited | `GET /v1/calls/{id}/transcript`, `GET /v1/campaigns/{id}/export.csv` |
| Tenant isolation | Row-level security on every table, plus composite `(workspace_id, id)` foreign keys |
| Phone numbers encrypted; lookups by keyed hash | `security/crypto.py`; uploads, transcripts and webhook bodies are encrypted before storage; the platform's WhatsApp token lives only in the server's settings, and a workspace's own token is encrypted with the workspace's key and erased when the number is disconnected |
| Published versions, audit events, tool logs and the credit ledger cannot change | The application role has no UPDATE or DELETE grant on them; triggers also guard versions, audit events and tool logs |

## Decisions to review

- **Calls run on Sarvam Voice Agents** (from 9 Dec 2026, replacing LiveKit): Sarvam hosts the agent and the telephony, so there is no agent worker or SIP trunk to run. The cost is control: the model's replies are no longer checked sentence by sentence before they are spoken, and the transcript is Sarvam's (see Known gaps).
- **Python and FastAPI for the control plane.**
- **The agent calls the control plane over HTTP** with a per-call token instead of reaching the database, so a compromised agent can see one call at most.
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

- **Never run live:** the Sarvam calling path (placing calls, the result webhook, the agent's tools) and the WhatsApp Cloud API adapter are written against the vendors' documented APIs and tested with fakes. Expect fixes during the Gate 1 test calls.
- **No figure check while speaking:** Sarvam runs the model, so a figure the model states is not replaced before it is spoken. The prompt's rules guard the call; at hang-up every figure the agent spoke is checked against its sources and a counsellor gets a review task to correct any without one. The check reads Sarvam's English transcript, so its false-alarm rate is unknown until the first live calls.
- **No answering-machine result:** Sarvam reports none for Instant Outbound calls. Keep the app's Voicemail setting off so it never leaves a message; a call a machine answered is recorded as connected and goes to the analyser.
- **The transcript is Sarvam's English rendering** of each turn, not the words in the language spoken, and turn latency is no longer measured by ReachLoop.
- **The calling number's series rule is waived:** +91 80642 71393 is an 080 landline, not a 140- or 1600-series number. `REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true` (the operator's decision, 12 Dec 2026) lets it call for every campaign type; confirm this with legal advice and set its real declaration reference before calling real enquiries.
- **DND scrub:** `TableDndRegistry` reads a local table and treats an unknown number as not registered. It must be replaced by the operator scrub and a daily re-scrub job.
- **Production adapters:** the API, worker and dialler refuse to start with `REACHLOOP_ENV=prod` until KMS key wrapping and Mumbai-region object storage exist.
- **Embeddings server:** production retrieval needs an OpenAI-compatible embeddings server with BGE-M3, and the retrieval evaluation's live gate must pass on it.
- **No evaluation baselines:** the analyser's `baseline.json` and the first live conversation and retrieval reports come from the first live runs.
- **Idempotency-Key header:** not implemented generically. Imports, opt-outs, bookings, charges and agent results are idempotent by design.
- **The WhatsApp assistant's live evaluation has not run:** its labelled messages and gate exist and the offline mode runs in CI. Run it live before changing its prompt or model, and before a real number goes live; its Hindi and Malayalam cases need native-speaker review.
- **Tasks are workspace-wide:** they are not yet assigned to a counsellor.
- **Rate limits are per process:** each API process keeps its own counts (600 requests a minute per key or address, bursts of 60). Put the load balancer's or gateway's limit in front in production, and set `FORWARDED_ALLOW_IPS` to its address so clients are told apart.
- **Cost lines are estimates until invoices arrive:** Sarvam's ₹3.50 a minute is its published pay-as-you-go price, its billing pulse is assumed to be a minute, and the telephony rate is assumed (₹0.50 a minute). Reconcile all three against the first invoices, then correct `costs/rate_card.yaml`.

## Next

1. Set up the Sarvam agent app, get a 140- or 1600-series calling number on Sarvam and a WhatsApp number; run the Gate 1 test calls and the live evaluations.
2. Native-speaker review and legal sign-off for Gate 2.
3. DND scrub adapter and daily re-scrub; KMS and object storage adapters (the images in `backend/Dockerfile` and `frontend/Dockerfile` run as soon as they exist); the embeddings server.
4. Phase 3 pilots: grow the evaluation sets from reviewed pilot calls.
