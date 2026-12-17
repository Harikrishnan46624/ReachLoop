// Insights: what the service saved, why families say no, when people pick up, and how each
// counsellor's families are doing. Also where the admissions office's sheet is uploaded, so the
// figures run all the way to enrolment.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Upload } from "lucide-react";
import { useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import {
  growthApi,
  useCallTimes,
  useCounsellorReport,
  useReasonsReport,
  useValueReport,
  type AdmissionImportReport,
} from "../api/growth";
import { isForbidden, useCampaigns } from "../api/queries";
import { BarList, MeterList } from "../components/charts";
import { ErrorBox, useToast } from "../components/feedback";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Notice,
  PageHeader,
  Select,
  Spinner,
  Stat,
  StatRow,
  Tabs,
} from "../components/ui";
import { formatCount, formatInr, formatPercent } from "../lib/format";

type View = "value" | "reasons" | "times" | "counsellors" | "admissions";

const VIEWS: { key: View; label: string }[] = [
  { key: "value", label: "Value" },
  { key: "reasons", label: "Why families say no" },
  { key: "times", label: "Best times to call" },
  { key: "counsellors", label: "Counsellors" },
  { key: "admissions", label: "Admissions sheet" },
];

const PERIODS = [7, 30, 90, 365] as const;

function Value({ days }: { days: number }) {
  const report = useValueReport(days);
  if (report.isLoading) return <Spinner />;
  if (report.error) return <ErrorBox error={report.error} />;
  const r = report.data!;
  const saved = r.results.saved_against_baseline_inr;
  return (
    <div className="space-y-6">
      <StatRow>
        <Stat
          label="Counsellor time saved"
          value={`${r.time_saved.hours} h`}
          hint={`worth ${formatInr(r.time_saved.value_inr)}`}
          tone="good"
        />
        <Stat label="Spent" value={formatInr(r.spend_inr.total)} hint="calls and WhatsApp" />
        <Stat
          label="Families who came"
          value={formatCount(r.results.visits_attended)}
          hint={`of ${formatCount(r.results.visits_held)} visits`}
        />
        <Stat
          label="Cost per admission"
          value={r.results.cost_per_admission_inr ? formatInr(r.results.cost_per_admission_inr) : "None"}
          hint={
            r.results.baseline_cost_per_admission_inr
              ? `${formatInr(r.results.baseline_cost_per_admission_inr)} before`
              : `${formatCount(r.results.admissions_joined)} joined`
          }
          tone={saved && Number(saved) > 0 ? "good" : "default"}
        />
      </StatRow>
      {saved !== null ? (
        <Notice tone={Number(saved) >= 0 ? "green" : "amber"} title="Against your cost per admission before">
          {Number(saved) >= 0
            ? `These ${formatCount(r.results.admissions_joined)} admissions cost ${formatInr(saved)} less than they would have at your earlier cost per admission.`
            : `These admissions cost ${formatInr(String(-Number(saved)))} more than at your earlier cost per admission.`}
        </Notice>
      ) : (
        <Notice tone="blue">
          Set what one admission cost before ReachLoop in{" "}
          <Link to="/settings?tab=growth" className="font-medium underline">
            Settings
          </Link>{" "}
          to compare.
        </Notice>
      )}
      <Card>
        <CardHeader
          title="The work done for you"
          description="Time saved is an estimate: each item times the minutes a counsellor would spend on it, from your Settings."
        />
        <div className="overflow-x-auto">
          <table className="table">
            <tbody>
              <tr>
                <td className="text-ink-2">Calls that reached someone</td>
                <td className="text-right tabular-nums">{formatCount(r.work.calls_connected)}</td>
                <td className="text-right text-xs text-muted">
                  {r.time_saved.assumptions.minutes_per_connected_call} min each
                </td>
              </tr>
              <tr>
                <td className="text-ink-2">Dials nobody answered</td>
                <td className="text-right tabular-nums">{formatCount(r.work.dials_unanswered)}</td>
                <td className="text-right text-xs text-muted">
                  {r.time_saved.assumptions.minutes_per_unanswered_dial} min each
                </td>
              </tr>
              <tr>
                <td className="text-ink-2">WhatsApp conversations</td>
                <td className="text-right tabular-nums">{formatCount(r.work.whatsapp_conversations)}</td>
                <td className="text-right text-xs text-muted">
                  {r.time_saved.assumptions.minutes_per_whatsapp_conversation} min each
                </td>
              </tr>
              <tr>
                <td className="text-ink-2">Talk time on calls</td>
                <td className="text-right tabular-nums">{r.work.connected_minutes} min</td>
                <td className="text-right text-xs text-muted">billed</td>
              </tr>
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}

function Reasons({ days }: { days: number }) {
  const campaigns = useCampaigns();
  const [campaignId, setCampaignId] = useState("");
  const report = useReasonsReport(days, campaignId || undefined);
  const r = report.data;
  return (
    <div className="space-y-6">
      <Select aria-label="Campaign" value={campaignId} onChange={(e) => setCampaignId(e.target.value)} className="w-64">
        <option value="">All campaigns</option>
        {campaigns.data?.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
          </option>
        ))}
      </Select>
      {report.isLoading ? (
        <Spinner />
      ) : report.error ? (
        <ErrorBox error={report.error} />
      ) : r ? (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader
              title="Objections on calls"
              description="The main reason a parent gave, as the call analyser filed it."
            />
            <CardBody>
              <BarList
                data={r.objections.map((o) => ({ key: o.category, label: o.label, value: o.count }))}
                empty="No objections heard yet."
              />
              {r.objections.some((o) => o.examples.length) ? (
                <dl className="mt-5 space-y-3 text-xs">
                  {r.objections
                    .filter((o) => o.examples.length)
                    .slice(0, 3)
                    .map((o) => (
                      <div key={o.category}>
                        <dt className="font-medium text-ink-2">{o.label}</dt>
                        {o.examples.map((e) => (
                          <dd key={e} className="text-muted">
                            “{e}”
                          </dd>
                        ))}
                      </div>
                    ))}
                </dl>
              ) : null}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Families marked lost" description="Reasons the admissions team recorded." />
            <CardBody>
              <BarList
                data={r.lost.map((l) => ({ key: l.reason, label: l.label, value: l.count }))}
                empty="No family marked lost yet."
              />
            </CardBody>
          </Card>
          <Card className="lg:col-span-2">
            <CardHeader title="Who they chose instead" description="Institutions parents named on calls." />
            <CardBody>
              <BarList
                data={r.competitors.map((c) => ({ key: c.name, label: c.name, value: c.mentions }))}
                empty="No other institution named yet."
              />
            </CardBody>
          </Card>
        </div>
      ) : null}
    </div>
  );
}

