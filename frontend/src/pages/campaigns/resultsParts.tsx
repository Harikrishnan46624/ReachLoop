// The business sections of a campaign's Results tab, below the admission funnel: what to do next,
// why families say no, what the admissions are worth against the spend, and the week-by-week trend.

import { ArrowRight } from "lucide-react";
import { Link } from "react-router";
import { LOST_REASONS, useReasonsReport } from "../../api/growth";
import type { Funnel, WeekResult } from "../../api/types";
import { BarList } from "../../components/charts";
import { ErrorBox } from "../../components/feedback";
import { Card, CardBody, CardHeader, LinkButton, Spinner } from "../../components/ui";
import { formatCount, formatDayMonth, formatInr, humanize } from "../../lib/format";
import { nextActions } from "../../lib/funnel";

/** The groups a counsellor should work first, each a link to the families in it. */
export function DoThisNext({ campaignId, f }: { campaignId: string; f: Funnel }) {
  const actions = nextActions(campaignId, f.stages, f.visits.unmarked);
  if (!actions.length) return null;
  return (
    <Card>
      <CardHeader title="Do this next" description="Families waiting on the team, most urgent first." />
      <ol className="divide-y divide-rule">
        {actions.map((a) => (
          <li key={a.key} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-5 py-3">
            <span className="w-10 shrink-0 text-xl font-semibold text-ink tabular-nums">{formatCount(a.count)}</span>
            <span className="min-w-0 flex-1 basis-60">
              <span className="block text-sm font-medium text-ink">{a.title}</span>
              <span className="block text-xs text-muted">{a.detail}</span>
            </span>
            <Link
              to={a.href}
              className="inline-flex items-center gap-1 text-sm font-medium whitespace-nowrap text-accent hover:text-accent-strong"
            >
              {a.link}
              <ArrowRight className="size-3.5" aria-hidden />
            </Link>
          </li>
        ))}
      </ol>
    </Card>
  );
}

const TOP_OBJECTIONS = 6;
// The reasons report reaches back at most a year; a campaign's calls fall inside that.
const REASONS_DAYS = 365;

/** Why families said no on this campaign's calls, who they chose instead, and why stages were lost. */
export function WhyFamiliesSayNo({ campaignId, f }: { campaignId: string; f: Funnel }) {
  const reasons = useReasonsReport(REASONS_DAYS, campaignId);
  const lost = Object.entries(f.admissions.lost_by_reason).map(([key, value]) => ({
    key,
    label: LOST_REASONS[key as keyof typeof LOST_REASONS] ?? humanize(key),
    value,
  }));
  const r = reasons.data;
  return (
    <Card>
      <CardHeader
        title="Why families say no"
        description="Objections and other institutions named on this campaign's calls, and why stages were marked lost."
      />
      <CardBody className="space-y-5">
        {reasons.isLoading ? (
          <Spinner />
        ) : reasons.error ? (
          <ErrorBox error={reasons.error} />
        ) : (
          <>
            <section aria-label="Objections">
              <h3 className="mb-2 text-sm font-medium text-ink-2">Objections on calls</h3>
              <BarList
                data={(r?.objections ?? [])
                  .slice(0, TOP_OBJECTIONS)
                  .map((o) => ({ key: o.category, label: o.label, value: o.count }))}
                empty="No objections heard yet."
              />
            </section>
            {r?.competitors.length ? (
              <section aria-label="Other institutions named">
                <h3 className="mb-2 text-sm font-medium text-ink-2">Other institutions named</h3>
                <BarList data={r.competitors.map((c) => ({ key: c.name, label: c.name, value: c.mentions }))} />
              </section>
            ) : null}
          </>
        )}
        {lost.length ? (
          <section aria-label="Why families were lost">
            <h3 className="mb-2 text-sm font-medium text-ink-2">Marked lost</h3>
            <BarList data={lost} />
          </section>
        ) : null}
      </CardBody>
    </Card>
  );
}

