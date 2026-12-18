# Voice calls on Sarvam Voice Agents

How ReachLoop places, answers and records calls. Read this before setting up the Sarvam agent app, ringing a test phone or opening the inbound line.

**Status: built, not live.** Every path here is tested with fakes against Sarvam's documented API. None has handled a real call yet, so expect fixes during the Gate 1 test calls.

- [Set up the agent app](#set-up-the-agent-app)
- [Make a test call to your own phone](#make-a-test-call-to-your-own-phone)
- [Incoming calls](#incoming-calls)
- [What happens during a call](#what-happens-during-a-call)
- [Agent tools](#agent-tools)
- [Call results and billing](#call-results-and-billing)

## Set up the agent app

The voice agent is an app on Sarvam Voice Agents (apps.sarvam.ai). Set it up once in the Sarvam dashboard.

1. **A number.** Rent one under Deploy > Phone Numbers (KYC first), or connect your own telephony. Put the connection id in `REACHLOOP_SARVAM_CONNECTION_ID` and the number in `REACHLOOP_PLATFORM_CALLER_NUMBER`. Promotional campaigns need a declared 140-series number and service campaigns a declared 1600-series one. Otherwise the dial checks block every call (see [the series waiver](#the-calling-number-series-waiver)).
2. **Agent variables.** Declare `call_instructions`, `contact_name`, `reachloop_api_url`, `reachloop_attempt_id`, `reachloop_token`, `opening_line` and `opening_language`. The dialler fills them in on every call.
3. **First message and prompt.**
   - Set the first message to `{{opening_line}}` and nothing else. That variable carries the campaign's approved opening, which says who is calling, from where and why.
   - Never leave Sarvam's default greeting ("Hi, I am … calling from Sarvam, how can I help you today?"). So far Sarvam has ignored the dialler's first-message override on every call and spoken the app's own greeting, so the opening has to come from this variable.
   - Set the prompt to `{{call_instructions}}` and nothing else. ReachLoop builds the instructions from the versioned prompt in `prompts/voice_agent/`, so prompt changes stay in the repository and go through the evaluations.
4. **Tools.** Every tool forwards its call to the agent API, which holds the rules. There are two ways to add them:
   - **API tools in the dashboard** (the usual way). Run `python -m reachloop.cli sarvam-tools` and copy each tool from its sheet. The sheet is generated from the schemas the API checks arguments against, and gives each tool's name, description, URL (`POST {REACHLOOP_PUBLIC_API_URL}/v1/agent/tools/{name}`), header and body parameters. Three rules matter:
     - Put the call token in the `X-ReachLoop-Token` header: type `@` and pick `reachloop_token`, with no other text in the value.
     - Never put a variable in the URL. Sarvam fills variables only in headers, the query and the body, so a URL like `/v1/agent/attempts/{{reachloop_attempt_id}}/tools/...` arrives with the placeholder still in it. On the first live calls (16–18 December 2026) every tool call failed this way, and the agent told parents visits were booked when nothing was.
     - Delete any tool the sheet does not list, such as `verify_identity` or `book_counselling_appointment`. A tool the code does not have is refused on every call.

     Hanging up and switching language are Sarvam's built-in tools, not API tools: End call is always on, and turn on **Switch language during call** in the conversation settings. Without ReachLoop's own `end_call`, a call that reached voicemail is not marked as such by the agent; the call analyser labels it instead.
   - **Code tools**, if Sarvam has enabled them for the account (on request). Upload `backend/src/reachloop/agent/sarvam_tools.py`. These tools also switch the call's language and hang up themselves.

   Check the tools on a test call: the tool calls show in the call's transcript in the console and in the `tool_invocations` table. The API logs a warning with the event `agent.tool_misconfigured` when a tool sends an unfilled variable or a tool name the code does not have; `python -m reachloop.cli logs search --event agent.tool_misconfigured` lists them.
5. **Settings.** Take the starting language from the call (the dialler sets it). Allow the campaign's languages and choose a voice for each that matches `agent/voices.yaml`. Then set the cost limits below.
6. **Commit a version.** Put its number in `REACHLOOP_SARVAM_APP_VERSION`. Put the org, workspace and app ids and the Voice Agents API key in the other `REACHLOOP_SARVAM_*` settings.
7. **Make the API reachable.** Set `REACHLOOP_PUBLIC_API_URL` to a public HTTPS address of the API. Sarvam calls it for every tool call and posts every result to `/v1/webhooks/sarvam/calls`. A tunnel to a development machine works for testing.

Until all six `REACHLOOP_SARVAM_*` calling settings are set, the dialler records its jobs and places no call.

### Cost limits in the app

Sarvam bills every connected minute, rounded up to the whole minute, and an answering machine counts as connected. These settings are in the app's conversation settings and cannot be sent with a call, so ReachLoop cannot enforce them itself:

- **Max call length: 5 minutes.** This is the only setting that actually ends a long call. It must not be longer than any campaign's hard stop (`calling.hard_stop_seconds`, 8 minutes by default). The prompt asks the agent to start wrapping up at the soft wrap (3 minutes). A result more than 30 seconds past its campaign's hard stop is logged as a warning and flagged `over_max_length` in its `call.provider_result` audit event. That flag means this setting is missing or too long.
- **Nudge quiet callers: on,** with two short nudges about 5 seconds apart, for example "Hello, can you hear me?" and then "I'll try you another time. Goodbye."
- **Hang up after unanswered nudges: on.** On voicemail or dead air the call then ends after about 15 seconds instead of running on, so it costs one billed minute.
- **Voicemail: off.** Turned on, it leaves a recorded message from the agent. Sarvam's result would not say the call reached a machine, and the analyser would read the agent talking to itself. The nudges end those calls instead.

Confirm all three on a test call: ring a phone, let it go to voicemail, and check the result's duration.

### Making the agent sound natural

These settings shape how natural a call sounds as much as the prompt does, and none of them can be set per call. Treat the values below as starting points and confirm them by listening to test calls:

- **Voice:** Bulbul V4 for every language, with a conversational voice. `voices.yaml` still lists Bulbul V3 for Malayalam, and V3 reaches end of life on 30 November 2026.
- **Speaking speed:** close to 1.0x.
- **Let callers interrupt:** on, with **Eagerness to respond** at Normal.
- **Temperature:** the default, 0.3.
- **Background sound:** "Quiet office", at a low volume.

A pause before a reply is the clearest sign that a machine is on the line, so keep tool calls fast.

Sarvam has no setting to wait for the person to speak before the first message: the opening line is always spoken as soon as the call connects. People often say "Hello?" over it, so admissions 1.8.0 keeps the opening to about 20 words, and from `voice_agent` 1.5.0 the agent answers "Hello?" or "Who is this?" by saying who it is in a few words and asking its question again.

### The calling number series waiver

The number bought so far, +91 80642 71393, is an ordinary 080 landline, not a 140- or 1600-series number. `REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true` lets it call for every campaign type; the operator decided this on 12 December 2026. The waiver applies only to the platform's number, and the number must still be declared. `REACHLOOP_PLATFORM_CALLER_DECLARATION_REF` holds a placeholder for development. Before any real enquiry is called, get legal advice on the waiver and replace the placeholder with the real DLT declaration reference.

## Make a test call to your own phone

Until the platform has a declared calling number, the dial checks block every campaign. To hear the agent anyway, list the team's phones in `REACHLOOP_TEST_CALL_NUMBERS` and make sure the API is reachable at `REACHLOOP_PUBLIC_API_URL`. This setting works in development only and is refused in production.

```powershell
.venv\Scripts\python -m reachloop.cli test-call --workspace <id> --campaign <id> --to 98XXXXXXXX --name "Your name"
```

The command rings that phone from `REACHLOOP_PLATFORM_CALLER_NUMBER` using the campaign's current draft.

- **Checks.** Only the caller-ID checks and the WhatsApp template approval are set aside; the draft must pass every other publish check.
- **Isolation.** The call runs on a separate archived campaign, `[test] <name>`, so the real campaign's versions, contacts and results stay untouched. It still uses the real instructions, tools and result webhook.
- **Analysis.** Run the worker to see the call analysed.
- **Limits.** Calling hours are not applied, but a number that has opted out is never rung.

The console offers the same thing: open the campaign, then **Phone** > **Test call**. It lists the phones in `REACHLOOP_TEST_CALL_NUMBERS`, masked, and links to the call's page once the phone rings.

## Incoming calls

A landline cannot place campaign calls, but anyone may call it. To have the agent answer, open the campaign in the console and choose **Phone** > **Incoming calls** > **Answer calls with this campaign**.

- **The campaign.** The console snapshots the draft into an archived `[inbound] <name>` campaign. The draft must pass every publish check except the one on the calling number. Calls to `REACHLOOP_PLATFORM_CALLER_NUMBER` are then answered with that campaign's persona, knowledge, languages and tools.
- **One workspace per number.** Only one workspace can answer a given number.
- **Callers.** A caller becomes a contact on their first call. The call is recorded, analysed and followed up like an outbound one, and charged per connected minute. Callers are never dialled back automatically.
- **When the line is unavailable.** If credit is below `REACHLOOP_MIN_CREDIT_BALANCE_INR`, or the line is turned off, callers hear that the line cannot take calls and nothing is recorded.
- **Prompt and opening.** The agent follows the `voice_agent_inbound` prompt and opens with "Thanks for calling …, this is …. I'm an AI assistant, and this call is recorded. How can I help?" in English, Hindi or Malayalam. The Hindi and Malayalam versions await native-speaker review.

### One-time setup on Sarvam

Sarvam's docs do not describe the on-start API's request and response, so check each step against the dashboard.

1. Set `REACHLOOP_SARVAM_INBOUND_KEY` to a long random value and restart the API. While it is unset, every incoming call is refused.
2. Check that the agent app declares `opening_line` and `opening_language` and that its first message is `{{opening_line}}` (steps 2 and 3 of the [app setup](#set-up-the-agent-app)). Incoming calls get that line from the on-start API.
3. Configure the app's **on-start API**:
   - **Request.** `POST {REACHLOOP_PUBLIC_API_URL}/v1/webhooks/sarvam/inbound/start`, with the header `X-ReachLoop-Key: <the key>` or `?key=<the key>` on the URL. Send the caller's number as `user_phone_number` and the number dialled as `agent_phone_number`.
   - **Response.** Map each field of the response to the agent variable of the same name: `call_instructions`, `contact_name`, `reachloop_api_url`, `reachloop_attempt_id`, `reachloop_token`, `opening_line` and `opening_language`.
4. Commit a new app version and set it in `REACHLOOP_SARVAM_APP_VERSION`.
5. Under **Deploy > Inbounds > Create Inbound**, enter:
   - the app and that version;
   - the platform's connection and number;
   - the hours to answer;
   - the webhook `{REACHLOOP_PUBLIC_API_URL}/v1/webhooks/sarvam/inbound`.

   The API accepts the result only with the call's token, which the on-start API set.

## What happens during a call

1. **Build the context.** The dialler opens a call attempt and signs a token that works only for that attempt and expires shortly after the call's hard stop. It then builds the call's context: instructions from the `voice_agent` prompt, the approved knowledge pack, the contact's details and the verbatim opening line. Every context it builds is audited.
2. **Place the call.** The dialler asks Sarvam to place it with `POST https://apps.sarvam.ai/api/outbounds/v1/orgs/{org}/workspaces/{workspace}/outbounds`. The request carries:
   - the agent app and its version;
   - the caller number and its Sarvam connection;
   - the contact's number;
   - the opening line as the first message, in the contact's language;
   - the agent variables listed in [the app setup](#set-up-the-agent-app).

   The request is resent only when the connection was refused, so a contact is never dialled twice. Sarvam's agent holds no database credentials.
3. **Open the call.** Once a person is on the line, the agent speaks the AI disclosure and the recording notice verbatim, then follows `{{call_instructions}}`.
4. **Use tools.** Every tool call goes to `POST /v1/agent/tools/{name}` with the attempt's token in the `X-ReachLoop-Token` header (dashboard API tools), or to `POST /v1/agent/attempts/{id}/tools/{name}` with it as a bearer token (code tools). The token names the attempt. The API validates the arguments against a strict schema, applies the rules and logs the call.
5. **Report the result.** When the call ends, Sarvam posts its result to `POST /v1/webhooks/sarvam/calls` (see [Call results and billing](#call-results-and-billing)).

**Concurrency and sweeping.**

- **No overlapping calls.** A person in several running campaigns is never rung twice at once. While a call to them may still be in progress, the dialler passes them over.
- **Sweeping stale attempts.** An attempt with no result 10 minutes after its hard stop is swept as a platform failure, and its `swept_at` is set.
- **Late results.** If Sarvam's result arrives later, while the call's token is still valid, it replaces the placeholder, so the transcript, the charge, the analysis and any do-not-call request are kept. If another call to the person was placed in between, that later call decides what happens next.
- **Automatic pauses.** The dialler pauses a run when credit runs out, or when more than 2% of at least 50 answered calls opt out. It also pauses a run when the calling provider refuses the platform's key or credit (HTTP 401, 402 or 403), shown as "Calling service unavailable"; resume the run once the provider account is fixed.

## Agent tools

| Tool | Rule |
| --- | --- |
| `lookup_knowledge` | Hybrid search over the approved set with a 1-second budget. If nothing is found, a counsellor task is created with the question |
| `list_visit_slots` | Open slots at least 2 hours ahead, at most 3 |
| `book_visit` | Only a slot from the last list, within capacity, once per call |
| `schedule_callback` | Within 14 days and inside the calling windows |
| `switch_language` | Only to a language the campaign offers; the Sarvam call switches with it |
| `mark_do_not_call` | Blocks the number on every channel |
| `record_whatsapp_opt_in` | Records consent, with the call as proof |
| `end_call` | Says goodbye and hangs up, even if the API does not answer |

## Call results and billing

Sarvam's result carries the status (connected, no answer, busy or failed), the connected seconds and the transcript.

- **Authentication.** Sarvam does not sign these webhooks. The dialler puts the attempt's token in the webhook metadata, Sarvam echoes it back, and the result is accepted only with that token. `POST /v1/agent/attempts/{id}/result` also accepts a result from any agent that holds the token.
- **Outcome.** A connected call's outcome comes from its logged tool calls. Do-not-call wins. Otherwise a callback is the outcome, unless a visit was booked. Otherwise the analyser decides.
- **Retries.** When a call fails for a reason on Sarvam's or the carrier's side, it is retried without using up one of the contact's attempts. Any other failure uses one. Failed calls are retried after 2 minutes; unanswered calls wait for the next time band.
- **Figure check.** Every figure the agent spoke is checked against what it was given: the knowledge pack, the call context, the opening, the campaign's own text, the tool results and the person's own words. A counsellor gets a review task for any figure without a source.
- **Silent pickups.** A connected call in which the person said nothing, and no tool call shows they took part, is recorded as unanswered with `amd_result` `silent`. It is retried in another band, not analysed and not charged.
- **Promises.** After analysis, a counsellor gets a task when the family asked for a counsellor, or when the agent said a visit or call-back was booked and no tool call booked it. See [Campaigns](campaigns.md).
- **Billing.** Connected seconds are charged at ₹5 a minute, billed per second and rounded up to the paisa. The Sarvam agent and line costs are recorded per connected minute. A charge is keyed on the attempt, so a repeated delivery never charges twice.

### Known limits of this path

- **No figure check while speaking.** Sarvam runs the model, so a figure is not replaced before it is spoken. The prompt's rules guard the call, and the check at hang-up catches the rest. That check reads Sarvam's English transcript, so its false-alarm rate is unknown until the first live calls.
- **No answering-machine detection.** Sarvam reports none for Instant Outbound calls. Keep the app's voicemail setting off so it never leaves a message, and let the quiet-caller nudges end the call (see [Cost limits in the app](#cost-limits-in-the-app)). A call that a machine answered is recorded as connected, billed one minute and goes to the analyser.
- **The transcript is Sarvam's English rendering** of each turn, not the words in the language spoken. ReachLoop no longer measures turn latency.
