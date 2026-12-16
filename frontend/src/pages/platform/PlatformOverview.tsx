// Platform > Overview: every workspace's money and activity summed, what needs attention, and the
// latest things platform admins did.

import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { platformApi, platformKeys, usePlatformOverview } from "../../api/platform";
import { ErrorBox } from "../../components/feedback";
import {
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  LinkButton,
  Notice,
  PageHeader,
  Spinner,
  Stat,
  StatRow,
} from "../../components/ui";
import { formatCount, formatInr, formatRelative } from "../../lib/format";
import { actionLabel, platformActor } from "./parts";

function RecentActivity() {
  const log = useQuery({ queryKey: [...platformKeys.audit, "recent"], queryFn: () => platformApi.audit({ limit: 8 }) });
  return (
    <Card>
      <CardHeader
        title="Recent platform activity"
        actions={
          <LinkButton to="/platform/audit" size="sm" variant="ghost">
            Full log
          </LinkButton>
        }
      />
      {log.isLoading ? (
        <Spinner />
      ) : log.error ? (
        <CardBody>
          <ErrorBox error={log.error} />
        </CardBody>
      ) : log.data?.length ? (
        <ul className="divide-y divide-rule">
          {log.data.map((entry) => (
            <li key={entry.id} className="px-5 py-3 text-sm">
              <div className="text-ink">
                <span className="font-medium">{platformActor(entry.actor, entry.admin_name)}</span>{" "}
                {actionLabel(entry.action).toLowerCase()}
                {entry.workspace_name && (
                  <>
                    {" · "}
                    <Link
                      to={`/platform/workspaces/${entry.workspace_id}`}
                      className="text-accent-strong hover:underline"
                    >
                      {entry.workspace_name}
                    </Link>
                  </>
                )}
              </div>
              <div className="mt-0.5 text-xs text-muted">
                {formatRelative(entry.created_at)}
                {entry.reason ? ` · ${entry.reason}` : ""}
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="Nothing yet">Changes made by platform admins appear here.</EmptyState>
      )}
    </Card>
  );
}

export function PlatformOverview() {
  const overview = usePlatformOverview();

  if (overview.isLoading) return <Spinner label="Loading the platform" />;
  if (overview.error || !overview.data) return <ErrorBox error={overview.error} />;
  const data = overview.data;
  const { controls, health } = data;
  const margin = Number(data.margin_30d_inr);
  const trouble = health.jobs_overdue + health.jobs_stuck + (health.database === "ok" ? 0 : 1);

  return (
    <>
      <PageHeader
        title="Platform"
        description="Every workspace at a glance. Money and calls cover the last 30 days."
        actions={<LinkButton to="/platform/workspaces">All workspaces</LinkButton>}
      />

      {(controls.calls_paused || controls.whatsapp_paused) && (
        <Notice tone="red" title="Paused across the platform" className="mb-6">
          {[controls.calls_paused && "Outbound calls", controls.whatsapp_paused && "WhatsApp sends"]
            .filter(Boolean)
            .join(" and ")}{" "}
          are paused for every workspace{controls.reason ? `: ${controls.reason}` : ""}.{" "}
          <Link to="/platform/controls" className="font-medium text-accent-strong hover:underline">
            Controls
          </Link>
        </Notice>
      )}
      {trouble > 0 && (
        <Notice tone="amber" title="The worker may need attention" className="mb-6">
          {health.jobs_overdue} job(s) overdue and {health.jobs_stuck} stuck.{" "}
          <Link to="/platform/controls" className="font-medium text-accent-strong hover:underline">
            See health
          </Link>
        </Notice>
      )}

      <StatRow className="mb-6">
        <Stat label="Workspaces" value={formatCount(data.workspaces)} hint={`${data.suspended} suspended`} />
        <Stat label="Credit held" value={formatInr(data.balance_inr)} hint="Prepaid, not yet used" />
        <Stat label="Charged" value={formatInr(data.spend_30d_inr)} hint="Credit used by calls and messages" />
        <Stat label="Cost to serve" value={formatInr(data.cost_30d_inr)} hint="Voice, WhatsApp and model costs" />
        <Stat label="Margin" value={formatInr(data.margin_30d_inr)} tone={margin < 0 ? "bad" : "default"} />
      </StatRow>
      <StatRow className="mb-8">
        <Stat label="Calls" value={formatCount(data.calls_30d)} />
        <Stat label="Contacts" value={formatCount(data.contacts)} hint="All workspaces" />
        <Stat label="Campaigns running" value={formatCount(health.runs_running)} />
        <Stat
          label="Failed jobs (24 h)"
          value={formatCount(health.jobs_failed_24h)}
          tone={health.jobs_failed_24h ? "warn" : "default"}
        />
      </StatRow>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader
            title="Low on credit"
            description="Active workspaces below the minimum the dialler needs: their campaigns pause until topped up."
          />
          {data.low_balance.length ? (
            <ul className="divide-y divide-rule">
              {data.low_balance.map((w) => (
                <li key={w.id} className="flex items-center justify-between gap-3 px-5 py-3 text-sm">
                  <Link to={`/platform/workspaces/${w.id}`} className="font-medium text-accent-strong hover:underline">
                    {w.name}
                  </Link>
                  <span className="text-ink tabular-nums">{formatInr(w.balance_inr)}</span>
                </li>
              ))}
            </ul>
          ) : (
            <EmptyState title="Every active workspace has credit" />
          )}
        </Card>
        <RecentActivity />
      </div>
    </>
  );
}
