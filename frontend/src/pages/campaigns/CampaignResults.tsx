import type { ReactNode } from "react";
import { useMutation } from "@tanstack/react-query";
import { ChevronRight, Download, RefreshCw } from "lucide-react";
import { Link } from "react-router";
import { api } from "../../api/endpoints";
import { useAnalytics, useEffectiveSpec, useEligibility } from "../../api/queries";
import type { CampaignDetail, ExperimentResult, Funnel, FunnelStepKey } from "../../api/types";
import { BarList } from "../../components/charts";
import { ErrorBox, useToast } from "../../components/feedback";
import { Badge, Button, Card, CardBody, CardHeader, Notice, Spinner, Stat, StatRow } from "../../components/ui";
import { cn } from "../../lib/cn";
import { downloadText } from "../../lib/download";
import { formatCount, formatInr, formatPercent, formatRelative, humanize } from "../../lib/format";
import { biggestDrop, peopleHref, rateOf, STEP_LABELS, stuckNotes } from "../../lib/funnel";
import type { StuckNote } from "../../lib/funnel";
import { BLOCK_REASONS, CONTACT_STATUSES, SYSTEM_OUTCOMES } from "../../lib/labels";
import { DoThisNext, ReturnOnSpend, WeeklyTrend, WhyFamiliesSayNo } from "./resultsParts";

function Eligibility({ campaignId }: { campaignId: string }) {
  const eligibility = useEligibility(campaignId);
  if (eligibility.isLoading) return <Spinner />;
  if (eligibility.error) return <ErrorBox error={eligibility.error} />;
  const e = eligibility.data!;
  const blocks = Object.entries(e.blocks).map(([key, value]) => ({
    key,
    label: BLOCK_REASONS[key]?.label ?? humanize(key),
    value,
  }));
  return (
    <>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div>
          <div className="text-xs text-muted">Open contacts</div>
          <div className="text-xl font-semibold">{formatCount(e.open_contacts)}</div>
        </div>
        <div>
          <div className="text-xs text-muted">Can be called now</div>
          <div className="text-xl font-semibold text-success">{formatCount(e.callable_now)}</div>
        </div>
        <div>
          <div className="text-xs text-muted">Waiting</div>
          <div className="text-xl font-semibold">{formatCount(e.waiting)}</div>
        </div>
        <div>
          <div className="text-xs text-muted">Never callable</div>
          <div className="text-xl font-semibold">{formatCount(e.permanently_blocked)}</div>
        </div>
      </div>
      {blocks.length > 0 && (
        <div className="mt-5">
          <div className="mb-2 text-sm font-medium text-ink-2">Why the rest cannot be called now</div>
          <BarList data={blocks} total={e.open_contacts} />
          <p className="mt-2 text-xs text-muted">A contact can be held back for more than one reason.</p>
        </div>
      )}
      <p className="mt-4 text-xs text-muted">
        Checked against the {e.spec_source} {formatRelative(e.evaluated_at)}, as the dialler would right now.
      </p>
    </>
  );
}

/** One chart in the shared breakdown panel: its own heading, no box of its own. */
function Breakdown({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <div className="min-w-0 px-5 py-4">
      <h2 className="text-[15px] font-semibold text-ink">{title}</h2>
      {description && <p className="mt-0.5 max-w-[68ch] text-sm text-muted">{description}</p>}
      <div className="mt-4">{children}</div>
    </div>
  );
}

const COST_ROWS: [keyof Funnel["spend_inr"], string][] = [
  ["per_visit_booked", "Per visit booked"],
  ["per_visit_attended", "Per family who came"],
  ["per_application", "Per application"],
  ["per_fee_paid", "Per fee paid"],
  ["per_enrolment", "Per enrolment"],
];

const trusted = (share: number | null, f: Funnel) => share !== null && share >= f.completeness.trusted_from;

