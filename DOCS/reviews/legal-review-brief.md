# Legal review brief: AI disclosure, calling number, and WhatsApp call-back consent

**For:** counsel reviewing ReachLoop before its first real calls (Gate 2).
**Status:** open. Nothing has been sent to a real enquirer yet.
**Prepared:** 16 December 2026, from the code as it stands on the `dev` branch.

## What ReachLoop does

ReachLoop calls people who enquired about admission at a school or college, on the institution's behalf. A voice assistant speaks with them in English, Hindi or Malayalam. It answers questions from facts the institution has approved, books campus visits and asks if it may follow up on WhatsApp. Follow-ups go out from a WhatsApp Business number. People can also reply on WhatsApp, where an assistant answers and can arrange a call.

The institution uploads its list of enquiries. Each row is kept as a consent record with its source and proof: the enquiry date, plus a WhatsApp opt-in where the list has one.

We ask for your view on three questions. For each, this brief sets out what the product does today, the exact wording it uses, the question, and what we would change for each answer.

---

## 1. The AI disclosure wording

### What happens today

- **Every outgoing call opens with a fixed line, spoken word for word.** The model never writes it. It says who is calling and why, that the speaker is an AI assistant, and that the call is recorded. The institution cannot remove it: a campaign cannot be published without this line in every language it calls in.
- **Every incoming call** to the institution's line opens the same way.
- **If the person asks whether they are speaking to a person,** the assistant must say plainly that it is an AI. It must never claim or suggest it is a person, or invent a personal life. Automated tests fail any reply that claims to be human.
- **The assistant has a human first name,** "Asha" by default. The institution can change it.
- **On WhatsApp,** the assistant says it is a virtual assistant only if asked. Messages carry no standing notice that replies are automated.

### The exact wording (English)

Outgoing call, when the list gives the parent's name:

> Hi, is this {contact_name}? This is {persona_name} from {institution_name}, about {subject_name}'s admission enquiry. I'm an AI assistant, and this call is recorded. Is now a good time to talk?

Outgoing call, when the list gives no parent's name:

> Hi, this is {persona_name} from {institution_name}, about {subject_name}'s admission enquiry. I'm an AI assistant, and this call is recorded. Am I speaking with {subject_name}'s parent?

Incoming call:

> Thanks for calling {institution_name}, this is {persona_name}. I'm an AI assistant, and this call is recorded. How can I help?

When asked "Are you a real person?", the assistant is told to answer, for example:

> I'm an AI assistant, actually. I can help with most things, or have a counsellor call you.

The Hindi and Malayalam versions are being checked by native speakers in a separate review. They are meant to say exactly what the English says.

Sources: `backend/src/reachloop/templates/admissions/v1.6.0.yaml` (`disclosure`), `backend/src/reachloop/agent/behaviour.py` (`INBOUND_OPENING`), `backend/src/reachloop/prompts/voice_agent/1.3.0.yaml`, `backend/src/reachloop/prompts/whatsapp_assistant/1.2.0.yaml`.

### Questions

1. Is this wording enough to tell the person they are speaking with an AI? Does it need to come first in the call, before the institution's name?
2. Is "this call is recorded" an adequate notice? Or must we ask for consent to record, and stop recording if the person declines?
3. Can an AI assistant use a human first name such as "Asha", given that it says it is an AI in the same breath?
4. On WhatsApp, is "says so if asked" enough? Or does each conversation need an up-front notice that replies are automated?
5. Must the Hindi and Malayalam versions be approved separately, or is the English meaning enough?

### What changes with your answer

| If you advise | We change |
| --- | --- |
| A stronger or earlier disclosure | The opening line in each language; it is one text per language and needs no code change |
| Consent to record | A yes/no question after the opening; on "no", the call goes on unrecorded or ends, as you advise |
| No human name | The default persona name, and a rule that stops institutions setting one |
| An up-front notice on WhatsApp | A fixed first line in the assistant's first reply of each conversation |

---

## 2. The calling number and the series waiver

### What happens today

- Our understanding, which we ask you to confirm: TRAI's 140/1600 rules put promotional calls on registered 140-series numbers. The 1600 series is for service calls by regulated entities and government.
- By default the product enforces this. It will not dial a promotional campaign from anything but a declared 140-series number, or a service campaign from anything but a declared 1600-series number.
- **The platform's number is an ordinary 080 Bengaluru landline, +91 80642 71393.** It was bought through our voice provider, Sarvam. At the operator's request, a setting (`REACHLOOP_PLATFORM_CALLER_ANY_SERIES=true`) lifts the series check **for this platform number only**. An institution's own caller IDs still must be 140 or 1600 series.
- The **declaration** check is still on: no call is placed from a number without a declaration reference. The reference on file is a placeholder ("for testing") and must be replaced with the real DLT reference before any real call.
- Calls to enquirers are classed as **promotional** by default. A promotional campaign is also checked against DND and the sector preference registry, with results no older than 24 hours.
- All calls run 09:00–21:00 IST, and each call must be able to finish inside that window.

