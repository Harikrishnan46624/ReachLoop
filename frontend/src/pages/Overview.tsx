import { CheckCircle2, Circle, Megaphone, Plus } from "lucide-react";
import { Link } from "react-router";
import {
  useCallerIds,
  useCampaigns,
  useCredits,
  useKnowledgeSets,
  usePlatformCallerId,
  useReviewQueue,
  useTasks,
  useVisitSlots,
  useWhatsappTemplates,
  useWorkspace,
} from "../api/queries";
import { ErrorBox } from "../components/feedback";
import {
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  LinkButton,
  PageHeader,
  Spinner,
  Stat,
  StatusBadge,
} from "../components/ui";
import { formatCount, formatDateTime, formatInr, formatRelative } from "../lib/format";
import { useNow } from "../lib/hooks";

function Check({ done, label, detail, to }: { done: boolean; label: string; detail: string; to: string }) {
  return (
    <li className="flex items-start gap-3 py-2.5">
      {done ? (
        <CheckCircle2 className="mt-0.5 size-5 shrink-0 text-emerald-600" aria-label="Done" />
      ) : (
        <Circle className="mt-0.5 size-5 shrink-0 text-slate-300" aria-label="To do" />
      )}
      <div className="min-w-0 flex-1">
        <div className={done ? "text-sm text-slate-500" : "text-sm font-medium text-slate-900"}>{label}</div>
        <div className="text-xs text-slate-500">{detail}</div>
      </div>
      {!done && (
        <Link to={to} className="text-sm font-medium text-brand-700 hover:text-brand-800">
          Set up
        </Link>
      )}
    </li>
  );
}

