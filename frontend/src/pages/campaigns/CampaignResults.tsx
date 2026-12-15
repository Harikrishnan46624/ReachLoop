import type { ReactNode } from "react";
import { useMutation } from "@tanstack/react-query";
import { Download, RefreshCw } from "lucide-react";
import { api } from "../../api/endpoints";
import { useAnalytics, useEffectiveSpec, useEligibility } from "../../api/queries";
import type { CampaignDetail } from "../../api/types";
import { BarList, MeterList } from "../../components/charts";
import { ErrorBox, useToast } from "../../components/feedback";
import { Button, Card, CardBody, CardHeader, Notice, Spinner, Stat, StatRow } from "../../components/ui";
import { downloadText } from "../../lib/download";
import { formatCount, formatInr, formatPercent, formatRelative, humanize } from "../../lib/format";
import { BLOCK_REASONS, CONTACT_STATUSES, SYSTEM_OUTCOMES } from "../../lib/labels";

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
  const leads = f.outcomes.lead ?? 0;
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

  return (
    <div className="space-y-6">
      {!campaign.current_version && (
        <Notice tone="blue" title="Not published yet">
          Results appear once the campaign is published and calling starts. Meanwhile, set it up and upload contacts.
        </Notice>
      )}

      <StatRow>
        <Stat
          label="Contacts"
          value={formatCount(f.contacts.total)}
          hint={`${formatCount(f.calls.attempts)} call attempts`}
        />
        <Stat
          label="Reached"
          value={formatCount(f.calls.contacts_reached)}
          hint={`${formatPercent(f.calls.reach_rate)} of contacts, ${f.calls.connected_minutes} min connected`}
        />
        <Stat
          label="Visits booked"
          value={formatCount(f.visits.booked)}
          hint={`${formatCount(f.visits.visitors)} visitors expected`}
        />
        <Stat
          label="Spend"
          value={formatInr(f.spend_inr.total)}
          hint={
            f.spend_inr.per_visit_booked
              ? `${formatInr(f.spend_inr.per_visit_booked)} per visit booked`
              : "No visits booked yet"
          }
        />
      </StatRow>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader title="Funnel" description="Each step as a share of all contacts." />
          <CardBody>
            <MeterList
              data={[
                { key: "reached", label: "Reached", value: f.calls.contacts_reached, of: f.contacts.total },
                { key: "leads", label: labelName("lead"), hint: "outcomes", value: leads, of: f.contacts.total },
                { key: "visits", label: "Visit booked", value: f.visits.booked, of: f.contacts.total },
              ]}
            />
          </CardBody>
        </Card>

        <Card>
          <CardHeader title="Callable right now" description="The dial checks run for every open contact." />
          <CardBody>
            <Eligibility campaignId={campaign.id} />
          </CardBody>
        </Card>
      </div>

      <section className="grid rounded-card border border-rule bg-paper lg:grid-cols-2 [&>div]:border-rule max-lg:[&>div+div]:border-t lg:[&>div:nth-child(even)]:border-l lg:[&>div:nth-child(n+3)]:border-t">
        <Breakdown title="Call outcomes" description="The analyser's label, or the reviewer's where one was corrected.">
          <BarList data={outcomes} empty="No calls analysed yet." />
        </Breakdown>
        <Breakdown title="Contacts by status">
          <BarList
            data={contactStatuses}
            total={f.contacts.total}
            empty="No contacts yet. Upload a list on the Contacts tab."
          />
        </Breakdown>
        <Breakdown title="Call attempts by result">
          <BarList data={systemOutcomes} empty="No calls placed yet." />
        </Breakdown>
        <Breakdown title="WhatsApp messages" description={`${formatCount(f.whatsapp.messages)} in all`}>
          <BarList data={messages} empty="No messages sent yet." />
        </Breakdown>
      </section>

      <Card>
        <CardHeader
          title="Spend"
          actions={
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
          }
        />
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
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