function CallTimes() {
  const report = useCallTimes();
  if (report.isLoading) return <Spinner />;
  if (report.error) return <ErrorBox error={report.error} />;
  const r = report.data!;
  if (!r.bands.length) {
    return <EmptyState title="No calls yet">Pick-up rates appear once calls have been made.</EmptyState>;
  }
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Card>
        <CardHeader
          title="By calling band"
          description={`Retries go to the band people pick up in most, once a band has ${r.min_dials} dials. Last ${r.lookback_days} days.`}
        />
        <CardBody>
          <MeterList
            data={r.bands.map((b) => ({
              key: b.band,
              label: b.band.charAt(0).toUpperCase() + b.band.slice(1),
              hint: b.trusted ? undefined : "too few dials to rely on",
              value: b.picked_up,
              of: b.dials,
            }))}
          />
        </CardBody>
      </Card>
      <Card>
        <CardHeader title="By hour (IST)" description="Share of dials picked up in each hour." />
        <CardBody>
          <MeterList
            data={r.hours.map((h) => ({
              key: String(h.hour),
              label: `${String(h.hour).padStart(2, "0")}:00`,
              value: h.picked_up,
              of: h.dials,
            }))}
          />
        </CardBody>
      </Card>
    </div>
  );
}

function Counsellors({ days }: { days: number }) {
  const report = useCounsellorReport(days);
  if (report.isLoading) return <Spinner />;
  if (report.error) return <ErrorBox error={report.error} />;
  const rows = report.data!.counsellors;
  if (!rows.length) {
    return (
      <EmptyState title="No counsellors yet">
        Add counsellors in{" "}
        <Link to="/settings?tab=growth" className="font-medium underline">
          Settings
        </Link>
        ; hot leads are then given to whoever has the fewest open tasks.
      </EmptyState>
    );
  }
  return (
    <Card>
      <div className="overflow-x-auto">
        <table className="table">
          <thead>
            <tr>
              <th>Counsellor</th>
              <th className="text-right">Families</th>
              <th className="text-right">Hot</th>
              <th className="text-right">Tasks done</th>
              <th className="text-right">Overdue</th>
              <th className="text-right">Median time to done</th>
              <th className="text-right">Came to a visit</th>
              <th className="text-right">Joined</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((c) => (
              <tr key={c.id}>
                <td className="font-medium text-ink">
                  <Link to={`/people?counsellor=${c.id}`} className="hover:underline">
                    {c.name}
                  </Link>
                  {c.active ? null : <span className="ml-2 text-xs font-normal text-muted">inactive</span>}
                </td>
                <td className="text-right tabular-nums">{formatCount(c.families)}</td>
                <td className="text-right tabular-nums">{formatCount(c.hot_families)}</td>
                <td className="text-right tabular-nums">{formatCount(c.tasks_done)}</td>
                <td
                  className={
                    c.tasks_overdue ? "text-right font-medium text-error tabular-nums" : "text-right tabular-nums"
                  }
                >
                  {formatCount(c.tasks_overdue)}
                </td>
                <td className="text-right tabular-nums">
                  {c.median_hours_to_done === null ? "None" : `${c.median_hours_to_done} h`}
                </td>
                <td className="text-right tabular-nums">{formatCount(c.visits_attended)}</td>
                <td className="text-right tabular-nums">
                  {formatCount(c.admissions_joined)}
                  {c.join_rate !== null ? (
                    <span className="ml-1 text-xs text-muted">{formatPercent(c.join_rate)}</span>
                  ) : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function AdmissionsUpload() {
  const input = useRef<HTMLInputElement>(null);
  const queryClient = useQueryClient();
  const toast = useToast();
  const [report, setReport] = useState<AdmissionImportReport | null>(null);
  const upload = useMutation({
    mutationFn: (file: File) => growthApi.importAdmissions(file),
    onSuccess: (result) => {
      setReport(result);
      toast(`${formatCount(result.recorded)} stage${result.recorded === 1 ? "" : "s"} recorded.`);
      queryClient.invalidateQueries({ queryKey: ["contacts"] });
      queryClient.invalidateQueries({ queryKey: ["insights"] });
      queryClient.invalidateQueries({ queryKey: ["campaigns"] });
    },
  });
  return (
    <Card>
      <CardHeader
        title="Upload the admissions office's sheet"
        description="One row per family and stage: the mobile number, the stage (applied, fee paid, joined or lost), the date, and for a lost family the reason. Rows are matched to people by number; nobody new is added, and the file is not kept."
      />
      <CardBody className="space-y-4">
        <input
          ref={input}
          type="file"
          accept=".csv,.xlsx"
          className="sr-only"
          aria-label="Admissions sheet"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) upload.mutate(file);
            e.target.value = "";
          }}
        />
        <Button
          variant="primary"
          icon={<Upload className="size-4" />}
          loading={upload.isPending}
          onClick={() => input.current?.click()}
        >
          Choose a CSV or Excel file
        </Button>
        {upload.error ? (
          isForbidden(upload.error) ? (
            <Notice tone="amber">Uploading needs the campaign manager, admin or owner role.</Notice>
          ) : (
            <ErrorBox error={upload.error} />
          )
        ) : null}
        {report ? (
          <div className="space-y-3 text-sm">
            <p className="text-ink-2">
              {formatCount(report.rows)} rows: {formatCount(report.recorded)} recorded,{" "}
              {formatCount(report.already_recorded)} already known, {formatCount(report.unmatched)} with a number we do
              not have, {formatCount(report.invalid)} not readable.
            </p>
            {report.issues.length ? (
              <ul className="max-h-60 space-y-1 overflow-y-auto text-xs text-muted">
                {report.issues.map((i) => (
                  <li key={`${i.row}-${i.code}`}>
                    Row {i.row}: {i.message}
                  </li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
      </CardBody>
    </Card>
  );
}

export function Insights() {
  const [params, setParams] = useSearchParams();
  const view = VIEWS.find((v) => v.key === params.get("view"))?.key ?? "value";
  const days = PERIODS.find((p) => String(p) === params.get("days")) ?? 30;
  const set = (key: string, value: string) =>
    setParams(
      (current) => {
        current.set(key, value);
        return current;
      },
      { replace: true },
    );
  return (
    <>
      <PageHeader
        title="Insights"
        description="What the calls and messages did for admissions: time and money saved, why families say no, when they pick up, and how each counsellor's families are doing."
        actions={
          view === "times" || view === "admissions" ? null : (
            <Select
              aria-label="Period"
              value={String(days)}
              onChange={(e) => set("days", e.target.value)}
              className="w-40 py-1.5"
            >
              {PERIODS.map((p) => (
                <option key={p} value={p}>
                  Last {p} days
                </option>
              ))}
            </Select>
          )
        }
      />
      <Tabs label="Insights" tabs={VIEWS} value={view} onChange={(key) => set("view", key)}>
        {view === "value" ? (
          <Value days={days} />
        ) : view === "reasons" ? (
          <Reasons days={days} />
        ) : view === "times" ? (
          <CallTimes />
        ) : view === "counsellors" ? (
          <Counsellors days={days} />
        ) : (
          <AdmissionsUpload />
        )}
      </Tabs>
    </>
  );
}