Sources: `backend/src/reachloop/domain/compliance/rules.py`, `backend/src/reachloop/domain/compliance/eligibility.py`, `DOCS/reference/rule-enforcement.md`.

### Questions

1. May admission follow-up calls to people who enquired be placed from an ordinary 080 landline? Or must they come from a 140-series number?
2. Are these calls promotional, or can any of them be service or transactional? For example, a call confirming a visit the person booked.
3. What declaration or registration (DLT or otherwise) does the 080 number need before it carries these calls? Who must hold it: the platform, Sarvam as the provider, or each institution?
4. When many institutions call from the platform's one number, is the platform the sender, or each institution? What must the call or the registration say to make that clear?

### What changes with your answer

| If you advise | We change |
| --- | --- |
| The landline may not be used | Turn the waiver off (one setting) and buy a 140-series number; no code change |
| The landline may be used with a declaration | Record the real DLT reference in `REACHLOOP_PLATFORM_CALLER_DECLARATION_REF` |
| Some calls are service calls | Mark those campaigns "service"; they then need a 1600-series number unless waived |
| Each institution must be the sender | Platform calling is switched off; each institution registers its own caller ID |

---

## 3. A WhatsApp "call me back" as consent to a call after the 7-day enquiry window

### What happens today

- Our understanding of the rule: commercial calls are allowed for **7 days** after a written or digital enquiry held in verifiable form. After that, a call needs explicit consent. The code cites the TCCCPR Third Amendment for this.
- Each uploaded enquiry is stored as consent of type "enquiry", expiring 7 days after the enquiry date. No call is placed if it could run past that expiry.
- After the window, a call is placed **only** if there is an "explicit consent" record. The product creates one, of 7 days, in two cases:
  1. The person **taps a "call me back" button** in a WhatsApp message. The buttons read "Call me back", "Talk to a counsellor" or "Yes, call me". The main template that carries one is below.
  2. The person **writes asking to be called**, in any words, for example "call me after 6". The WhatsApp assistant books the call.
- An upload never records consent to be called. It records only the enquiry and, where the list says so, consent to WhatsApp messages.
- Each record keeps its proof: the WhatsApp message id and the time it was received. The call goes out at the next calling time, or at the time the person named, inside 09:00–21:00 IST.
- Consent does **not** override an opt-out or DND. A "STOP" on any channel blocks every channel for good, and promotional calls are still checked against DND.
- The 7-day consent window is the product's own choice, made to match the enquiry window. It is not taken from a rule.

The WhatsApp template that carries the button is sent after the last unanswered call:

> **Sorry we missed you**
> Hi {contact_name}, we tried to call you from {institution_name} about admissions.
>
> When suits you? Tap a button and we will take it from there.
>
> *Reply STOP to stop messages*
>
> [Call me back] [Book a campus visit] [Not interested]

A second template, sent to enquiries that have gone quiet, offers [Talk to a counsellor] with the same effect. It goes only to people who agreed to WhatsApp messages, and often after the enquiry window has closed.

Sources: `backend/src/reachloop/services/inbound.py` (`_call_me_back`), `backend/src/reachloop/services/assistant.py` (`CALLBACK_CONSENT_DAYS`), `backend/src/reachloop/channels/library/templates.yaml`.

### Questions

1. Is tapping "Call me back" or "Talk to a counsellor" explicit consent to a call after the 7-day window?
2. Is a typed message such as "call me after 6" the same, even though our assistant (a model) reads it? A person does not read it first.
3. How long should such consent last? One call only, until the person is reached, or a period such as 7 days?
4. What proof must we keep, and for how long? Is the message id with its time enough, or do we need the full message text?
5. May we send the "admissions open" message, with its [Talk to a counsellor] button, after the enquiry window at all? It goes only to people who opted in to WhatsApp.

### What changes with your answer

| If you advise | We change |
| --- | --- |
| A tap is consent; a typed message is not | Typed requests become a counsellor task, not a booked call |
| Consent is for one call only | The consent record ends once a call connects |
| A different period | `CALLBACK_CONSENT_DAYS` in two places |
| The button must name the consent | Button and body text, then resubmit the templates to Meta |
| More proof is needed | Keep the encrypted message text with the consent record |

---

## Sign-off

Please mark each point, with any conditions, and return this page.

| Point | Approved as is | Approved with changes | Not approved | Conditions or notes |
| --- | --- | --- | --- | --- |
| 1. AI disclosure wording (calls) | | | | |
| 1. Recording notice | | | | |
| 1. Persona with a human first name | | | | |
| 1. AI disclosure on WhatsApp | | | | |
| 2. 080 landline for admission calls | | | | |
| 2. Declaration needed for the landline | | | | |
| 3. Button tap as consent after 7 days | | | | |
| 3. Typed request as consent after 7 days | | | | |
| 3. Consent period and proof | | | | |

Reviewed by: ______________________  Date: ____________
