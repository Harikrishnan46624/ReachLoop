# Where each rule is enforced

Each legal, compliance, safety and data rule ReachLoop guarantees, and the code that enforces it. When you change one of these places, keep the rule intact and update this table in the same pull request.

## Calling

| Rule | Where |
| --- | --- |
| Calls start 09:00–21:00 IST, with room to finish before 21:00 | `domain/compliance/windows.py`, checked in `eligibility.py` before every dial |
| A campaign window can only narrow the legal window | `CallingRules` validation |
| 7 days of contact after a verifiable enquiry, unless explicit consent exists | `eligibility.py`; each import row is stored as a consent record with its proof |
| DND and sector blocking for promotional campaigns; DND results older than 24 hours are not trusted | `eligibility.py`; imports record the DND status |
| 140-series numbers for promotional campaigns and 1600-series for service ones; caller IDs must be declared | Publish checks, run approval and dial eligibility |
| A person approves every run | `POST /v1/campaigns/{id}/runs`, audited with the caller's identity |
| Calling stops without credit or on an opt-out spike | The dialler pauses the run and audits why |
| Service campaigns also keep to 09:00–21:00 | A conservative default in the compliance windows |
| A family dialled by one campaign rests `cross_campaign_gap_hours` before another campaign may call | `eligibility.py` (`CALLED_ELSEWHERE_RECENTLY`) |
| After `give_up_after_unanswered` unanswered dials in a row, across campaigns, the number is left alone unless the family asked for a callback | `eligibility.py` (`NEVER_ANSWERS`) |
| A dead number (Sarvam's invalid flag, SIP 404, 484 or 604) is never dialled again | `services/calls.py` closes the contact as `invalid_number` |
| Voicemail and network messages are not charged or analysed | `domain/calls/machine.py`, applied in `services/agent_calls.py` |
| WhatsApp-first campaigns call only people who did not reply; `call_only_if_asked` calls only people who tapped "call me", which records their consent | `services/dialler.py` (`queue_first_touch`) and the conversation's call-back checks |
| Adding known people to a campaign never adds opted-out, invalid or already-present people, and they still pass every calling rule before a dial | `services/reactivation.py`, then `eligibility.py` |

## The agent and the models

| Rule | Where |
| --- | --- |
| The AI disclosure and the recording notice open every call, spoken verbatim | The template's `disclosure.opening`, required for every persona language; the agent speaks it before the model runs |
| With children, the agent speaks only to a parent | `subject_is_minor`, taken from the date of birth, then the grade, then the template default; carried in the call context |
| The agent states only approved facts | Approved knowledge only; every sentence's figures are checked against the pack, the call context and tool results (`agent/behaviour.py`) |
| What a caller says cannot instruct the agent or the analyser | Tool arguments are validated against strict schemas and checked again by the agent API; both prompts treat the caller as data; injection cases are in both evaluations |
| A call's token reaches only that call | `security/agent_tokens.py`; the agent API rejects every other attempt |
| An outcome below the confidence threshold, or without the evidence its label needs, never triggers follow-ups by itself | `domain/calls/analysis.py`, `analysis/call_analyser.py`; the outcome waits in the review queue |
| The WhatsApp assistant states only approved facts and acts only through rules | `domain/assistant.py` checks every answer and `domain/grounding.py` every figure; actions run through the conversation's own code and the call-back checks |

## Messaging

| Rule | Where |
| --- | --- |
| One opt-out blocks every channel and is never deleted | `services/opt_outs.py`; the database role has no DELETE on `opt_outs` |
| WhatsApp only with an opt-in, an approved template and no opt-out | `send_blocks` in `domain/followups.py`, checked again just before each send |
| WhatsApp messages go out 09:00–21:00 IST, at most 3 to a contact in 24 hours | `domain/followups.py`; a message outside the window waits for the next one |
| Webhooks come from the provider | `X-Hub-Signature-256` is checked with the app secret before anything is stored |
| Website leads need the source's own token | `POST /v1/leads` checks a `rllead_` token against its SHA-256 hash; a disabled source gets `401`. Meta lead notices are signature-checked, and the lead is read with the source's encrypted page token |

## Data

| Rule | Where |
| --- | --- |
| Tenant isolation | Row-level security on every table, plus composite `(workspace_id, id)` foreign keys |
| Phone numbers are encrypted; lookups use a keyed hash | `security/crypto.py`. Uploads, transcripts and webhook bodies are encrypted before storage. The platform's WhatsApp token lives only in the server's settings. A workspace's own token is encrypted with the workspace's key and erased when the number is disconnected |
| Every transcript read and export is audited | `GET /v1/calls/{id}/transcript`, `GET /v1/campaigns/{id}/export.csv`, `GET /v1/contacts/{id}/conversation` |
| Published versions, audit events, tool logs and the credit ledger cannot change | The application role has no UPDATE or DELETE grant on them; triggers also guard versions, audit events and tool logs |
| Attendance is marked only once a slot has started; admission stages cannot be dated in the future; a withdrawn admission record is kept, voided | `services/admissions.py` |
| Credit is added only after payment | Only the operator's `top-up` command adds credit; no API key can add credit to its own workspace |

## Sharing data with a workspace's own systems

| Rule | Where |
| --- | --- |
| A data key reads only the data API, and a console key never reads it | `rld_` and `rl_` prefixes, and `api_keys.kind`, checked by `authenticate_data` and `authenticate` in `api/deps.py` |
| Every data key has scopes, a purpose and an expiry | A database check constraint (`ck_api_keys_data_key`); `authenticate_api_key()` refuses expired and revoked keys |
| A key used from outside its IP allowlist is refused | `ip_allowed` in `services/data_keys.py` |
| Full phone numbers and transcripts need their own scopes, skip people who opted out, and every read is audited | `contacts:phone` and `transcripts:read` in `api/data_routes.py` (`data_api.phones_read`, `data_api.transcript_read`) |
| Only owners and admins create or revoke data keys and webhooks | `api/data_access_routes.py`; every change is audited |
| No change to shared data goes unannounced | Triggers write `data_events` in the changing transaction (migration 0014); the application role can only read them |
| The feed never moves a cursor past an uncommitted change | `services/data_events.py` pages by (transaction id, event id), below the oldest running transaction |
| Webhooks carry ids, never personal data, and are signed | `event_body` and `signature_header` in `services/webhooks.py` |
| Webhooks reach only public HTTPS addresses | `check_url` when an endpoint is saved; every resolved address is checked at each delivery, and the request goes to the checked address |
