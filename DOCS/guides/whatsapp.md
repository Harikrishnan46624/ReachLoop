# WhatsApp: follow-ups, conversations and the assistant

How ReachLoop sends WhatsApp messages, routes replies and answers parents.

**Status: built, not live.** The Cloud API adapter is tested with fakes and has not sent from a real number yet. With `REACHLOOP_WHATSAPP_MODE=recording`, the worker records messages instead of sending them.

- [Sending and routing](#sending-and-routing)
- [Templates](#templates)
- [Conversations](#conversations)
- [Flows](#flows)
- [The WhatsApp assistant](#the-whatsapp-assistant)

## Sending and routing

- **Which number sends.** A workspace sends from the number it connected. Without one, it sends from the platform's number (the `REACHLOOP_WHATSAPP_*` settings).
- **Routing on the shared number.** Webhooks for a connected number go to its workspace. The platform's number is shared, so each send from it is recorded in `whatsapp_sends`, and its webhooks are routed from that table:

  | Event | Goes to |
  | --- | --- |
  | Delivery status | The workspace that sent the message |
  | Reply quoting a message | The workspace that sent the quoted message |
  | Any other reply | The workspace that messaged the person last |
  | STOP | Every workspace that has messaged the person |

- **Webhook integrity.** Each webhook's signature is checked against the app secret, and the body is stored encrypted before it is processed. A redelivered event changes nothing.
- **Replies handled by rules.** Fixed rules, with no model, handle every reply that asks for something:
  - STOP, in English, Hindi or Malayalam, blocks the number.
  - "Call me back" books a callback.
  - A button tap or a greeting gets an interactive answer (see [Conversations](#conversations)).

  Typed text goes to [the assistant](#the-whatsapp-assistant). When the assistant is off, typed text becomes a counsellor task.
- **Send rules.**
  - A message needs an opt-in, an approved template and no opt-out; these are checked again just before each send.
  - Messages go out only between 09:00 and 21:00 IST, at most 3 to a contact in 24 hours.
  - **Free inside the service window.** If the person wrote to us in the last 24 hours, a playbook step goes out as a free session message instead of the paid template: the same words, with the quick replies as reply buttons carrying the same ids (a list when there are more than three). This needs at least 10 minutes of the window left and the same number the person wrote to; otherwise the template goes out. The step still counts towards the 3-a-day limit and records no cost line. Only templates from the library are sent this way.
- **At most once.** A message row is written before the provider is called. If the worker dies mid-send, the message is marked `delivery_unknown` rather than sent twice.
- **Ticks both ways.** Our messages show sent, delivered and read ticks in the console, from WhatsApp's status webhooks. The person sees blue ticks on their own messages once we answer:
  - When an answer goes out (from the rules, the assistant or a counsellor), their newest message is marked read just before it, from the number they wrote to. This also marks every earlier message read.
  - While the assistant writes, they also see "typing...". It clears when the answer arrives, or after 25 seconds.
  - Messages nobody has answered stay grey. This includes the time a counsellor has paused the assistant for that person, until the counsellor replies.
  - A receipt that fails is logged as `whatsapp.read_receipt_failed` and never holds up the reply. `REACHLOOP_WHATSAPP_READ_RECEIPTS=false` turns read receipts off.

## Templates

The templates in `channels/library/templates.yaml` are the platform's ready-made follow-ups: `visit_confirmation`, `visit_reminder`, `brochure_and_fees`, `thank_you`, `call_me_back`, `visit_feedback` and `admissions_open`.

- **Structure.** Each template has a header, a footer and quick-reply buttons.
- **Reuse.** Each one names the institution through `{{institution_name}}`, so every workspace can use it.
- **Validation.** Each one is checked against WhatsApp's limits when it loads.
- **Preview.** In the console (Settings > WhatsApp), each template appears as the parent will see it, with its approval status and what every button does.

The operator submits the library to the business account of the platform's number:

```powershell
.venv\Scripts\python -m reachloop.cli whatsapp library                                   # every template, as a parent reads it
.venv\Scripts\python -m reachloop.cli whatsapp submit-templates --dry-run                 # the requests, without sending them
.venv\Scripts\python -m reachloop.cli whatsapp submit-templates [--only visit_reminder]   # submit for approval
.venv\Scripts\python -m reachloop.cli whatsapp publish-flows                              # create and publish the Flows
.venv\Scripts\python -m reachloop.cli whatsapp check                                      # is the platform number ready?
```

`whatsapp check` asks Meta about the platform's number and prints one line per check. Each line is `OK`, `WARN`, `WAIT` (Meta has not decided) or `FAIL`. It exits with 1 until the number is ready. Every call is a read; nothing is changed. It checks:

- **The token.** It must be a system-user token that never expires. It needs `whatsapp_business_messaging` and `whatsapp_business_management` on this business account.
- **The number.** It must be connected and verified, with an approved display name and a quality rating that is not red. It must not be one of Meta's +1 555 test numbers. It must match `REACHLOOP_WHATSAPP_DISPLAY_NUMBER`.
- **The webhook.** An app must be subscribed to the business account, and the app secret and verify token must be set.
- **The templates.** Every template in the library must be approved in each of its languages. If Meta files one under a different category, it is a warning: the price per message changes.
- **The Flows.** They must be published, but only when `REACHLOOP_WHATSAPP_FLOWS` is on.

A workspace with its own number submits the same templates on its own business account in WhatsApp Manager; `templates.yaml` has the exact wording.

## Conversations

A tap opens WhatsApp's 24-hour service window. Inside it, the conversation code (`services/conversations.py`) answers with free session messages, decided by rules with no model.

| The parent taps or writes | The answer |
| --- | --- |
| Book a campus visit, Change the time | A list of the next open visit times, then "how many people?" buttons, then the booking. A booking ends the calls, opens a counsellor task and plans the playbook's visit reminder. A move frees the old places and replans the reminder |
| I'll be there, Get directions | A thank-you and the campus map pin |
| Cancel the visit | Cancels the visit, frees the places, tells a counsellor and offers another time |
| Send the brochure, Explore courses | The brochure PDF, a link to the website, or the course enquiry form |
| Call me back, Talk to a counsellor | A call back at the next calling time, confirmed in the chat |
| Not interested | Stops further calls and any planned retry |
| Loved it, It was okay, Not for us | A follow-up offer, with a counsellor task where it helps |
| Hi, Hello, Menu | The main menu, as a list |
| Anything else, typed | The WhatsApp assistant. When the assistant is off, a counsellor task, and a thank-you at most once every 12 hours |

- **No stored state.** List rows and buttons carry their own ids (`visit_slot:<id>`, `visit_people:<id>:<n>`), so the conversation keeps no state between messages. Every id is checked before it is used.
- **Sending replies.**
  - Each answer is queued as a `whatsapp_reply` journey job and sent by the worker from the number the person wrote to.
  - Each message is sent at most once, only while the service window is open, and only if the number has not opted out.
  - Session replies are free and do not count toward the three follow-ups a day.
- **Shared details.** The answers use the workspace's WhatsApp details: website, brochure link and campus location (`PUT /v1/whatsapp-profile`, or Settings > WhatsApp). If a detail is missing, the answer says a counsellor will follow up, and a task asks one to.

## Flows

Two Flows in `channels/library/flows/` open as forms inside WhatsApp:

- `visit_booking`: time, visitors and the student's name;
- `course_enquiry`: course, current class, best time to call and a question.

The Flows have no data endpoint, so the open visit times are passed in when the Flow is sent. They are published on the platform's business account, so they are used only in replies from the platform's number, and only once `REACHLOOP_WHATSAPP_FLOWS=true`. Until then, the same requests are answered with lists and buttons.

## The WhatsApp assistant

Typed messages are answered by a model that works inside rules (`services/assistant.py`; the prompt is in `prompts/whatsapp_assistant/`). Taps, forms, greetings and STOP never reach it, and messages from numbers that are not contacts are dropped.

1. **Debounce.** A typed message from a contact is written to their timeline and answered by an `assistant_turn` job 4 seconds later (`REACHLOOP_ASSISTANT_DEBOUNCE_SECONDS`). A burst of messages gets one answer.
2. **Inputs.** The model receives:
   - the campaign's goal, script and rules;
   - the approved knowledge pack, and the passages retrieved for the question;
   - the facts on record: a booked visit, a scheduled call, whether calls have stopped;
   - the person's notes and recent timeline.

   It returns strict JSON: a reply, one action from a fixed list, the updated notes and how sure it is.
3. **Validation.** Code checks the answer in three passes:
   - against the schema;
   - against the rules: a call time in the next 14 days, and a reason for every handoff;
   - against the rules: a `schedule_call` answer whose reply still asks a question (asking for a time and booking one at once) is sent back;
   - every sentence's figures against the sources: the knowledge pack, the passages, what is on record, the current time, the calling hours and the messages we already sent. Never the person's own figures, the notes or a call summary.

   An answer that breaks a rule goes back to the model once, with the errors. A reply with an unsourced figure also goes back once, naming the figure, so the model can rewrite it. Only if the rewrite still has one, or the rewrite call fails, is that sentence replaced: with "A counsellor will confirm the exact figure for you" for an amount, and "A counsellor will confirm the details with you" for a date, time or count.
   - **No repeats.** A reply that mostly repeats something we already sent is dropped: after a call, anything sent in the last day; after a message, our last message.
4. **Actions.** The chosen action runs through the same code as the buttons.
   - **Calls.** A call is booked after the same checks as "call me back": consent is kept for 7 days, a time outside calling hours moves to the next calling time, and fixed text confirms the time actually booked. While calling is running, the confirmation says the AI assistant will call, not a counsellor; a person who wants a counsellor gets a handoff.
   - **Visits, brochure, directions.** These are the rules' own answers.
   - **Stopping.** Stopping calls or messages is only offered as buttons for the person to confirm.
5. **Fallback.** The assistant hands over to a person when the model is still failing after a retry 15 seconds later, gives no usable answer, or is less than 40% sure of its reply. A counsellor then gets a task and the person gets the usual thank-you.

### One memory per person

- **Timeline.** Every message in and out, and each call's outcome and summary, is a row in `conversation_turns`.
- **Notes.** The assistant keeps short notes in `contact_memories`: a summary, facts, what the person asked about, open items and the next step. Both tables are encrypted with the workspace's key. From prompt 1.5.0 the notes hold only what the person said and what the system did, dates exactly as given, and a promise stays an open item until the record shows it done.
- **Into the call.** The voice agent's call context carries the notes and recent turns, so a call can open with "You asked about hostel fees on WhatsApp".
- **After the call.** After an analysed call, the assistant runs again. It updates the notes and, if the person wrote in the last 24 hours, sends what the call promised, without repeating the playbook's templates.
- **Documents sent.** Every document sent on WhatsApp is kept on record, whether the assistant sent it or a counsellor did. This includes the brochure and anything from the document library. Both the assistant and the voice agent are told what was sent and when, even after those messages have scrolled out of the recent timeline, so they do not send it again unless asked.

### Counsellors stay in charge

- **Reading.** `GET /v1/contacts/{id}/conversation` shows the timeline and notes to staff who may read transcripts. Every read is audited.
- **Replying by hand.** When the assistant cannot answer, a counsellor replies from the person's page in the console (People, then the person, then *Reply on WhatsApp as a counsellor*). The API is `POST /v1/contacts/{id}/whatsapp` with `text`, `document`, or both. `document` is `"brochure"` or `"doc:<name>"` from the document library. Include a fresh `client_ref` with each message: sending the same one twice sends the message once. `done_tasks: true` closes the person's open reply tasks. The message goes out as a free session message from the number the person wrote to, and only inside the 24-hour window their last message opened. Outside it the call returns `409 window_closed`. The message is written to the timeline as the counsellor's, so the assistant's next reply and the next call build on it, and messages it answered are not answered again by the assistant. Roles that work tasks may send; each send is audited as `whatsapp.counsellor_sent`.
- **Document library.** Besides the brochure, admins can list up to 20 more documents, each a name and a public `https` link to a PDF: fee sheets, hostel guides, forms. They are set in Settings > WhatsApp, or as `documents` in `PUT /v1/whatsapp-profile`. Counsellors can send only documents from this list.
- **Pausing for one person.** `PUT /v1/contacts/{id}/assistant` with `{"paused": true}` stops the assistant for that person. Their typed messages become counsellor tasks with no automatic reply.
- **Turning it off.** `REACHLOOP_WHATSAPP_ASSISTANT=false` turns the assistant off everywhere.
