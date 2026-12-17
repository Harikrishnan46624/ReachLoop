# Decisions and known gaps

This page lists the design decisions to revisit and the gaps that must close before ReachLoop takes real traffic. For the full reasoning behind each decision, see [01 System architecture](../architecture/01-system-architecture.md).

## Decisions to review

| Decision | Why, and the trade-off |
| --- | --- |
| Calls run on Sarvam Voice Agents (since 9 December 2026, replacing LiveKit) | Sarvam hosts the agent and the telephony, so there is no agent worker or SIP trunk to run. The cost is control: the model's replies are no longer checked sentence by sentence before they are spoken, and the transcript is Sarvam's |
| Python and FastAPI for the control plane | Typed Pydantic schemas double as request validation and the OpenAPI docs |
| The agent calls the control plane over HTTP with a per-call token | The agent never reaches the database, so a compromised agent can see one call at most |
| Embeddings are 1024 dimensions wide | This fits multilingual models such as BGE-M3. An embedding model of another width needs a migration. The hashing embedder is a development stand-in and is refused in production |
| Hybrid retrieval | Vector and full-text search are merged by reciprocal rank fusion, with an optional reranker. If embedding the question takes longer than its budget during a call, the search falls back to full text |
| Voices are logical names (`asha_en`) | They are mapped to Sarvam speakers in `agent/voices.yaml`, so a vendor change leaves campaign data alone |
| Models: `sarvam-105b-conversations` in calls; `sarvam-105b` for the analyser and fact sheets | Set in `llm/models.yaml` with their prices, which are introductory until 31 December 2026. Changing a model or a prompt means a new entry or version and a passing evaluation |
| A jobs table instead of Temporal, for now | `journey_jobs` holds every analysis and playbook step with an idempotency key. Workers lease due jobs with `FOR UPDATE SKIP LOCKED` and retry with backoff, and a job that fails 8 times is dead-lettered and audited. The dialler is a polling loop for the same reason. Both map onto Temporal when the volume calls for it |
| WhatsApp sends are at most once | A message row is written before the provider is called. If the worker dies mid-send, the message is marked `delivery_unknown` rather than sent twice |
| Failed calls are retried after 2 minutes | Unanswered calls wait for the next time band |
| Reviewers are held to the outcome schema, not the evidence rules | A person may know something the transcript does not show |
| An analysis that fails after 5 attempts is stored as `unanalysed` and sent to review | A model outage delays follow-ups but never loses a call |
| Service campaigns keep to 09:00–21:00 too | A conservative default |
| Students count as minors in the Admissions template | Unless a date of birth shows they are 18 or older |
| The data API is read-only, for each workspace's own systems; partner apps are not supported | Scoped data keys made by owners and admins cover a college's CRM, ERP or warehouse. Third-party apps that ask a workspace for access (an OAuth-style consent flow) would be a second phase |
| Data events are written by database triggers, and webhooks carry ids only | A trigger cannot be forgotten by a new code path, and an id-only webhook cannot leak personal data: receivers fetch details with a key whose scopes apply |
| The platform's 080 landline may call for every campaign type (`REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true`) | The operator decided this on 12 December 2026. Confirm it with legal advice before calling real enquiries |
| Admission stages are credited by rule v1: the latest live visit booking's campaign, else the latest answered call or WhatsApp reply in 90 days | Simple and explainable; it ignores earlier touches. Each record stores its rule version, so a later rule can be told apart |
| Lead scores are hand-set rules, not a model | A counsellor can read why a family is hot. The weights are guesses until there are enough recorded admissions to fit them |
| An A/B test names a winner only with 30 reached contacts per arm and p < 0.05 (two-proportion z-test) | Avoids calling a winner on noise; small campaigns will rarely reach it |
| Voicemail is detected from Sarvam's English transcript, and such calls are not charged | Sarvam gives no answering-machine result. A missed voicemail is charged as before; a person mistaken for a machine is retried, not lost |
| The value report's counsellor minutes and hourly cost are the workspace's own assumptions | Defaults are guesses; Settings → Counsellors and value lets each college set its own |

