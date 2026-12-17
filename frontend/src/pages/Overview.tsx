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
  StatRow,
  StatusBadge,
} from "../components/ui";
import { formatCount, formatDateTime, formatInr, formatRelative } from "../lib/format";
import { useNow } from "../lib/hooks";

function Check({ done, label, detail, to }: { done: boolean; label: string; detail: string; to: string }) {
  return (
    <li className="grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-3 py-3">
      {done ? (
        <CheckCircle2 className="mt-px size-5 text-success" aria-label="Done" />
      ) : (
        <Circle className="mt-px size-5 text-edge" aria-label="To do" />
      )}
      <div>
        <div className={done ? "text-sm text-ink-2" : "text-sm font-semibold text-ink"}>{label}</div>
        <p className="mt-0.5 text-xs leading-relaxed text-muted">{detail}</p>
        {!done && (
          <LinkButton to={to} size="sm" className="mt-2.5">
            Set up
          </LinkButton>
        )}
      </div>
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

      <StatRow>
        <Stat
          label="Calling now"
          value={formatCount(live.filter((c) => c.status === "running").length)}
          hint={`${live.length} live campaign${live.length === 1 ? "" : "s"}`}
        />
        <Stat
          label="Waiting for review"
          value={review.error ? "Not loaded" : formatCount(review.data?.length ?? 0)}
          hint={
            <Link to="/review" className="hover:underline">
              Follow-ups wait until reviewed
            </Link>
          }
          tone={review.data?.length ? "warn" : "default"}
        />
        <Stat
          label="Open tasks"
          value={tasks.error ? "Not loaded" : formatCount(tasks.data?.length ?? 0)}
          hint={overdue ? `${overdue} overdue` : "None overdue"}
          tone={overdue ? "bad" : "default"}
        />
        <Stat
          label="Credit balance"
          value={credits.data ? formatInr(credits.data.balance_inr) : "Not loaded"}
          hint={credits.data ? `${formatInr(credits.data.voice_rate_inr_per_minute)} per minute` : undefined}
          tone={credits.data && balance <= 0 ? "bad" : "default"}
        />
      </StatRow>

      <div className="mt-8 grid items-start gap-8 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="min-w-0 space-y-8">
          <Card>
            <CardHeader
              title="Campaigns"
              actions={
                <Link to="/campaigns" className="text-sm font-medium text-accent hover:text-accent-strong">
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
                      <tr key={c.id} className="hover:bg-paper-2">
                        <td>
                          <Link to={`/campaigns/${c.id}`} className="font-medium text-ink hover:text-accent">
                            {c.name}
                          </Link>
                        </td>
                        <td>
                          <StatusBadge status={c.status} />
                        </td>
                        <td className="text-ink-2">{c.current_version ? `v${c.current_version}` : "Draft"}</td>
                        <td className="text-muted">{formatRelative(c.updated_at)}</td>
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
                <Link to="/visits" className="text-sm font-medium text-accent hover:text-accent-strong">
                  Manage slots
                </Link>
              }
            />
            {slots.isLoading ? (
              <Spinner />
            ) : upcoming.length ? (
              <div className="overflow-x-auto">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Visit</th>
                      <th>When</th>
                      <th className="text-right">Booked</th>
                    </tr>
                  </thead>
                  <tbody>
                    {upcoming.map((slot) => (
                      <tr key={slot.id}>
                        <td className="font-medium text-ink">{slot.label}</td>
                        <td className="whitespace-nowrap text-ink-2">{formatDateTime(slot.starts_at)}</td>
                        <td className="text-right whitespace-nowrap">
                          <span className="font-medium text-ink">{slot.booked}</span>
                          <span className="text-muted"> of {slot.capacity}</span>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState title="No open slots ahead">
                The agent can only book visits into open slots. Add some before calling starts.
              </EmptyState>
            )}
          </Card>
        </div>

        <section aria-labelledby="ready-heading" className="rounded-card bg-paper-2 px-5 py-4 lg:sticky lg:top-8">
          <div className="flex items-baseline justify-between gap-3">
            <h2 id="ready-heading" className="text-[15px] font-semibold text-ink">
              Ready to call
            </h2>
            <span className="text-sm text-muted tabular-nums">
              {checks.length - remaining} of {checks.length}
            </span>
          </div>
          <p className="mt-0.5 text-sm text-ink-2">
            {remaining
              ? `${remaining} step${remaining === 1 ? "" : "s"} left before the first call`
              : "The workspace is set up."}
          </p>
          <div className="mt-3 flex h-1 gap-1" aria-hidden>
            {checks.map((check) => (
              <span
                key={check.label}
                className={check.done ? "flex-1 rounded-full bg-success" : "flex-1 rounded-full bg-rule"}
              />
            ))}
          </div>
          {remaining ? (
            <ul className="mt-2 divide-y divide-rule">
              {checks.map((check) => (
                <Check key={check.label} {...check} />
              ))}
            </ul>
          ) : (
            <details className="group mt-3">
              <summary className="cursor-pointer text-sm font-medium text-accent hover:text-accent-strong">
                Show the checks
              </summary>
              <ul className="mt-1 divide-y divide-rule">
                {checks.map((check) => (
                  <Check key={check.label} {...check} />
                ))}
              </ul>
            </details>
          )}
        </section>
      </div>
    </>
  );
}