/** How much of the data after "visit booked" has been recorded, so a cost per stage is read for what it is. */
function Completeness({ f }: { f: Funnel }) {
  const { attendance, admissions } = f.completeness;
  if (attendance === null && admissions === null) return null;
  const weak = !trusted(attendance, f) || !trusted(admissions, f);
  return (
    <p className={weak ? "mt-4 text-xs text-warning" : "mt-4 text-xs text-muted"}>
      {attendance !== null ? `Attendance marked for ${formatPercent(attendance)} of past visits. ` : ""}
      {admissions !== null ? `Admission stage known for ${formatPercent(admissions)} of families who came. ` : ""}
      {weak ? "Mark visits and record stages for figures you can rely on." : ""}
      {f.visits.unmarked ? ` ${formatCount(f.visits.unmarked)} visit(s) still to mark.` : ""}
    </p>
  );
}

function Savings({ f }: { f: Funnel }) {
  const s = f.savings;
  const rows = [
    { key: "first", label: "WhatsApp first touches sent", value: s.first_touch_messages },
    { key: "replied", label: "Replied on WhatsApp, so not called", value: s.replied_on_whatsapp_no_call },
    { key: "whatsapp_only", label: "Written to only, never called", value: s.whatsapp_only_no_call },
    { key: "voicemail", label: "Voicemails not charged", value: s.voicemail_calls_not_charged },
    { key: "dead", label: "Dead numbers dropped", value: s.dead_numbers_stopped },
    { key: "never", label: "Numbers that never answer, left alone", value: s.never_answering_stopped },
  ];
  if (!rows.some((r) => r.value > 0)) return null;
  return (
    <Card>
      <CardHeader
        title="Call minutes saved"
        description={
          s.voicemail_minutes_not_charged
            ? `${s.voicemail_minutes_not_charged} voicemail minutes were not charged.`
            : "Calls the campaign did not need to make or pay for."
        }
      />
      <CardBody>
        <BarList data={rows} />
      </CardBody>
    </Card>
  );
}