## Known gaps before any real call

| Gap | What closes it |
| --- | --- |
| The Sarvam calling path (placing calls, the result webhook, the agent's tools) and the WhatsApp Cloud API adapter have never run live | The Gate 1 test calls and a real WhatsApp number. Expect fixes |
| No figure check while speaking: a figure the model states is not replaced before it is spoken | The prompt's rules guard the call. At hang-up, every spoken figure is checked against its sources and a counsellor gets a task for any without one. The check reads Sarvam's English transcript, so its false-alarm rate is unknown until the first live calls |
| No answering-machine result for Instant Outbound calls | Keep the app's voicemail setting off. A call that a machine answered is recorded as connected and goes to the analyser |
| The transcript is Sarvam's English rendering, and turn latency is not measured by ReachLoop | Accepted with the move to Sarvam |
| The calling number's series rule is waived, and its declaration reference is a placeholder | Legal advice, then set the real `REACHLOOP_PLATFORM_CALLER_DECLARATION_REF` |
| DND scrub: `TableDndRegistry` reads a local table and treats an unknown number as not registered | Replace it with the operator scrub and a daily re-scrub job |
| Production adapters: the API, the worker and the dialler refuse `REACHLOOP_ENV=prod` | KMS key wrapping and Mumbai-region object storage |
| Embeddings server | An OpenAI-compatible server running BGE-M3, and a passing live retrieval gate |
| No evaluation baselines | The analyser sits at its 90% gate and has no baseline yet; see [Evaluations](../guides/evaluations.md). It needs a prompt that labels "unclear" calls reliably |
| The WhatsApp assistant's prompt 1.4.0 passes its live gate in two of three runs (16 December 2026), on 19 cases | More labelled cases, from real chats once a pilot starts, and a pass on most runs before a real number goes live. Its Hindi and Malayalam cases need native-speaker review |
| No generic `Idempotency-Key` header | Imports, opt-outs, bookings, charges and agent results are idempotent by design |
| Rate limits are counted per API process | Put the load balancer's or gateway's limit in front in production, and set `FORWARDED_ALLOW_IPS` to its address so clients are told apart |
| Cost lines are estimates | Check Sarvam's ₹3.50 a minute, its assumed one-minute billing pulse and the assumed ₹0.50 telephony rate against the first invoices, then correct `costs/rate_card.yaml` |
| The Hindi and Malayalam text throughout is a draft | Native-speaker review |
| The WhatsApp templates `visit_today`, `visit_missed`, `enquiry_thanks` (Admissions 1.7.0) and `admissions_open` (Reactivation 1.0.0) are not approved by Meta | Submit them; until then those playbook steps and WhatsApp-first sends fail their template check |
| The Reactivation template is English only | Add Hindi and Malayalam with native-speaker review |
| Website and Meta lead intake, the WhatsApp-first wait and voicemail detection have only run in tests | A live lead from a test form and a Meta test lead, and the first live calls |
| Attendance, admission and lead events are not in the data-sharing API's change feed yet | Add `visit.attended` and `admission.updated` events and an admissions resource to the data API |
| Reactivating old lists depends on a "call me" tap counting as consent after the 7-day enquiry period | Legal review (see the open legal question in [03 Implementation](../architecture/03-implementation-and-deployment.md)). Until it is confirmed, keep old lists on WhatsApp only |
| Webhooks have never been delivered to a real receiver, and the data API has had no outside integrator | A pilot workspace's CRM team builds against `DOCS/reference/data-api.openapi.json` and a test endpoint |
| WhatsApp message status changes are not events | `/v1/data/messages` lists current status; re-read a recent window to see delivery and read updates |
| A data key's IP allowlist sees the load balancer's address unless `FORWARDED_ALLOW_IPS` names it | Set it in production, as for rate limits |
