import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, ListTodo } from "lucide-react";
import { Link, useSearchParams } from "react-router";
import { api } from "../api/endpoints";
import { useCounsellors, useMe } from "../api/growth";
import { isForbidden, keys, LIST_LIMITS, useCampaigns, useTasks } from "../api/queries";
import type { Task, TaskStatus } from "../api/types";
import { ErrorBox, useToast } from "../components/feedback";
import {
  Badge,
  Button,
  Card,
  CardBody,
  EmptyState,
  ListLimitNotice,
  Notice,
  PageHeader,
  Select,
  Spinner,
  StatusBadge,
  Tabs,
} from "../components/ui";
import { cn } from "../lib/cn";
import { actorName, formatDateTime, formatRelative, shortId } from "../lib/format";
import { useNow } from "../lib/hooks";
import { TASK_KINDS } from "../lib/labels";

type View = "todo" | Extract<TaskStatus, "done" | "cancelled">;

// "To do" holds both open tasks and those someone has taken, so a task stays in view until it is done.
const VIEWS: { key: View; label: string }[] = [
  { key: "todo", label: "To do" },
  { key: "done", label: "Done" },
  { key: "cancelled", label: "Cancelled" },
];

function TaskRow({
  task,
  campaignName,
  counsellorName,
  now,
}: {
  task: Task;
  campaignName: string | undefined;
  counsellorName: string | undefined;
  now: number;
}) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const act = useMutation({
    mutationFn: (action: "acknowledge" | "complete") => api.taskAction(task.id, action),
    onSuccess: (_, action) => {
      queryClient.invalidateQueries({ queryKey: keys.allTasks });
      toast(action === "acknowledge" ? "Task taken." : "Task done.");
    },
    onError: (error) => toast(error.message, "error"),
  });
  const due = new Date(task.due_at).getTime();
  const overdue = (task.status === "open" || task.status === "acknowledged") && due < now;

  return (
    <tr className={cn(overdue && "bg-error-soft/50")}>
      <td>
        <Badge tone={task.kind === "follow_up" ? "teal" : task.kind === "reply" ? "blue" : "gray"}>
          {TASK_KINDS[task.kind] ?? task.kind}
        </Badge>
      </td>
      <td className="max-w-md">
        <p className="text-ink">{task.reason}</p>
        <p className="mt-0.5 text-xs text-muted">
          {task.campaign_id ? (
            <Link to={`/campaigns/${task.campaign_id}`} className="hover:text-ink-2">
              {campaignName ?? "Campaign"}
            </Link>
          ) : (
            "No campaign"
          )}{" "}
          ·{" "}
          <Link to={`/people/${task.contact_id}`} className="hover:text-ink-2 hover:underline">
            contact {shortId(task.contact_id)}
          </Link>
        </p>
      </td>
      <td className={cn("whitespace-nowrap", overdue ? "font-medium text-error" : "text-ink-2")}>
        {formatRelative(task.due_at)}
        <div className="text-xs font-normal text-muted">{formatDateTime(task.due_at)}</div>
      </td>
      <td className="whitespace-nowrap text-xs text-muted">
        <div className="text-ink-2">{counsellorName ?? "Unassigned"}</div>
        {task.completed_at ? (
          <>
            Done {formatRelative(task.completed_at)}
            <div title={task.completed_by ?? undefined}>{actorName(task.completed_by)}</div>
          </>
        ) : task.acknowledged_at ? (
          <>
            Taken {formatRelative(task.acknowledged_at)}
            <div title={task.acknowledged_by ?? undefined}>{actorName(task.acknowledged_by)}</div>
          </>
        ) : (
          <StatusBadge status={task.status} />
        )}
      </td>
      <td className="text-right whitespace-nowrap">
        {task.status === "open" && (
          <Button
            size="sm"
            onClick={() => act.mutate("acknowledge")}
            loading={act.isPending && act.variables === "acknowledge"}
          >
            Take it
          </Button>
        )}
        {(task.status === "open" || task.status === "acknowledged") && (
          <Button
            size="sm"
            variant="primary"
            className="ml-2"
            icon={<Check className="size-3.5" />}
            onClick={() => act.mutate("complete")}
            loading={act.isPending && act.variables === "complete"}
          >
            Done
          </Button>
        )}
      </td>
    </tr>
  );
}

