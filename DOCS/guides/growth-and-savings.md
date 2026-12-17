# Growth and savings

These features help a college fill more seats from the enquiries it already pays for, and spend less on each one. They cover the steps after a booked visit, faster first contact, cheaper reach, and reports that show what ReachLoop returned for its cost.

| Feature | In the console | API |
| --- | --- | --- |
| [Visit attendance](#visit-attendance) | Visits | `PATCH /v1/visit-bookings/{id}`, `POST /v1/visit-slots/{id}/attendance`, `GET /v1/visit-bookings-unmarked` |
| [Admission stages and cost per admission](#admission-stages) | People → a family; Insights → Admissions sheet; campaign Results | `GET`/`POST /v1/contacts/{id}/admissions`, `POST /v1/admission-records/{id}/void`, `POST /v1/admission-imports` |
| [Lead scores](#lead-scores) | People (Lead filter and badge), a family's journey | `GET /v1/contacts?lead_tier=` |
| [Counsellors and ownership](#counsellors) | Settings → Counsellors and value; Tasks → Whose tasks | `/v1/counsellors`, `PUT /v1/contacts/{id}/counsellor`, `GET /v1/tasks?assigned=mine` |
| [Lead sources](#lead-sources) | Settings → Lead sources | `/v1/lead-sources`, `POST /v1/leads`, `/v1/webhooks/meta-leads` |
| [WhatsApp first](#whatsapp-first) | Campaign Setup → WhatsApp first and A/B test | `first_touch` in the campaign |
| [A/B tests](#ab-tests) | Campaign Setup; campaign Results | `experiment` in the campaign |
| [Calls that cost nothing](#calls-that-cost-nothing) | campaign Results → Savings | — |
| [Fewer calls to the same family](#fewer-calls-to-the-same-family) | Campaign Setup → Calling rules | `calling.cross_campaign_gap_hours`, `calling.give_up_after_unanswered` |
| [Best time to call](#best-time-to-call) | Insights → Best times to call | `GET /v1/insights/call-times` |
| [Reactivating known people](#reactivating-known-people) | A campaign's Contacts tab → Add people | `POST /v1/campaigns/{id}/people?dry_run=` |
| [Insights](#insights) | Insights | `GET /v1/insights/value`, `/reasons`, `/call-times`, `/counsellors` |

The design for visit-to-admission tracking is in [the spec](../specs/visit-to-admission-tracking.md).

## Visit attendance

A booked visit can be marked **Came** or **No-show** once its slot has started; marking it earlier returns `409`. The front desk (any role that works tasks) can mark one family, or every booking in a slot at once ("All came"). A visit left unmarked 24 hours after its slot ended is listed under **Not marked yet**, and the Visits page shows how many there are.

- **No-show:** the playbook's `visit_no_show` rule runs. In Admissions 1.7.0 that sends `visit_missed`, offering a new time, an hour after the mark, and calls again the next day unless the family has replied or rebooked.
- **Came:** any no-show steps still waiting are skipped. Changing a mark back from no-show to came also skips them.
- The mark records who made it, when, how many people came, and any feedback.

## Admission stages

A counsellor records **Applied**, **Fee paid**, **Joined** or **Lost** (with a reason) on a family's journey, or uploads the college's admissions sheet under Insights. The sheet needs phone, stage and date columns, and may give a reference and a lost reason. A row that matches no known phone number is reported, not created. Recording the same stage and date again changes nothing, and a wrong record can be withdrawn (voided); it is kept for the audit trail.

**Attribution, rule v1.** A stage is credited to the campaign of the family's latest live visit booking made before that day. With no booking, it goes to the campaign of their latest answered call or WhatsApp reply in the 90 days before. With neither, it is credited to no campaign. Each record stores the rule version, so a later rule can be told apart.

Campaign results show the funnel through Joined, and the cost per visit attended, per application, per fee paid and per admission. Counts are cumulative: a family who joined also counts as applied and paid. Results warn when fewer than 70% of held visits are marked or few admissions are recorded, because the costs are only as good as the marks.

## The admission funnel on the Results tab

The Results tab leads with the **admission funnel**, the `stages` block of the campaign analytics. It counts each family once, at the furthest step they have reached, so every step is no larger than the one before. A family who books a visit over WhatsApp without a call still counts as talked to and interested. The steps are:

| Step | A family is here when |
|---|---|
| On the list | they are in the campaign |
| Tried | they were called or written to on WhatsApp |
| Talked to | they answered a call (not a voicemail) or replied on WhatsApp |
| Interested | a call was labelled a lead |
| Visit booked | they hold a visit that was not cancelled |
| Came to the visit | a visit was marked attended |
| Applied, Fee paid, Joined | that admission stage is recorded and credited to the campaign |

Each step shows:

- **Moved on:** the share of the step before who reached this step. For Came to the visit, it is the share of families whose visit has happened.
- **Stuck here:** how many families reached the step and went no further. Booked visits are split into still to come, missed and not rebooked, and past but not marked.
- **Spend per family:** the campaign's spend divided by the families at the step.

The step with the lowest rate is flagged as the **biggest drop-off**, and the tab says how many families are waiting before it. A step is flagged only when:

- its rate rests on at least 20 families;
- fewer than 100% of those families moved on;
- for the steps after the visit, at least 70% of attendance or admission records are filled in.

Every family sits in exactly one **group**: where it stopped, such as *interested, no visit booked* or *missed the visit, not rebooked*. Each stuck note on the funnel is a link to the People page, filtered to that group (`GET /v1/contacts?campaign_id=…&funnel_group=…`). Two more groups cut across the steps: *hot leads with no visit booked*, and *visiting tomorrow, not confirmed*.

Below the funnel, the tab shows these sections:

- **Do this next.** The groups a counsellor should work first, in this order. Each links to its families; past visits to mark link to the Visits page.
  1. Hot leads with no visit.
  2. Missed visits not rebooked.
  3. Tomorrow's visits not yet confirmed.
  4. Families who came but have not applied.
  5. Past visits whose attendance is not marked.
- **Why families say no.** The objections and other institutions named on this campaign's calls in the last year, from the Insights reasons report, and the reasons stages were marked lost.
- **Return on spend.** Set the **average first-year fee** under Settings → Counsellors and value. The tab then shows what the families who joined are worth against the campaign's spend, for example "17×". If the cost per admission before ReachLoop is also set, it says what the same admissions would have cost at that rate. When admission stages are recorded for fewer than 70% of the families who came, it warns that the return is likely higher.
- **Week by week.** The last eight weeks, Monday to Sunday (IST): families talked to, visits booked, families who came, families who joined, spend, and spend per visit booked.

At the bottom, a closed section titled **How the campaign is running** holds the operational detail: who can be called now, call outcomes per call, call attempts by result, WhatsApp delivery, contact status and spend by channel.

## Lead scores

Every family has a score from 0 to 100, **hot** at 70 and **warm** at 40. The score is rules, not a model, so a counsellor can see why: each rule that fired is listed with its points (for example a booked visit, a WhatsApp reply, or questions about fees). Opting out, being marked lost or not being a lead sets it to 0; joining sets it to 100. It is recomputed whenever a call is analysed, a visit is booked or marked, the family writes, or a stage is recorded.

## Counsellors

Each family can belong to one counsellor, and new tasks for that family go to them. With **auto-assign** on (Settings → Counsellors and value), a family who becomes hot goes to the active counsellor with the fewest open tasks. Linking a counsellor to their console key lets **Tasks → Mine** show only their work. Deactivating a counsellor unassigns their families and open tasks.

## Lead sources

A lead source sends each new enquiry into a campaign the moment it is made, instead of days later in a spreadsheet. The enquiry is the person's consent record, so the 7-day calling period starts then.

- **Website form.** The college's server posts to `POST /v1/leads` with `Authorization: Bearer rllead_…`. The token is shown once, when the source is created or its token is rotated; only a hash is stored. A resend with the same `external_id` is ignored. A disabled source or a token from another workspace gets `401`.
- **Meta lead ads.** The Facebook page is subscribed to the `leadgen` webhook at `/v1/webhooks/meta-leads`. Each notice is checked with the app secret's signature, then the lead is read from the Graph API with the page token the source holds (encrypted). Meta forms usually ask one name; it is used as the student's name when there is no other.

Each new enquiry is due for a call at once, with a fresh set of attempts even if the person enquired before. Calls still go out only between 09:00 and 21:00 IST, so an enquiry made at night is first in line when calling opens.

## WhatsApp first

A campaign can open with an approved WhatsApp template before any call (`first_touch`):

- `call_if_no_reply`: people who reply or book on WhatsApp are not called. The rest are called after `wait_minutes` (15 minutes to 2 days). People without a WhatsApp opt-in are called as usual.
- `call_only_if_asked`: only people who tap "call me" are called, and that tap is their consent. People without an opt-in are left out. This is for old lists whose 7-day enquiry period has passed.

A playbook step can carry `skip_if_engaged`, so a family already talking on WhatsApp is not called again. Admissions 1.7.0 uses it on its recalls.

## A/B tests

An `experiment` gives each contact one variant, picked from a hash of the campaign and contact, so the choice is stable and follows the variants' weights. A variant can replace the opening line for a language, or add a `script_note` such as an offer to mention. A replacement opening still has to give the AI disclosure and the recording notice, and is approved when the campaign is published. A control arm that changes nothing is allowed, but at least one arm must change something.

Results compare visits booked per contact reached. A winner is named only when each of the top two arms has at least 30 reached contacts and a two-proportion z-test gives p < 0.05.

## Calls that cost nothing

- **Voicemail and network messages.** Sarvam reports these as connected calls. When the agent ends the call with the reason `voicemail`, or the transcript has only recorded-message wording ("leave a message", "the number you have dialled…"), the call is recorded as voicemail. It is not charged and not analysed, and the number is retried in another band.
- **Dead numbers.** A number Sarvam reports as invalid, or a SIP 404, 484 or 604, closes the contact as `invalid_number`, so it is never dialled again.
- **Replies on WhatsApp.** People who reply or book on WhatsApp before their first call are never called.

The campaign's Savings card counts each of these.

## Fewer calls to the same family

- `cross_campaign_gap_hours` (default 24, 0–168): a family dialled by one campaign rests this long before another campaign of the same workspace may call them.
- `give_up_after_unanswered` (default 6, 2–20): after this many unanswered dials in a row, across all campaigns, the number is left alone. A callback the family asked for still goes through.

## Best time to call

Retries go to the untried time band that people are most likely to answer in. A band this person has answered in before wins; otherwise the band with the workspace's best answer rate wins. A band needs 20 dials in the last 60 days before its rate counts; until then it counts as average, so a new workspace retries as before. Insights → Best times to call shows the rates by band and by hour.

## Reactivating known people

**Add people** on a campaign's Contacts tab brings in people the workspace already has. You can filter by source campaign, lead tier, admission stage (including "nothing recorded"), lost reason, never visited and minimum score. **Count them** is a dry run. People who opted out, invalid numbers and people already in the campaign are always left out. At most 20,000 people are added at a time, and a completed or archived campaign refuses new people.

The calling rules still apply to everyone added. A promotional call needs an enquiry in the last 7 days or explicit consent, so old lists belong in the **Reactivation** template (v1.0.0): it opens on WhatsApp with `admissions_open` and calls only the people who ask.

## Insights

- **Value:** the work done (calls answered, minutes, unanswered dials, WhatsApp conversations) turned into counsellor hours and rupees. The figures come from Settings → Counsellors and value. The page also shows spend, visits held and attended, admissions, cost per admission, and the saving against the cost per admission before ReachLoop, if you give it.
- **Why families say no:** objections by category with a share and examples, the lost reasons, and the competitors named on calls. A reviewer's correction wins over the analyser.
- **Best times to call:** answer rates by band and hour, in IST.
- **Counsellors:** families, hot leads, tasks done, open and overdue, the median hours to finish a task, visits attended and admissions per counsellor.
- **Admissions sheet:** the upload described under [Admission stages](#admission-stages).