/** Who is stuck at a step, each group a link to those families on the People page. */
function StuckList({ notes, campaignId, className }: { notes: StuckNote[]; campaignId: string; className?: string }) {
  return (
    <ul className={cn("space-y-0.5", className)}>
      {notes.map((note) => (
        <li key={note.group}>
          <Link
            to={peopleHref(campaignId, note.group)}
            className="text-ink-2 underline decoration-rule underline-offset-2 hover:text-accent-strong hover:decoration-accent"
          >
            {note.text}
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** The admission funnel: each family once, at its furthest step, with who is stuck where. */
function FamilyFunnelTable({ f, campaignId, actions }: { f: Funnel; campaignId: string; actions: ReactNode }) {
  const { steps } = f.stages;
  const listed = steps[0]?.count ?? 0;
  const drop = biggestDrop(f.stages);
  return (
    <Card>
      <CardHeader
        title="Admission funnel"
        description="Each family is counted once, at the furthest step they have reached. Rates are out of the step before."
        actions={actions}
      />
      {drop && (
        <div className="border-b border-rule bg-warning-soft px-5 py-3 text-sm text-ink">
          <span className="font-semibold">Biggest drop-off.</span> {drop}
        </div>
      )}
      {listed === 0 ? (
        <CardBody>
          <p className="text-sm text-muted">No families yet. Upload a list on the Contacts tab.</p>
        </CardBody>
      ) : (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>Step</th>
                <th className="text-right">Families</th>
                <th className="text-right">Moved on</th>
                <th className="max-md:hidden">Stuck here</th>
                <th className="text-right max-md:hidden">Spend per family</th>
              </tr>
            </thead>
            <tbody>
              {steps.map((step) => {
                const isDrop = step.key === f.stages.biggest_drop;
                const of = rateOf(step);
                const notes = stuckNotes(step);
                const share = listed ? step.count / listed : 0;
                return (
                  <tr key={step.key} className={isDrop ? "[&>td]:bg-warning-soft" : undefined}>
                    <td className="min-w-36 md:min-w-48">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium text-ink">{STEP_LABELS[step.key]}</span>
                        {step.key === "interested" && step.hot ? (
                          <span className="text-xs text-muted">{formatCount(step.hot)} hot</span>
                        ) : null}
                        {isDrop && <Badge tone="amber">Biggest drop-off</Badge>}
                      </div>
                      <div
                        className="mt-1.5 h-1.5 rounded-sm bg-paper-3"
                        role="img"
                        aria-label={`${STEP_LABELS[step.key]}: ${formatPercent(share)} of the list`}
                      >
                        {share > 0 && (
                          <div
                            className={cn("h-full rounded-sm", isDrop ? "bg-warning" : "bg-accent")}
                            style={{ width: `${Math.max(share * 100, 1)}%` }}
                          />
                        )}
                      </div>
                      {notes.length > 0 && (
                        // On small screens the stuck column is hidden, so who is stuck sits under the step.
                        <StuckList notes={notes} campaignId={campaignId} className="mt-1.5 text-xs md:hidden" />
                      )}
                    </td>
                    <td className="text-right align-top font-semibold text-ink tabular-nums">
                      {formatCount(step.count)}
                    </td>
                    <td className="text-right align-top tabular-nums">
                      {of === null ? (
                        <span className="text-muted">None</span>
                      ) : (
                        <>
                          <div className={step.trusted ? "font-medium text-ink" : "text-muted"}>
                            {formatPercent(step.rate)}
                          </div>
                          <div className="text-xs text-muted md:whitespace-nowrap">
                            {step.trusted ? `of ${of}` : "records incomplete"}
                          </div>
                        </>
                      )}
                    </td>
                    <td className="align-top text-sm text-ink-2 max-md:hidden">
                      {notes.length ? (
                        <StuckList notes={notes} campaignId={campaignId} />
                      ) : (
                        <span className="text-muted">None</span>
                      )}
                    </td>
                    <td className="text-right align-top text-ink-2 tabular-nums max-md:hidden">
                      {formatInr(step.cost_per_family_inr)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="px-5 pb-4">
        <Completeness f={f} />
      </div>
    </Card>
  );
}

function ExperimentCard({ result }: { result: ExperimentResult }) {
  const leader = result.variants.find((v) => v.key === result.leader);
  return (
    <Card>
      <CardHeader
        title={`A/B test: ${result.name}`}
        description={
          !result.enough_data
            ? `Too early to call: each variant needs ${result.min_reached_per_variant} families reached.`
            : result.significant && leader
              ? `${leader.label} books more visits, and the gap is unlikely to be chance (p = ${result.p_value}).`
              : `No clear winner yet${result.p_value !== null ? ` (p = ${result.p_value})` : ""}.`
        }
      />
      <div className="overflow-x-auto">
        <table className="table">
          <thead>
            <tr>
              <th>Variant</th>
              <th className="text-right">Contacts</th>
              <th className="text-right">Reached</th>
              <th className="text-right">Visits booked</th>
              <th className="text-right">Booking rate</th>
            </tr>
          </thead>
          <tbody>
            {result.variants.map((v) => (
              <tr key={v.key}>
                <td className="font-medium text-ink">
                  {v.label}
                  {result.significant && v.key === result.leader ? (
                    <span className="ml-2 text-xs font-normal text-success">Leading</span>
                  ) : null}
                </td>
                <td className="text-right tabular-nums">{formatCount(v.contacts)}</td>
                <td className="text-right tabular-nums">{formatCount(v.reached)}</td>
                <td className="text-right tabular-nums">{formatCount(v.visits_booked)}</td>
                <td className="text-right tabular-nums">{formatPercent(v.booking_rate)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

export function CampaignResults({ campaign, live }: { campaign: CampaignDetail; live: boolean }) {
  const analytics = useAnalytics(campaign.id, live);
  const { spec } = useEffectiveSpec(campaign.id);
  const toast = useToast();

  const exportCsv = useMutation({
    mutationFn: () => api.exportCsv(campaign.id),
    onSuccess: (csv) => {
      const safe =
        campaign.name
          .replace(/[^\w-]+/g, "-")
          .replace(/^-|-$/g, "")
          .toLowerCase() || "campaign";
      downloadText(`${safe}-contacts.csv`, csv);
      toast("Export downloaded. Phone numbers are masked; the export is recorded in the audit log.");
    },
    onError: (error) => toast(error.message, "error"),
  });

  if (analytics.isLoading) return <Spinner />;
  if (analytics.error) return <ErrorBox error={analytics.error} />;
  const f = analytics.data!;

  const labelName = (key: string) => spec?.outcome.labels.find((l) => l.key === key)?.label ?? humanize(key);
  const contactStatuses = ["pending", "in_progress", "done", "stopped"].map((key) => ({
    key,
    label: CONTACT_STATUSES[key] ?? humanize(key),
    value: f.contacts[key] ?? 0,
  }));
  const outcomes = Object.entries(f.outcomes)
    .map(([key, value]) => ({ key, label: labelName(key), value }))
    .toSorted((a, b) => b.value - a.value);
  const systemOutcomes = Object.entries(f.calls.system_outcomes)
    .map(([key, value]) => ({ key, label: SYSTEM_OUTCOMES[key] ?? humanize(key), value }))
    .toSorted((a, b) => b.value - a.value);
  const messages = Object.entries(f.whatsapp.by_status).map(([key, value]) => ({ key, label: humanize(key), value }));

  const step = (key: FunnelStepKey) => f.stages.steps.find((s) => s.key === key);
  const worked = step("worked");
  const talked = step("talked");
  const interested = step("interested");
  const booked = step("visit_booked");
  const visited = step("visited");
  const notTried = step("listed")?.stuck ?? 0;

  const actions = (
    <>
      <Button
        size="sm"
        variant="ghost"
        icon={<RefreshCw className="size-3.5" />}
        onClick={() => void analytics.refetch()}
        loading={analytics.isFetching}
      >
        Refresh
      </Button>
      <Button
        size="sm"
        icon={<Download className="size-3.5" />}
        onClick={() => exportCsv.mutate()}
        loading={exportCsv.isPending}
      >
        Export contacts CSV
      </Button>
    </>
  );

  return (
    <div className="space-y-6">
      {!campaign.current_version && (
        <Notice tone="blue" title="Not published yet">
          Results appear once the campaign is published and calling starts. Meanwhile, set it up and upload contacts.
        </Notice>
      )}

      <StatRow>
        <Stat
          label="Talked to"
          value={formatCount(talked?.count)}
          hint={
            worked?.count
              ? `${formatPercent(talked?.rate)} of ${formatCount(worked.count)} tried${notTried ? `, ${formatCount(notTried)} not tried yet` : ""}`
              : `${formatCount(f.contacts.total)} families on the list`
          }
        />
        <Stat
          label="Interested"
          value={formatCount(interested?.count)}
          hint={
            interested?.hot
              ? `${formatCount(interested.hot)} hot`
              : `${formatPercent(interested?.rate)} of those talked to`
          }
        />
        <Stat
          label="Visits booked"
          value={formatCount(booked?.count)}
          hint={
            visited?.rate !== null && visited?.rate !== undefined
              ? `${formatPercent(visited.rate)} came${visited.trusted ? "" : " (attendance not all marked)"}`
              : `${formatCount(f.visits.visitors)} visitors expected`
          }
        />
        <Stat
          label="Joined"
          value={formatCount(f.admissions.joined)}
          hint={
            f.spend_inr.per_enrolment
              ? `${formatInr(f.spend_inr.per_enrolment)} per enrolment${trusted(f.completeness.admissions, f) ? "" : " (data incomplete)"}`
              : `${formatCount(f.visits.attended)} came to a visit`
          }
        />
        <Stat
          label="Spend"
          value={formatInr(f.spend_inr.total)}
          hint={
            f.returns.return_multiple !== null
              ? `${f.returns.return_multiple}× back in first-year fees`
              : f.spend_inr.per_visit_booked
                ? `${formatInr(f.spend_inr.per_visit_booked)} per visit booked`
                : "No visits booked yet"
          }
        />
      </StatRow>

      <FamilyFunnelTable f={f} campaignId={campaign.id} actions={actions} />

      <DoThisNext campaignId={campaign.id} f={f} />
      <div className="grid gap-6 lg:grid-cols-2">
        <WhyFamiliesSayNo campaignId={campaign.id} f={f} />
        <ReturnOnSpend f={f} />
      </div>
      <WeeklyTrend weeks={f.weekly} />
      {f.experiment ? <ExperimentCard result={f.experiment} /> : null}
      <Savings f={f} />

      <details className="group border-t border-rule">
        <summary className="flex cursor-pointer list-none items-start gap-2 rounded-control py-4 [&::-webkit-details-marker]:hidden">
          <ChevronRight
            className="mt-0.5 size-4 shrink-0 text-muted group-open:rotate-90 motion-safe:transition-transform"
            aria-hidden
          />
          <span className="min-w-0">
            <span className="block text-lg leading-snug font-semibold text-ink">How the campaign is running</span>
            <span className="mt-0.5 block text-sm text-muted">
              Who can be called now, call and message results, contact status and spend by channel.
            </span>
          </span>
        </summary>
        <div className="space-y-6 pt-2 pb-2">
          <Card>
            <CardHeader title="Callable right now" description="The dial checks run for every open contact." />
            <CardBody>
              <Eligibility campaignId={campaign.id} />
            </CardBody>
          </Card>

          <section className="grid rounded-card border border-rule bg-paper lg:grid-cols-2 [&>div]:border-rule max-lg:[&>div+div]:border-t lg:[&>div:nth-child(even)]:border-l lg:[&>div:nth-child(n+3)]:border-t">
            <Breakdown
              title="Call outcomes"
              description="One per analysed call: the analyser's label, or the reviewer's where one was corrected."
            >
              <BarList data={outcomes} empty="No calls analysed yet." />
            </Breakdown>
            <Breakdown title="Contacts by status">
              <BarList
                data={contactStatuses}
                total={f.contacts.total}
                empty="No contacts yet. Upload a list on the Contacts tab."
              />
            </Breakdown>
            <Breakdown
              title="Call attempts by result"
              description={`${formatCount(f.calls.attempts)} attempts, ${f.calls.connected_minutes} min connected`}
            >
              <BarList data={systemOutcomes} empty="No calls placed yet." />
            </Breakdown>
            <Breakdown title="WhatsApp messages" description={`${formatCount(f.whatsapp.messages)} in all`}>
              <BarList data={messages} empty="No messages sent yet." />
            </Breakdown>
          </section>

          <Card>
            <CardHeader title="Spend" />
            <div className="overflow-x-auto">
              <table className="table">
                <tbody>
                  <tr>
                    <td className="text-ink-2">Calls</td>
                    <td className="text-right font-medium tabular-nums">{formatInr(f.spend_inr.calls)}</td>
                  </tr>
                  <tr>
                    <td className="text-ink-2">WhatsApp</td>
                    <td className="text-right font-medium tabular-nums">{formatInr(f.spend_inr.whatsapp)}</td>
                  </tr>
                  <tr>
                    <td className="font-medium text-ink">Total</td>
                    <td className="text-right font-semibold tabular-nums">{formatInr(f.spend_inr.total)}</td>
                  </tr>
                  {COST_ROWS.map(([key, label]) =>
                    f.spend_inr[key] ? (
                      <tr key={key}>
                        <td className="text-ink-2">{label}</td>
                        <td className="text-right tabular-nums">{formatInr(f.spend_inr[key])}</td>
                      </tr>
                    ) : null,
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      </details>
    </div>
  );
}