/** What the families who joined are worth in first-year fees, against what the campaign spent. */
export function ReturnOnSpend({ f }: { f: Funnel }) {
  const r = f.returns;
  if (r.average_fee_inr === null) {
    return (
      <Card>
        <CardHeader title="Return on spend" />
        <CardBody className="space-y-3">
          <p className="max-w-[60ch] text-sm text-ink-2">
            Set your average first-year fee to see what the families who joined are worth against what this campaign
            spent.
          </p>
          <LinkButton to="/settings?tab=growth" size="sm">
            Set the average fee
          </LinkButton>
        </CardBody>
      </Card>
    );
  }
  const saved = r.saved_vs_baseline_inr === null ? null : Number(r.saved_vs_baseline_inr);
  return (
    <Card>
      <CardHeader
        title="Return on spend"
        description={`At an average first-year fee of ${formatInr(r.average_fee_inr)}.`}
      />
      <CardBody className="space-y-4">
        {r.joined === 0 ? (
          <p className="text-sm text-ink-2">
            No admissions recorded for this campaign yet. Each one is worth {formatInr(r.average_fee_inr)} in its first
            year.
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
              <span className="text-3xl font-semibold text-ink tabular-nums">
                {r.return_multiple !== null ? `${r.return_multiple}×` : formatInr(r.fee_value_inr)}
              </span>
              <span className="text-sm text-muted">
                {r.return_multiple !== null ? "the spend, in first-year fees" : "in first-year fees"}
              </span>
            </div>
            <dl className="grid grid-cols-2 gap-3 text-sm">
              <div>
                <dt className="text-muted">
                  Fees from {formatCount(r.joined)} {r.joined === 1 ? "family" : "families"} who joined
                </dt>
                <dd className="font-medium text-ink tabular-nums">{formatInr(r.fee_value_inr)}</dd>
              </div>
              <div>
                <dt className="text-muted">Campaign spend</dt>
                <dd className="font-medium text-ink tabular-nums">{formatInr(f.spend_inr.total)}</dd>
              </div>
            </dl>
            {saved !== null && r.baseline_cost_per_admission_inr !== null ? (
              <p className="text-sm text-ink-2">
                At your earlier {formatInr(r.baseline_cost_per_admission_inr)} per admission, these admissions would
                have cost{" "}
                {saved >= 0
                  ? `${formatInr(saved)} more than this campaign spent.`
                  : `${formatInr(-saved)} less than this campaign spent.`}
              </p>
            ) : null}
          </>
        )}
        {!r.trusted ? (
          <p className="text-xs text-warning">
            Admission stages are recorded for only some of the families who came, so the return is likely higher.
          </p>
        ) : null}
      </CardBody>
    </Card>
  );
}

/** The last eight weeks, so the team can see whether the campaign is getting better or worse. */
export function WeeklyTrend({ weeks }: { weeks: WeekResult[] }) {
  if (!weeks.some((w) => w.talked || w.visits_booked || w.visited || w.joined || Number(w.spend_inr))) return null;
  const most = Math.max(1, ...weeks.map((w) => w.visits_booked));
  const last = weeks.length - 1;
  return (
    <Card>
      <CardHeader title="Week by week" description="What happened in each week, Monday to Sunday." />
      <div className="overflow-x-auto">
        <table className="table">
          <thead>
            <tr>
              <th>Week of</th>
              <th className="text-right">Talked to</th>
              <th>Visits booked</th>
              <th className="text-right">Came</th>
              <th className="text-right">Joined</th>
              <th className="text-right">Spend</th>
              <th className="text-right">Spend per visit booked</th>
            </tr>
          </thead>
          <tbody>
            {weeks.map((w, i) => (
              <tr key={w.week_start}>
                <td className="whitespace-nowrap text-ink-2">
                  {formatDayMonth(`${w.week_start}T00:00:00+05:30`)}
                  {i === last ? <span className="ml-1.5 text-xs text-muted">so far</span> : null}
                </td>
                <td className="text-right tabular-nums">{formatCount(w.talked)}</td>
                <td className="min-w-36 font-medium text-ink tabular-nums">
                  {formatCount(w.visits_booked)}
                  <span className="mt-1 block h-1.5 rounded-sm bg-paper-3" aria-hidden>
                    {w.visits_booked > 0 && (
                      <span
                        className="block h-full rounded-sm bg-accent"
                        style={{ width: `${(w.visits_booked / most) * 100}%` }}
                      />
                    )}
                  </span>
                </td>
                <td className="text-right tabular-nums">{formatCount(w.visited)}</td>
                <td className="text-right tabular-nums">{formatCount(w.joined)}</td>
                <td className="text-right tabular-nums">{formatInr(w.spend_inr)}</td>
                <td className="text-right text-ink-2 tabular-nums">{formatInr(w.per_visit_booked_inr)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}