export function Overview() {
  const workspace = useWorkspace();
  const campaigns = useCampaigns();
  const credits = useCredits();
  const callerIds = useCallerIds();
  const platformCaller = usePlatformCallerId();
  const knowledge = useKnowledgeSets();
  const templates = useWhatsappTemplates();
  const review = useReviewQueue();
  const tasks = useTasks("open");
  const slots = useVisitSlots();
  const now = useNow();

  if (workspace.isLoading) return <Spinner />;
  if (workspace.error) return <ErrorBox error={workspace.error} />;

  const readyCallers = (callerIds.data ?? []).filter((c) => c.status === "active" && c.declaration_ref);
  const platformReady = Boolean(
    platformCaller.data?.number_e164 &&
    platformCaller.data.declared &&
    (platformCaller.data.series || platformCaller.data.any_series),
  );
  const approvedKnowledge = (knowledge.data ?? []).filter((k) => k.status === "approved");
  const approvedTemplates = (templates.data ?? []).filter((t) => t.status === "approved");
  const balance = Number(credits.data?.balance_inr ?? 0);
  const overdue = (tasks.data ?? []).filter((t) => new Date(t.due_at).getTime() < now).length;
  const live = (campaigns.data ?? []).filter((c) => c.status === "running" || c.status === "paused");
  const upcoming = (slots.data ?? [])
    .filter((s) => s.status === "open" && new Date(s.starts_at).getTime() > now)
    .slice(0, 5);

  const checks = [
    {
      done: Boolean(workspace.data?.a2p_declaration_ref),
      label: "Record the A2P declaration",
      detail: "The operator's reference for your registration as a sender of calls.",
      to: "/settings?tab=compliance",
    },
    {
      done: readyCallers.length > 0 || platformReady,
      label: "Choose a calling number",
      detail: platformReady
        ? "Campaigns call from ReachLoop's number unless you register and attach your own."
        : "Register your own caller ID: 140-series for promotional campaigns, 1600-series for service campaigns.",
      to: "/settings?tab=compliance",
    },
    {
      done: approvedKnowledge.length > 0,
      label: "Approve a knowledge set",
      detail: "Upload fee sheets and brochures; the agent answers only from approved facts.",
      to: "/knowledge",
    },
    {
      done: approvedTemplates.length > 0,
      label: "Get WhatsApp templates approved",
      detail: "Each follow-up message needs a template approved by WhatsApp.",
      to: "/settings?tab=whatsapp",
    },
    {
      done: balance > 0,
      label: "Add calling credit",
      detail: "Calls are paid from a prepaid balance.",
      to: "/settings?tab=credits",
    },
  ];
  const remaining = checks.filter((c) => !c.done).length;

  return (
    <>
      <PageHeader
        title={workspace.data?.name}
        description="What needs attention across your campaigns today."
        actions={
          <LinkButton to="/campaigns?new=1" variant="primary" icon={<Plus className="size-4" />}>
            New campaign
          </LinkButton>
        }
      />

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat
          label="Calling now"
          value={formatCount(live.filter((c) => c.status === "running").length)}
          hint={`${live.length} live campaign${live.length === 1 ? "" : "s"}`}
        />
        <Stat
          label="Waiting for review"
          value={review.error ? "—" : formatCount(review.data?.length ?? 0)}
          hint={
            <Link to="/review" className="hover:underline">
              Follow-ups wait until reviewed
            </Link>
          }
          tone={review.data?.length ? "warn" : "default"}
        />
        <Stat
          label="Open tasks"
          value={tasks.error ? "—" : formatCount(tasks.data?.length ?? 0)}
          hint={overdue ? `${overdue} overdue` : "None overdue"}
          tone={overdue ? "bad" : "default"}
        />
        <Stat
          label="Credit balance"
          value={credits.data ? formatInr(credits.data.balance_inr) : "—"}
          hint={credits.data ? `${formatInr(credits.data.voice_rate_inr_per_minute)} per minute` : undefined}
          tone={credits.data && balance <= 0 ? "bad" : "default"}
        />
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Card>
            <CardHeader
              title="Campaigns"
              actions={
                <Link to="/campaigns" className="text-sm font-medium text-brand-700 hover:text-brand-800">
                  All campaigns
                </Link>
              }
            />
            {campaigns.isLoading ? (
              <Spinner />
            ) : campaigns.error ? (
              <CardBody>
                <ErrorBox error={campaigns.error} />
              </CardBody>
            ) : campaigns.data?.length ? (
              <div className="overflow-x-auto">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Status</th>
                      <th>Version</th>
                      <th>Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {campaigns.data.slice(0, 6).map((c) => (
                      <tr key={c.id} className="hover:bg-slate-50">
                        <td>
                          <Link to={`/campaigns/${c.id}`} className="font-medium text-slate-900 hover:text-brand-700">
                            {c.name}
                          </Link>
                        </td>
                        <td>
                          <StatusBadge status={c.status} />
                        </td>
                        <td className="text-slate-600">{c.current_version ? `v${c.current_version}` : "Draft"}</td>
                        <td className="text-slate-500">{formatRelative(c.updated_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                icon={<Megaphone className="size-8" />}
                title="No campaigns yet"
                action={
                  <LinkButton to="/campaigns?new=1" variant="primary">
                    Create your first campaign
                  </LinkButton>
                }
              >
                A campaign holds a contact list, what the agent says, and the follow-ups after each call.
              </EmptyState>
            )}
          </Card>

          <Card>
            <CardHeader
              title="Upcoming campus visits"
              actions={
                <Link to="/visits" className="text-sm font-medium text-brand-700 hover:text-brand-800">
                  Manage slots
                </Link>
              }
            />
            {slots.isLoading ? (
              <Spinner />
            ) : upcoming.length ? (
              <ul className="divide-y divide-slate-100">
                {upcoming.map((slot) => (
                  <li key={slot.id} className="flex items-center justify-between px-5 py-3 text-sm">
                    <div>
                      <div className="font-medium text-slate-900">{slot.label}</div>
                      <div className="text-slate-500">{formatDateTime(slot.starts_at)}</div>
                    </div>
                    <div className="text-right tabular-nums">
                      <div className="font-medium">
                        {slot.booked} / {slot.capacity}
                      </div>
                      <div className="text-xs text-slate-500">booked</div>
                    </div>
                  </li>
                ))}
              </ul>
            ) : (
              <EmptyState title="No open slots ahead">
                The agent can only book visits into open slots. Add some before calling starts.
              </EmptyState>
            )}
          </Card>
        </div>

        <Card className="self-start">
          <CardHeader
            title="Ready to call"
            description={
              remaining
                ? `${remaining} step${remaining === 1 ? "" : "s"} left before the first call`
                : "The workspace is set up."
            }
          />
          <CardBody className="py-1">
            <ul className="divide-y divide-slate-100">
              {checks.map((check) => (
                <Check key={check.label} {...check} />
              ))}
            </ul>
          </CardBody>
        </Card>
      </div>
    </>
  );
}