export function Tasks() {
  const [params, setParams] = useSearchParams();
  const view = VIEWS.find((v) => v.key === params.get("view"))?.key ?? "todo";
  const me = useMe();
  const counsellors = useCounsellors();
  // Whose tasks: a counsellor's own by default, once their key is linked to them.
  const who = params.get("who") ?? (me.data ? "mine" : "all");
  const ownerOf = (task: Task) => task.counsellor_id;
  const mine = me.data?.id;
  const todo = view === "todo";
  const open = useTasks("open", todo);
  const taken = useTasks("acknowledged", todo);
  const closed = useTasks(view === "cancelled" ? "cancelled" : "done", !todo);
  const parts = todo ? [open, taken] : [closed];
  const tasks = {
    isLoading: parts.some((p) => p.isLoading),
    error: parts.find((p) => p.error)?.error ?? null,
    data: parts.flatMap((p) => p.data ?? []),
  };
  const truncated = parts.some((p) => (p.data?.length ?? 0) >= LIST_LIMITS.tasks);
  const now = useNow();
  const campaigns = useCampaigns();
  const name = (id: string | null) => campaigns.data?.find((c) => c.id === id)?.name;
  const counsellorName = (id: string | null) => counsellors.data?.find((c) => c.id === id)?.name;
  const shown = tasks.data.filter((task) =>
    who === "all"
      ? true
      : who === "unassigned"
        ? ownerOf(task) === null
        : ownerOf(task) === (who === "mine" ? mine : who),
  );
  const sorted = shown.toSorted((a, b) =>
    todo
      ? a.due_at.localeCompare(b.due_at)
      : (b.completed_at ?? b.created_at).localeCompare(a.completed_at ?? a.created_at),
  );

  return (
    <>
      <PageHeader
        title="Tasks"
        description="Work for counsellors: hot leads to call back within minutes, questions the agent could not answer, and WhatsApp replies. A family's tasks go to their counsellor."
        actions={
          <Select
            aria-label="Whose tasks"
            value={who}
            className="w-52 py-1.5"
            onChange={(e) =>
              setParams(
                (current) => {
                  current.set("who", e.target.value);
                  return current;
                },
                { replace: true },
              )
            }
          >
            <option value="all">Everyone's tasks</option>
            {me.data ? <option value="mine">My tasks</option> : null}
            <option value="unassigned">Unassigned</option>
            {counsellors.data
              ?.filter((c) => c.active && c.id !== mine)
              .map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
          </Select>
        }
      />
      <Tabs
        label="Task views"
        tabs={VIEWS}
        value={view}
        onChange={(key) =>
          setParams(
            (current) => {
              current.set("view", key);
              return current;
            },
            { replace: true },
          )
        }
      >
        {isForbidden(tasks.error) ? (
          <Notice tone="amber" title="Not available for your role">
            Tasks need the counsellor, campaign manager, admin or owner role.
          </Notice>
        ) : (
          <>
            {truncated && (
              <ListLimitNotice shown={LIST_LIMITS.tasks} limit={LIST_LIMITS.tasks} what="tasks of a status" />
            )}
            <Card>
              {tasks.isLoading ? (
                <Spinner />
              ) : tasks.error ? (
                <CardBody>
                  <ErrorBox error={tasks.error} />
                </CardBody>
              ) : sorted.length ? (
                <div className="overflow-x-auto">
                  <table className="table">
                    <thead>
                      <tr>
                        <th>Kind</th>
                        <th>What to do</th>
                        <th>Due</th>
                        <th>Who</th>
                        <th>
                          <span className="sr-only">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {sorted.map((task) => (
                        <TaskRow
                          key={task.id}
                          task={task}
                          campaignName={name(task.campaign_id)}
                          counsellorName={counsellorName(task.counsellor_id)}
                          now={now}
                        />
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <EmptyState icon={<ListTodo className="size-8" />} title={todo ? "Nothing to do" : `No ${view} tasks`}>
                  {todo ? "Tasks appear when a call ends with a hot lead, or a parent replies on WhatsApp." : undefined}
                </EmptyState>
              )}
            </Card>
          </>
        )}
      </Tabs>
    </>
  );
}
