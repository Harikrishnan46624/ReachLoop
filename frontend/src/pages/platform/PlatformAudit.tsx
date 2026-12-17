// Platform > Platform log: everything platform admins did, newest first, across workspaces. It is
// append-only: nobody, the platform included, can change or remove an entry.

import { useInfiniteQuery } from "@tanstack/react-query";
import { ScrollText } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { platformApi, platformKeys, usePlatformWorkspaces } from "../../api/platform";
import { ErrorBox } from "../../components/feedback";
import { Button, Card, CardBody, EmptyState, Field, PageHeader, Select, Spinner } from "../../components/ui";
import { formatDateTime } from "../../lib/format";
import { actionLabel, platformActor } from "./parts";

const PAGE = 100;

function show(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function details(data: Record<string, unknown>): string {
  return Object.entries(data)
    .filter(([key]) => key !== "operator")
    .map(([key, value]) => `${key.replace(/_/g, " ")}: ${show(value)}`)
    .join(" · ");
}

export function PlatformAudit() {
  const workspaces = usePlatformWorkspaces();
  const [workspaceId, setWorkspaceId] = useState("");
  const log = useInfiniteQuery({
    queryKey: [...platformKeys.audit, workspaceId || "all"],
    queryFn: ({ pageParam }) =>
      platformApi.audit({ workspace_id: workspaceId || undefined, before: pageParam ?? undefined, limit: PAGE }),
    initialPageParam: null as number | null,
    getNextPageParam: (last) => (last.length === PAGE ? last[last.length - 1]!.id : null),
  });
  const entries = log.data?.pages.flat() ?? [];

  return (
    <>
      <PageHeader
        title="Platform log"
        description="Everything platform admins did, newest first. Actions inside a workspace are also in that workspace's own log."
      />
      <Card>
        <div className="border-b border-rule px-5 py-3.5">
          <Field label="Workspace" htmlFor="log-workspace" className="max-w-xs">
            <Select id="log-workspace" value={workspaceId} onChange={(e) => setWorkspaceId(e.target.value)}>
              <option value="">All workspaces and platform actions</option>
              {(workspaces.data ?? []).map((w) => (
                <option key={w.id} value={w.id}>
                  {w.name}
                </option>
              ))}
            </Select>
          </Field>
        </div>
        {log.isLoading ? (
          <Spinner />
        ) : log.error ? (
          <CardBody>
            <ErrorBox error={log.error} />
          </CardBody>
        ) : entries.length ? (
          <>
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th>When</th>
                    <th>Who</th>
                    <th>What</th>
                    <th>Workspace</th>
                    <th>Reason and details</th>
                  </tr>
                </thead>
                <tbody>
                  {entries.map((entry) => (
                    <tr key={entry.id}>
                      <td className="whitespace-nowrap text-muted">{formatDateTime(entry.created_at)}</td>
                      <td>
                        {platformActor(entry.actor, entry.admin_name)}
                        {entry.ip && <div className="font-mono text-xs text-muted">{entry.ip}</div>}
                      </td>
                      <td>{actionLabel(entry.action)}</td>
                      <td>
                        {entry.workspace_id ? (
                          <Link
                            to={`/platform/workspaces/${entry.workspace_id}`}
                            className="text-accent-strong hover:underline"
                          >
                            {entry.workspace_name ?? "Workspace"}
                          </Link>
                        ) : (
                          <span className="text-muted">Platform</span>
                        )}
                      </td>
                      <td className="max-w-[48ch] text-ink-2">
                        {entry.reason && <div className="text-ink">{entry.reason}</div>}
                        <div className="text-xs text-muted">{details(entry.data)}</div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {log.hasNextPage && (
              <CardBody className="border-t border-rule">
                <Button onClick={() => void log.fetchNextPage()} loading={log.isFetchingNextPage}>
                  Show older entries
                </Button>
              </CardBody>
            )}
          </>
        ) : (
          <EmptyState icon={<ScrollText />} title="Nothing recorded yet" />
        )}
      </Card>
    </>
  );
}
