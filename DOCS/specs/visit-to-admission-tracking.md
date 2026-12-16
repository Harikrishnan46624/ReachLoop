# Spec: visit-to-admission tracking

**Status:** Built 16 December 2026 on branch `feature/growth-savings` (rule v1 attribution, attendance, admission stages, the sheet import, funnel and costs). The data-API events and resource wait for the data-sharing API to merge. See [Growth and savings](../guides/growth-and-savings.md).
**Area:** Visits, People, Campaign results, Data API
**Depends on:** The data-sharing API (migration 0014, not yet committed)

## Summary

ReachLoop records a family's progress until a campus visit is booked, and stops there. This spec adds the steps that follow: whether the family came to the visit, applied, paid the fee and enrolled. With those steps recorded, a college can see what an admission cost through ReachLoop. That figure is the strongest case for renewing and for spending more.

## Problem

A college spends prepaid credit on calls and WhatsApp messages and can see what it spent and how many visits were booked ([`analytics.campaign_funnel`](../../backend/src/reachloop/services/analytics.py)). It cannot see what it gained. A booked visit is not an admission: some families do not come, and some who come do not apply. Today:

- A visit booking is either `booked` or `cancelled` ([`VisitBooking`](../../backend/src/reachloop/db/models.py)). Nothing records whether the family came.
- When a family taps "I'll be there" on the reminder, they get a reply, but nothing is stored ([`conversations._ask`](../../backend/src/reachloop/services/conversations.py), `CONFIRM_VISIT`).
- After-visit feedback taps create counsellor tasks, but the rating itself is not stored.
- Nothing records an application, fee payment or enrolment. That data sits in the college's own ERP or spreadsheets.
- The funnel's last cost figure is `spend_inr.per_visit_booked`.

Without this, a college's head of admissions cannot answer the question that decides whether they renew: *how many students did this bring us, and at what cost compared with what we spend now?* Nor can ReachLoop ever offer pricing based on results.

## Goals

1. **The college can see its cost per enrolment.** Every campaign's results show spend per booked visit, per attended visit, per application and per enrolment, and say how complete the data behind each figure is.
2. **Recording attendance is quick enough that staff actually do it.** Marking a day's visits takes under a minute for 30 bookings.
3. **Admission data gets in however the college keeps it**: marked in the console, uploaded as a spreadsheet from the ERP, or (P1) pushed by the ERP through the API.
4. **Every stage is a recorded, attributable fact**, with who recorded it, when, how and for which campaign. Reports, webhooks and any future pricing can then rely on it.
5. **No new privacy exposure.** Admission data follows the same workspace isolation, erasure and data-key scopes as contacts.

## Non-goals

