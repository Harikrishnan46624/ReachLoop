import { useState } from "react";
import { useCampaignVersion } from "../../api/queries";
import type { CampaignDetail, CampaignRun } from "../../api/types";
import { ErrorBox } from "../../components/feedback";
import { Button, Card, CardBody, CardHeader, Dialog, EmptyState, Spinner, StatusBadge } from "../../components/ui";
import { actorName, formatDateTime, humanize } from "../../lib/format";

function VersionDialog({
  campaignId,
  version,
  onClose,
}: {
  campaignId: string;
  version: number | null;
  onClose: () => void;
}) {
  const query = useCampaignVersion(campaignId, version);
  return (
    <Dialog
      open={version !== null}
      onClose={onClose}
      title={`Version ${version}`}
      wide
      footer={<Button onClick={onClose}>Close</Button>}
    >
      {query.isLoading ? (
        <Spinner />
      ) : query.error ? (
        <ErrorBox error={query.error} />
      ) : query.data ? (
        <div className="space-y-3">
          <dl className="grid grid-cols-[8rem_1fr] gap-y-1 text-sm">
            <dt className="text-slate-500">Published</dt>
            <dd>{formatDateTime(query.data.published_at)}</dd>
            <dt className="text-slate-500">By</dt>
            <dd title={query.data.published_by}>{actorName(query.data.published_by)}</dd>
            <dt className="text-slate-500">Template</dt>
            <dd>
              {humanize(query.data.template_key)} v{query.data.template_version}
            </dd>
            <dt className="text-slate-500">SHA-256</dt>
            <dd className="font-mono text-xs break-all">{query.data.spec_sha256}</dd>
          </dl>
          <pre className="max-h-96 overflow-auto rounded-md bg-slate-900 p-4 text-xs text-slate-100">
            {JSON.stringify(query.data.spec, null, 2)}
          </pre>
        </div>
      ) : null}
    </Dialog>
  );
}

export function CampaignHistory({
  campaign,
  runs,
  runsError,
}: {
  campaign: CampaignDetail;
  runs: CampaignRun[] | undefined;
  runsError: unknown;
}) {
  const [viewing, setViewing] = useState<number | null>(null);
  const versions = Array.from({ length: campaign.current_version ?? 0 }, (_, i) => (campaign.current_version ?? 0) - i);

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_18rem]">
      <Card>
        <CardHeader title="Runs" description="Each period of calling, from start to stop." />
        {runsError ? (
          <CardBody>
            <ErrorBox error={runsError} />
          </CardBody>
        ) : !runs ? (
          <Spinner />
        ) : runs.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Status</th>
                  <th>Started</th>
                  <th>By</th>
                  <th>Paused</th>
                  <th>Ended</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.id}>
                    <td>
                      <StatusBadge status={run.status} />
                    </td>
                    <td>{formatDateTime(run.started_at)}</td>
                    <td className="text-slate-600" title={run.started_by}>
                      {actorName(run.started_by)}
                    </td>
                    <td className="text-slate-600">
                      {run.paused_at ? (
                        <>
                          {formatDateTime(run.paused_at)}
                          {run.pause_reason && (
                            <div className="text-xs text-slate-500">{humanize(run.pause_reason)}</div>
                          )}
                        </>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td>{formatDateTime(run.completed_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No runs yet">Calling has not started for this campaign.</EmptyState>
        )}
      </Card>

      <Card className="self-start">
        <CardHeader title="Published versions" />
        {versions.length ? (
          <ul className="divide-y divide-slate-100">
            {versions.map((v) => (
              <li key={v} className="flex items-center justify-between px-5 py-2.5 text-sm">
                <span>
                  Version {v}
                  {v === campaign.current_version && <span className="ml-2 text-xs text-emerald-700">live</span>}
                </span>
                <Button size="sm" variant="ghost" onClick={() => setViewing(v)}>
                  View
                </Button>
              </li>
            ))}
          </ul>
        ) : (
          <CardBody>
            <p className="text-sm text-slate-500">Nothing published yet.</p>
          </CardBody>
        )}
      </Card>
      <VersionDialog campaignId={campaign.id} version={viewing} onClose={() => setViewing(null)} />
    </div>
  );
}
