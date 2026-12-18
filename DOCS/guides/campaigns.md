# Campaigns: from draft to follow-up

How a campaign is set up, approved, run and followed up through the v1 API. The console drives the same endpoints. The interactive reference is at `http://127.0.0.1:8000/docs` while the API runs.

- [A campaign end to end](#a-campaign-end-to-end)
- [Own number or the platform's](#own-number-or-the-platforms)
- [After a call](#after-a-call)

## A campaign end to end

1. **Create a draft.** `POST /v1/campaigns` with `{"name": "2027-28 intake"}` creates a draft from the Admissions template.
2. **Import contacts.**
   - `POST /v1/contact-imports` (multipart: `file`, `campaign_id`) returns a suggested column mapping.
   - `POST /v1/contact-imports/{id}/commit`, sent with the mapping, imports the rows and returns a report of every rejected or duplicate row.
   - Only the student's name and a mobile number are required. A campaign can take any number of import batches; `GET /v1/campaigns/{id}/contact-imports` lists them.
3. **Prepare knowledge.**
   - Create a set with `POST /v1/knowledge-sets`, then upload the prospectus and fee sheet to `/documents`.
   - `/fact-sheet/generate` drafts the facts the agent may state, and drops any fact whose figures are not in its source passage.
   - A person checks and edits the facts (`PUT /fact-sheet`), then approves the set (`/approve`). Calls use only approved knowledge.
4. **Open visit slots.** `POST /v1/visit-slots` opens campus-visit slots with a capacity. The agent books only these slots.
5. **Choose the numbers** (see [Own number or the platform's](#own-number-or-the-platforms)).
   - **Calling.** Register caller IDs of your own (`POST /v1/caller-ids`) and attach them in `caller_id_ids`, or attach none to call from the platform's number.
   - **WhatsApp.** Optionally connect your own number (`PUT /v1/whatsapp-account`), then sync template status from the account of the number in use (`POST /v1/whatsapp-templates/sync`).
   - **Knowledge.** Set `knowledge.knowledge_set_id` in the draft (`PATCH /v1/campaigns/{id}/draft`).
6. **Publish.** `POST /v1/campaigns/{id}/versions/1/publish` freezes the version, or returns everything that is still missing.
7. **Start calling.** `POST /v1/campaigns/{id}/runs` is the approval step, audited with the caller's identity. It checks:
   - the declared calling number (the campaign's caller ID, or the platform's);
   - approved knowledge;
   - a voice for every language;
   - a credit balance above the minimum.
8. **Run.** The dialler places calls inside the legal and campaign windows, newest enquiries and requested callbacks first. Unanswered calls are retried in the untried band people are most likely to answer in. A campaign can open on WhatsApp first, run an A/B test of its opening, and leave alone families another campaign has just called; see [Growth and savings](growth-and-savings.md). Pause, resume or stop a run with `/runs/current/{action}`.
9. **Report.**
   - `GET /v1/campaigns/{id}/analytics` shows the funnel from contacts through booked and attended visits to admissions, with spend, the cost of each step, savings and any A/B result. Its `stages` block counts each family once at the furthest step they reached, with who is stuck at each step, the biggest drop-off and what to do next; `returns` and `weekly` give the return on spend and the last eight weeks. The Results tab leads with them (see [Growth and savings](growth-and-savings.md#the-admission-funnel-on-the-results-tab)).
   - `/export.csv` gives one row per contact, with masked numbers.
   - `GET /v1/contacts` and `GET /v1/calls` list the people and calls behind the numbers.

## Own number or the platform's

A workspace can bring its own numbers or use the platform's. Calls and WhatsApp work the same way with either.

| | The workspace's own number | The platform's number (default) |
| --- | --- | --- |
| Calls | Register caller IDs in Settings > Compliance (`POST /v1/caller-ids`) and attach them to the campaign. A caller ID can use a Sarvam connection of the workspace's own; `trunk_ref` holds its connection id | Attach no caller ID. The campaign then calls from `REACHLOOP_PLATFORM_CALLER_NUMBER` over `REACHLOOP_SARVAM_CONNECTION_ID`. `GET /v1/platform-caller-id` shows it |
| WhatsApp | Connect a WhatsApp Business number in Settings > WhatsApp (`PUT /v1/whatsapp-account`). `DELETE` switches back to the platform's number | Sends from the `REACHLOOP_WHATSAPP_*` number. `GET /v1/whatsapp-number` shows which number is in use |

- **Nothing switches on its own.**
  - A campaign that attaches caller IDs never falls back to the platform's number, even when none of them is active.
  - A disconnected WhatsApp number is not replaced silently. The workspace goes back to the platform's number only when someone disconnects its own number.
- **The same rules apply to both numbers.**
  - The platform's calling number must pass the same publish and dial checks as a workspace's: 140-series for promotional campaigns, 1600-series for service campaigns, and declared (`REACHLOOP_PLATFORM_CALLER_DECLARATION_REF`).
  - The series is read from the number itself, so a number in neither series, such as a non-Indian one, blocks every campaign that would use it.
  - `REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true` lifts the series rule for the platform's number only. The number must still be declared.
- **Replies to a workspace's own WhatsApp number.**
  - Replies reach the platform only when the number's WhatsApp Business account is subscribed to the platform's Meta app, whose app secret signs the webhooks.
  - Templates for the number are synced from its own business account.
  - A number the workspace disconnects stays on record with its token erased, so a STOP sent to it is still honoured.

## After a call

1. **Analysis.** A connected call queues an `analyse_call` job. The worker:
   - fills in the prompt `call_analyser@1.2.0`, which lists each outcome field with its options and the campaign's description of it, and says when a field is null;
   - asks the model for JSON in the campaign's outcome schema;
   - drops repeated items from list fields and cuts them to their `maxItems`;
   - checks the answer against the schema, then against the template's evidence rules;
   - asks for one repair if either check fails.

   A call that was picked up but where nobody said anything never reaches the analyser. It is recorded as unanswered (`amd_result` `silent`), retried in another band and not charged.
2. **Routing.** An outcome that is valid and at or above the template's confidence threshold starts the playbook. Any other outcome goes to the review queue (`/v1/review-queue`), and its follow-ups wait for a person. Reviewers are held to the outcome schema but not to the evidence rules, because a person may know something the transcript does not show.
3. **Tasks from the call itself.** Whatever the playbook does, the analysed call adds:
   - a call-back task, due at once, when the family asked for a counsellor (`counsellor_requested`, the `counsellor_callback` next step, or the agent saying a counsellor will call);
   - for an outcome sent to review, a review task due in an hour, or in 15 minutes if the agent promised something no tool recorded. Submitting the review closes the task;
   - for a trusted outcome, a task due in 15 minutes to confirm with the family any visit or call-back the agent said was booked when no tool call booked it (`domain/calls/promises.py`).
4. **Playbook.** Each playbook step is a row in `journey_jobs` with its own idempotency key. A step can send a WhatsApp template, create a counsellor task, schedule a recall or stop calling.
   - **Delays and conditions.** A step can wait after the call (`offset_minutes`) and can depend on what the person said (`only_if`, tested on the fields the analyser extracted with `is_set`, `equals` or `includes`).
   - **Skipped steps.** A step whose test fails is kept as `skipped` with `condition_not_met`.
5. **The Admissions template (1.8.0).** 1.8.0 has a shorter opening, asks one thing at a time, adds the `counsellor_requested` field and the `counsellor_callback` next step, and lists each question topic once.

   | Outcome | Follow-up |
   | --- | --- |
   | Visit booked | Confirmation, 10 minutes after the call |
   | Hot lead without a booked visit | The brochure, after 10 minutes |
   | Warm lead | A message after 10 minutes, and a call 3 days later unless they replied on WhatsApp |
   | Parent who declined | A message after 10 minutes |
   | Not reached | A message after 10 minutes |
   | Visit booked, on the day | A morning-of check 3 hours before the slot |
   | Marked as a no-show | A message offering a new time after an hour, and a call the next day unless the family replied |

   Every send still waits for message hours.
6. **WhatsApp.** Follow-ups are sent from the workspace's own number, or from the platform's. See [WhatsApp](whatsapp.md) for routing, replies and the assistant.
7. **Model outages.** An analysis that fails after 5 attempts is stored as `unanalysed` and sent to review. A model outage delays follow-ups but never loses a call.