| Not in this version | Why |
| --- | --- |
| Pipeline stages each college configures for itself | A fixed set of stages covers Indian college admissions and keeps reports comparable. Revisit if pilots need more |
| No-show recovery playbooks (reschedule messages, call-backs) | That is the next spec. This one emits the `visit.no_show` event it will hook into |
| Lead scoring or predicting who will enrol | Needs months of outcome data that this spec starts collecting |
| Pricing by result (per visit or per admission) | Needs trusted outcome data first, and a commercial decision. See [Future considerations](#future-considerations-p2) |
| Fee amounts, payment references or reconciling payments | Financial detail ReachLoop does not need. Storing "fee paid" as a stage is enough |
| Two-way sync that writes back to the ERP | Colleges' ERPs vary too much. The webhooks and the read API from 0014 let an ERP pull the data |

## Concepts and naming

> **"Enrolment" already has a meaning in the data API.** `enrolment` there means a contact's membership of one campaign (`campaign_contacts`, the `enrolment.updated` event, `/v1/data/enrolments/{id}`). To avoid two meanings, this spec calls the new pipeline **admission**, and its last stage is **`joined`** (shown in the console as "Enrolled"). If the data API isn't public yet, renaming its `enrolment` to `campaign_membership` is the cleaner fix. See open question Q1.

**Visit attendance** belongs to a booking: `booked → attended | no_show`, or `cancelled`.

**Admission stage** belongs to the contact across the whole workspace, not to one campaign, because a family is admitted to the college, not to a campaign. The stages, in order:

| Stage | Console label | Meaning |
| --- | --- | --- |
| `applied` | Applied | Submitted an application form |
| `fee_paid` | Fee paid | Paid the admission or seat-confirmation fee |
| `joined` | Enrolled | Started the course |
| `lost` | Lost | Will not join. Needs a reason: `chose_other_institution`, `fees`, `distance`, `course_unavailable`, `not_eligible`, `no_response`, `other` |

A family can move straight to a later stage, for example when the ERP reports `fee_paid` with no `applied` first. A contact's stage is the latest stage recorded for it. `lost` can be reversed by recording any later stage. "Enquired" and "Visit booked" are not stored as stages: they come from the data that already exists.

**Attribution.** When an admission stage is recorded, the campaign that gets credit for it is stored with it:

1. The campaign of the contact's most recent visit booking (attended, or still booked) before the stage date; otherwise
2. The campaign of the contact's most recent connected call or WhatsApp conversation in the 90 days before the stage date; otherwise
3. No campaign. The stage counts in workspace totals as *not attributed* and never in a campaign's figures.

The rule is stored with each record as `attribution_rule = "v1"`, so a later change to the rule doesn't silently restate past reports.

## User stories

**Admissions office staff (counsellor, campaign manager)**

- As front-desk staff, I want to tick off today's visitors from one list, so that attendance is recorded while the visit is happening.
- As a counsellor, I want to mark everyone still unmarked from a past slot as no-show in one step, so that I don't have to click each one.
- As a counsellor, I want to set a family's admission stage on their journey page, with a reason if they're lost, so that their record stays accurate after a phone call.
- As a counsellor, I want to see bookings that are more than 24 hours past and still unmarked, so that nothing is forgotten.
- As a counsellor, I want to correct a mark I got wrong, and have the correction recorded, so that a mistake doesn't stay in the reports.

**Head of admissions (owner, admin)**

- As the head of admissions, I want to upload this week's application and fee list from our ERP, so that I don't have to enter families one by one.
- As the head of admissions, I want to see each campaign's funnel through to enrolment with the cost at every step, so that I can judge whether it was worth the money.
- As the head of admissions, I want to see how complete the attendance and admission data is, so that I know when a cost per enrolment can be trusted.
- As the head of admissions, I want to see why families were lost, so that I can act on fees, transport or courses.

**College IT (data key holder), P1**

- As the college's IT team, I want our ERP to push application, fee and enrolment changes to ReachLoop, so that nobody has to upload files.
- As the college's IT team, I want a webhook when a family attends or misses a visit, so that our CRM stays current.

**Edge cases the stories must handle**

- An uploaded row whose phone number matches no contact is reported back, never turned into a new contact.
- A number shared by a parent and student, or two siblings, matches one contact. The import report says when a row was matched by phone alone.
- A booking for 3 visitors where 2 came is still `attended`. The actual count is P1.
- A booking marked `no_show` after the family arrived late can be changed to `attended`. Both marks are kept.
- A contact that was erased cannot be marked, and their admission records are removed along with them.

## Requirements

### Must have (P0)

#### R1. Visit attendance

- `visit_bookings.status` also accepts `attended` and `no_show`. Add `attended_marked_at`, `attended_marked_by` and `attended_marked_via` (`console`, `import`, `api`).
- A booking can be marked only once its slot has started. `cancelled` bookings cannot be marked.
- The new statuses keep the slot's place taken: attendance does not change `visit_slots.booked`.
- Every change of mark writes an audit event that keeps the previous value.

Acceptance:
- [ ] Given a booking whose slot started in the past, when a counsellor marks it attended, then its status is `attended`, the marker is recorded and a `visit.attended` event is written.
- [ ] Given a booking whose slot has not started, marking it is refused with `visit_not_started`.
- [ ] Given a cancelled booking, marking it is refused with `visit_cancelled`.
- [ ] Changing `no_show` to `attended` is allowed and writes an audit event holding both values.
- [ ] Workspace isolation: a mark sent with another workspace's booking id returns 404.

#### R2. Attendance in the console (Visits page)

- Each past or current slot lists its bookings with **Came** and **Didn't come** buttons. One action marks all of a slot's unmarked bookings as didn't come, and asks for confirmation first.
- An **Unmarked** filter lists bookings whose slot ended more than 24 hours ago and that have no mark. The page header shows how many there are.
- Roles: owner, admin, campaign_manager and counsellor can mark. Reviewer and viewer can only see.

Acceptance:
- [ ] Marking 30 bookings in one slot takes no more than 31 clicks: one per booking, or one bulk action and its confirmation.
- [ ] Unmarked bookings are never marked no-show automatically.
- [ ] The page meets the console's accessibility bar: buttons usable by keyboard, and status shown in text as well as colour.

#### R3. Admission stages

- New append-only table `admission_records`: `id`, `workspace_id`, `contact_id`, `stage`, `lost_reason`, `occurred_on` (a date, because ERPs record dates rather than times), `source` (`console`, `import`, `api`), `recorded_by`, `external_ref` (application number, optional), `attributed_campaign_id`, `attribution_rule`, `created_at`. Row-level security is forced, as on the other tenant tables.
- `contacts` gains `admission_stage` and `admission_stage_on`, kept equal to the latest record by `occurred_on` and then `created_at`. They are cached copies; the records are the source of truth.
- Recording the same `(contact, stage, occurred_on)` again is a no-op, so imports can be re-run safely.
- A `lost` record needs `lost_reason`.
- Erasing a contact deletes its admission records.

Acceptance:
- [ ] Recording `fee_paid` on a contact with no earlier stage succeeds, and `contacts.admission_stage` becomes `fee_paid`.
- [ ] Recording `applied` dated *before* an existing `fee_paid` adds the record but leaves the current stage at `fee_paid`.
- [ ] Uploading the same file twice adds no new records the second time.
- [ ] `lost` without a reason is refused with `lost_reason_required`.
- [ ] Attribution follows the three-step rule above. Tests cover each step and the no-campaign case.

#### R4. Admission stage in the console (People and journey)

- The journey page shows the current stage as a chip and has a **Set stage** control, with a reason picker when the stage is `lost`.
- The journey timeline shows visit marks and admission records with who recorded them.
- The People list can filter by admission stage.

#### R5. Admissions upload

- A new upload on the People page takes CSV or Excel with the columns `phone` (required), `stage` (required), `date` (required), `application_no` and `lost_reason`. Accepted stage spellings include `Applied`, `Fee Paid`, `Enrolled` and `Joined`. A template file can be downloaded.
- Rows are matched to contacts by the normalised phone hash, the same way contact imports match. Unmatched rows are listed in the result and not stored.
- The result shows: matched, recorded, already recorded, unmatched and invalid, with the reason for each failed row. It can be downloaded.
- The phone column is handled like contact imports: normalised, hashed for matching, and never written to logs.
- Allowed for owner, admin and campaign_manager.

Acceptance:
- [ ] A 5,000-row file is processed within the request limits used for contact imports.
- [ ] Spreadsheet formula injection in any text cell is neutralised in the downloadable result, as the CSV export already does.

#### R6. Funnel and cost per stage

`campaign_funnel` gains these stages: contacts → reached → visit booked → **attended → applied → fee paid → enrolled**, each counted as distinct contacts, plus `lost` broken down by reason. `spend_inr` gains `per_visit_attended`, `per_application`, `per_fee_paid` and `per_enrolment`.

Each stage after "visit booked" carries a **completeness** figure, so that incomplete data doesn't produce a flattering cost:

- Attendance completeness: marked bookings ÷ bookings whose slot ended more than 24 hours ago.
- Admission completeness: the share of attended contacts with any admission record or a `lost` record.

When completeness is below 70%, the console shows the cost per stage greyed out with "Based on X% of visits marked".

Acceptance:
- [ ] With no admission data, the funnel looks exactly as it does today, and the new stages show "Not recorded yet" instead of zero.
- [ ] Costs per stage are null, not infinite or zero, when a stage count is 0.
- [ ] Stage counts only include records attributed to the campaign.

#### R7. Export, events and data API

- The campaign CSV export gains `visit_status`, `admission_stage` and `admission_stage_on`.
- New data events: `visit.attended`, `visit.no_show` and `admission.updated` (object type `admission`). Their triggers are written like the 0014 triggers, carrying the object's id and no personal data.
- The data API reads `/v1/data/admissions/{id}` and lists them by contact under the `contacts:read` scope. `VisitData.status` documents the two new values.

### Nice to have (P1)

| # | Requirement | Note |
| --- | --- | --- |
| P1.1 | **ERP push:** a new `admissions:write` scope for data keys and `POST /v1/data/admissions`, taking batches of up to 500 rows matched by phone, with the same rules and result report as R5 | Data keys are read-only today, so this is their first write scope. It needs its own review |
| P1.2 | **Baseline comparison:** the workspace enters what an admission costs it today (counsellor time and ads) and sees "₹X per enrolment with ReachLoop vs ₹Y before" | The figure the college's finance team will ask for |
| P1.3 | **Store reminder confirmations:** a `visit_confirm` tap sets `confirmed_at` on the booking | Separates confirmed visits from unconfirmed ones on the check-in list, and gives the no-show recovery spec its signal |
| P1.4 | **Store feedback ratings:** `feedback_great`, `feedback_okay` and `feedback_poor` are saved on the booking | Today these only create tasks |
| P1.5 | A daily counsellor task listing unmarked visits older than 24 hours | Keeps completeness up without anyone having to check |
| P1.6 | Actual visitor count when marking attended | Useful for planning campus capacity |
| P1.7 | A workspace overview card with enrolments, cost per enrolment and lost reasons across all campaigns | |

### Future considerations (P2)

Design for these now, but don't build them:

- **Pricing by result.** If ReachLoop ever bills per attended visit or per enrolment, the college reports the data that sets the price, so it has a reason to under-report. Keep every mark append-only, keep who made it and how, and keep the completeness figures, so that any later pricing can rely on audited data and minimum-completeness terms. Don't add anything that lets a mark be deleted silently.
- **No-show recovery and lead scoring** will read `visit.no_show`, `confirmed_at` and admission records. Keep them queryable by contact and by date.
- **Stages a college defines for itself.** Store `stage` as text checked against a list, not as a Postgres enum, so that adding stages is a migration of the list rather than of the type.

## Data and privacy

- An admission stage is personal data about the student, who is often a minor (the Admissions template treats students as minors unless a date of birth shows otherwise). It gets the same workspace isolation, erasure and data-key scopes as contacts, and its own entry in [Rule enforcement](../reference/rule-enforcement.md).
- ReachLoop stores no fee amounts or payment references (see non-goals).
- Uploaded files are processed and then discarded. Only the matched records are kept.
- Whether the outreach consent ReachLoop records also covers receiving admission data from the college's ERP is open question Q3.

## Success metrics

There is no live traffic yet (Gates 1 and 2 are open), so these targets are hypotheses to check with the first pilot workspaces. Measure them from the database 30 and 90 days after a pilot's first run.

| Kind | Metric | Target | Stretch |
| --- | --- | --- | --- |
| Leading | Attendance completeness (R6) across pilot workspaces | ≥ 80% within 48 hours of the slot | ≥ 95% |
| Leading | Pilot workspaces that record at least one admission stage within 30 days of their first visit | ≥ 2 of 3 | 3 of 3 |
| Leading | Median time to mark a slot of 30 bookings | < 1 minute | < 30 seconds |
| Lagging | Pilot workspaces whose results show a cost per enrolment backed by ≥ 70% admission completeness | ≥ 1 by the end of the pilot | All |
| Lagging | Renewal or credit top-up by pilot workspaces that reached the figure above, compared with those that didn't | Higher | — |

## Open questions

| # | Question | For | Blocks |
| --- | --- | --- | --- |
| Q1 | Should we rename the data API's `enrolment` (campaign membership) before 0014 is released, so that "enrolment" can mean admission? This is the cheapest time to do it, because 0014 is uncommitted | Engineering + product | Naming in R3 and R7 |
| Q2 | Does a fixed list of stages (`applied`, `fee_paid`, `joined`, `lost`) match how AMC and the other pilots record admissions? Do any of them have an entrance test or merit-list step? | Pilot colleges | R3 |
| Q3 | Does the consent we record for outreach also cover receiving and storing admission status from the college's ERP, especially for minors under the DPDP Act? | Legal | R5, P1.1 |
| Q4 | Is a 90-day window for attribution step 2 right for an admission cycle, and should the console show admissions that weren't attributed so that the head of admissions trusts the figures? | Product + pilot colleges | R3, R6 |
| Q5 | When matching by phone, how should we handle ERPs that hold the student's number when we called the parent's? Should rows also be able to match on `external_ref`, or on an extra phone column? | Engineering + pilot colleges | Non-blocking: R5 reports these rows as unmatched |
| Q6 | Should visits for one-day events such as open days be marked per family or per visitor? | Design | Non-blocking (P1.6) |

## Delivery and phasing

The work can ship before the first live calls and be tested with the existing fakes. It should be in place before the first pilot's admission cycle, so that the pilot's first report includes a cost per enrolment.

| Phase | Scope | Notes |
| --- | --- | --- |
| A | R1 to R7 | One migration (0015) on top of 0014. It adds the visit statuses, the `admission_records` table, the contact stage columns and the event triggers. Settle Q1 first, because it decides the names |
| B | P1.1 to P1.7 | P1.1 needs a security review of the first write scope on data keys |
| C | No-show recovery spec | Builds on `visit.no_show` and `confirmed_at` |

**Engineering notes**

- `analytics.campaign_funnel` already counts from the operational tables at request time. The new stages add three more grouped counts and stay inside the request budget at Phase 2 volumes. If they don't, use a nightly rollup.
- Matching in the admissions upload should reuse the normalisation and phone hashing in `domain/phone.py` and `services/contact_imports.py`, not a copy of them.
- The update to `contacts.admission_stage` and the insert into `admission_records` happen in one transaction, so the trigger writes one `admission.updated` event per change.
- Update [Rule enforcement](../reference/rule-enforcement.md), the [Campaigns guide](../guides/campaigns.md) (funnel), the architecture data model and the console README in the same pull request as the code.
