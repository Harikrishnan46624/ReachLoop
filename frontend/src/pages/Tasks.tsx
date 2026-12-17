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
  Tabs,
  type Tone,
} from "../components/ui";
import { cn } from "../lib/cn";
import { actorName, formatDateTime, formatRelative, humanize, shortId } from "../lib/format";
import { useNow } from "../lib/hooks";
import { TASK_KIND_HELP, TASK_KINDS } from "../lib/labels";

type View = "todo" | Extract<TaskStatus, "done" | "cancelled">;

// "To do" holds both open tasks and those someone has taken, so a task stays in view until it is done.
const VIEWS: { key: View; label: string }[] = [
  { key: "todo", label: "To do" },
  { key: "done", label: "Done" },
  { key: "cancelled", label: "Cancelled" },
];

const KIND_TONES: Record<string, Tone> = {
  follow_up: "teal",
  reply: "blue",
  question: "amber",
  review: "violet",
};

/** "Due in 56 min" or "Overdue by 3 h". */
function dueText(dueAt: string, now: number): string {
  const relative = formatRelative(dueAt, now);
  if (relative === "now" || relative === "just now") return "Due now";
  return relative.endsWith(" ago") ? `Overdue by ${relative.slice(0, -" ago".length)}` : `Due ${relative}`;
}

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
      toast(action === "acknowledge" ? "It's yours. Others can see you are handling it." : "Marked done.");
    },
    onError: (error) => toast(error.message, "error"),
  });
  const active = task.status === "open" || task.status === "acknowledged";
  const overdue = active && new Date(task.due_at).getTime() < now;
  const person = task.contact_name || task.contact_phone_masked || `Contact ${shortId(task.contact_id)}`;

  return (
    <tr>
      <td className={cn("max-w-md", overdue && "shadow-[inset_2px_0_0_var(--color-error)]")}>
        <Badge tone={KIND_TONES[task.kind] ?? "gray"}>{TASK_KINDS[task.kind] ?? humanize(task.kind)}</Badge>
        <p className="mt-1.5 font-medium text-ink">{task.reason}</p>
        {active && TASK_KIND_HELP[task.kind] && (
          <p className="mt-0.5 text-xs text-muted">{TASK_KIND_HELP[task.kind]}</p>
        )}
      </td>
      <td>
        <Link to={`/people/${task.contact_id}`} className="font-medium text-ink hover:underline">
          {person}
        </Link>
        {task.contact_name && task.contact_phone_masked && (
          <div className="text-xs text-muted">{task.contact_phone_masked}</div>
        )}
        <div className="mt-0.5 text-xs text-muted">
          {task.campaign_id ? (
            <Link to={`/campaigns/${task.campaign_id}`} className="hover:text-ink-2 hover:underline">
              {campaignName ?? "Campaign"}
            </Link>
          ) : (
            "No campaign"
          )}
        </div>
      </td>
      <td className={cn("whitespace-nowrap", overdue ? "font-medium text-error" : "text-ink-2")}>
        {active ? dueText(task.due_at, now) : "Was due"}
        <div className="text-xs font-normal text-muted">{formatDateTime(task.due_at)}</div>
      </td>
      <td className="whitespace-nowrap text-xs text-muted">
        {counsellorName && <div className="text-ink-2">Assigned to {counsellorName}</div>}
        {task.completed_at ? (
          <>
            <span className="text-ink-2">Done by </span>
            <span title={task.completed_by ?? undefined} className="text-ink-2">
              {actorName(task.completed_by)}
            </span>
            <div>{formatRelative(task.completed_at, now)}</div>
          </>
        ) : task.status === "cancelled" ? (
          "Cancelled"
        ) : task.acknowledged_at ? (
          <>
            <span className="text-ink-2">Being handled by </span>
            <span title={task.acknowledged_by ?? undefined} className="text-ink-2">
              {actorName(task.acknowledged_by)}
            </span>
            <div>since {formatRelative(task.acknowledged_at, now)}</div>
          </>
        ) : (
          <span className="text-ink-2">Nobody yet</span>
        )}
      </td>
      <td className="text-right whitespace-nowrap">
        {task.status === "open" && (
          <Button
            size="sm"
            variant="ghost"
            title="Mark this task as yours so no one else does it twice"
            onClick={() => act.mutate("acknowledge")}
            loading={act.isPending && act.variables === "acknowledge"}
          >
            I'll handle it
          </Button>
        )}
        {active && (
          <Button
            size="sm"
            className="ml-2"
            title="You have finished this task: take it off the list"
            icon={<Check className="size-3.5" />}
            onClick={() => act.mutate("complete")}
            loading={act.isPending && act.variables === "complete"}
          >
            Mark done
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
        description="People who need a counsellor, most urgent first. Press “I'll handle it” so no one else does the same task, then “Mark done” when you have finished. A family's tasks go to their counsellor."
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
                        <th>What to do</th>
                        <th>Who it is about</th>
                        <th>When</th>
                        <th>Who is on it</th>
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
                  {todo
                    ? "A task appears here when someone on a call is interested, the agent cannot answer a question, or a person on WhatsApp needs a counsellor."
                    : undefined}
                </EmptyState>
              )}
            </Card>
          </>
        )}
      </Tabs>
    </>
  );
}
