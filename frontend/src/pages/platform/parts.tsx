// Pieces several platform screens share: the platform-wide switches, the health figures, and the
// dialog that opens a workspace as its owner for a limited time.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Activity, MessageCircle, PhoneCall, ShieldAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { platformApi, platformKeys, type Controls, type Health, type Tracing } from "../../api/platform";
import type { UUID } from "../../api/types";
import { useSession } from "../../auth/session";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  ConfirmDialog,
  Dialog,
  Field,
  Notice,
  Select,
  Stat,
  StatRow,
  Textarea,
} from "../../components/ui";
import { actorName, formatCount, formatDateTime, humanize } from "../../lib/format";

export const MIN_REASON = 10;

/** Refresh every platform screen after a change. */
export function useRefreshPlatform() {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: platformKeys.all });
}

/** "workspace_suspended" or "platform.workspace_suspended" in words. */
export function actionLabel(action: string): string {
  return humanize(action.replace(/^platform\./, "").replace(/[._]/g, " "));
}

/** A platform or workspace log actor in words. */
export function platformActor(ref: string, adminName?: string | null): string {
  if (adminName) return adminName;
  if (ref === "system:operator-cli") return "Command line";
  return actorName(ref);
}

// --- Language-model tracing --------------------------------------------------------------------

/** Why traces are or are not being sent, in words. */
function tracingText(tracing: Tracing): string {
  if (!tracing.enabled_in_env)
    return "Off in the servers' settings (REACHLOOP_LANGFUSE_ENABLED=false). Change it there.";
  if (!tracing.configured) return "Not set up: the servers have no Langfuse address and keys.";
  if (!tracing.switch_on) return "Switched off here. Calls and chats run as usual; nothing goes to Langfuse.";
  const what = tracing.capture_content
    ? "every model request, with its prompt and reply."
    : "every model request's model, tokens, cost, time and errors. Never what people said.";
  return `Sending to ${tracing.host ?? "Langfuse"}: ${what}`;
}

export function TracingPanel({ tracing }: { tracing: Tracing }) {
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const change = useMutation({
    mutationFn: (enabled: boolean) => platformApi.setTracing(enabled),
    onSuccess: (_, enabled) => {
      void refresh();
      toast(enabled ? "Tracing switched on." : "Tracing switched off.");
    },
  });
  const allowed = tracing.enabled_in_env && tracing.configured;

  return (
    <Card>
      <CardHeader
        title="Language-model tracing"
        description="Traces of the AI's work in Langfuse, for debugging prompts and watching model cost. The worker follows a change within half a minute; no restart."
      />
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <div className="flex min-w-0 items-start gap-3">
          <span className="mt-0.5 text-muted [&>svg]:size-5" aria-hidden>
            <Activity />
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-sm font-medium text-ink">
              Langfuse
              {tracing.active ? (
                <Badge tone="green">On</Badge>
              ) : allowed ? (
                <Badge tone="amber">Off</Badge>
              ) : (
                <Badge tone="gray">Not available</Badge>
              )}
            </div>
            <p className="mt-0.5 text-sm text-muted">{tracingText(tracing)}</p>
          </div>
        </div>
        {allowed &&
          (tracing.switch_on ? (
            <Button onClick={() => change.mutate(false)} loading={change.isPending}>
              Switch off
            </Button>
          ) : (
            <Button variant="primary" onClick={() => change.mutate(true)} loading={change.isPending}>
              Switch on
            </Button>
          ))}
      </div>
      {change.error ? (
        <CardBody>
          <ErrorBox error={change.error} />
        </CardBody>
      ) : null}
    </Card>
  );
}

// --- Platform-wide switches ---------------------------------------------------------------------

type Switch = "calls" | "whatsapp";

const SWITCHES: Record<Switch, { label: string; pausedText: string; liveText: string; field: keyof Controls }> = {
  calls: {
    label: "Outbound calls",
    pausedText: "No campaign starts a call and test calls are refused. Calls already ringing finish.",
    liveText: "Campaigns dial as scheduled.",
    field: "calls_paused",
  },
  whatsapp: {
    label: "WhatsApp sends",
    pausedText: "Nothing is sent: follow-ups, replies and the assistant wait and go out after you resume.",
    liveText: "Follow-ups and replies go out as scheduled.",
    field: "whatsapp_paused",
  },
};

export function ControlsPanel({ controls }: { controls: Controls }) {
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const [pausing, setPausing] = useState<Switch | null>(null);
  const [reason, setReason] = useState("");

  const change = useMutation({
    mutationFn: (next: { calls_paused: boolean; whatsapp_paused: boolean; reason?: string | null }) =>
      platformApi.setControls(next),
    onSuccess: (_, next) => {
      void refresh();
      setPausing(null);
      setReason("");
      toast(next.calls_paused || next.whatsapp_paused ? "Paused across the platform." : "Resumed across the platform.");
    },
  });

  function set(which: Switch, paused: boolean, why?: string) {
    change.mutate({
      calls_paused: which === "calls" ? paused : controls.calls_paused,
      whatsapp_paused: which === "whatsapp" ? paused : controls.whatsapp_paused,
      reason: why ?? controls.reason,
    });
  }

  return (
    <Card>
      <CardHeader
        title="Platform-wide switches"
        description="Stop every workspace at once, for an outage, a carrier or Meta problem, or a compliance stop."
      />
      <ul className="divide-y divide-rule">
        {(Object.keys(SWITCHES) as Switch[]).map((which) => {
          const info = SWITCHES[which];
          const paused = Boolean(controls[info.field]);
          return (
            <li key={which} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
              <div className="flex min-w-0 items-start gap-3">
                <span className="mt-0.5 text-muted [&>svg]:size-5" aria-hidden>
                  {which === "calls" ? <PhoneCall /> : <MessageCircle />}
                </span>
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-sm font-medium text-ink">
                    {info.label}
                    {paused ? <Badge tone="red">Paused</Badge> : <Badge tone="green">Running</Badge>}
                  </div>
                  <p className="mt-0.5 text-sm text-muted">{paused ? info.pausedText : info.liveText}</p>
                </div>
              </div>
              {paused ? (
                <Button onClick={() => set(which, false)} loading={change.isPending}>
                  Resume
                </Button>
              ) : (
                <Button variant="danger" onClick={() => setPausing(which)}>
                  Pause everywhere
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {(controls.calls_paused || controls.whatsapp_paused) && controls.reason && (
        <CardBody className="border-t border-rule text-sm text-ink-2">
          Paused because: <span className="text-ink">{controls.reason}</span>
          <span className="text-muted">
            {" "}
            · {platformActor(controls.updated_by ?? "")} · {formatDateTime(controls.updated_at)}
          </span>
        </CardBody>
      )}
      {change.error && !pausing ? (
        <CardBody>
          <ErrorBox error={change.error} />
        </CardBody>
      ) : null}
      <ConfirmDialog
        open={pausing !== null}
        danger
        title={pausing ? `Pause ${SWITCHES[pausing].label.toLowerCase()} for every workspace?` : ""}
        confirmLabel="Pause everywhere"
        loading={change.isPending}
        onCancel={() => {
          setPausing(null);
          change.reset();
        }}
        onConfirm={() => {
          if (pausing && reason.trim().length >= MIN_REASON) set(pausing, true, reason.trim());
        }}
      >
        <p>{pausing ? SWITCHES[pausing].pausedText : ""} It stays paused until an admin resumes it.</p>
        <Field
          label="Why"
          htmlFor="pause-reason"
          className="mt-4"
          hint="Shown to the other platform admins and kept in the platform log."
          error={reason && reason.trim().length < MIN_REASON ? `At least ${MIN_REASON} characters.` : undefined}
        >
          <Textarea id="pause-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} />
        </Field>
        {change.error ? <ErrorBox error={change.error} className="mt-4" /> : null}
      </ConfirmDialog>
    </Card>
  );
}

// --- Health -------------------------------------------------------------------------------------

export function HealthPanel({ health }: { health: Health }) {
  const warn = (value: number) => (value > 0 ? "warn" : "default");
  const bad = (value: number) => (value > 0 ? "bad" : "default");
  return (
    <div className="space-y-4">
      <StatRow>
        <Stat label="Database" value={humanize(health.database)} tone={health.database === "ok" ? "good" : "bad"} />
        <Stat
          label="Cache"
          value={humanize(health.cache)}
          tone={health.cache === "unreachable" ? "warn" : "default"}
          hint={health.cache === "off" ? "Not configured" : undefined}
        />
        <Stat label="Version" value={health.version} />
        <Stat
          label="Campaigns running"
          value={formatCount(health.runs_running)}
          hint={`${health.runs_paused} paused`}
        />
      </StatRow>
      <StatRow>
        <Stat label="Jobs due now" value={formatCount(health.jobs_due)} />
        <Stat
          label="Jobs overdue"
          value={formatCount(health.jobs_overdue)}
          tone={bad(health.jobs_overdue)}
          hint="Over 10 min late: is a worker running?"
        />
        <Stat
          label="Jobs stuck"
          value={formatCount(health.jobs_stuck)}
          tone={warn(health.jobs_stuck)}
          hint="Lease ran out"
        />
        <Stat
          label="Jobs failed (24 h)"
          value={formatCount(health.jobs_failed_24h)}
          tone={warn(health.jobs_failed_24h)}
        />
      </StatRow>
      <StatRow>
        <Stat label="Calls (24 h)" value={formatCount(health.calls_24h)} />
        <Stat
          label="Call failures (24 h)"
          value={formatCount(health.call_failures_24h)}
          tone={warn(health.call_failures_24h)}
          hint="Platform failures, not unanswered calls"
        />
        <Stat label="Messages (24 h)" value={formatCount(health.messages_24h)} />
        <Stat
          label="Message failures (24 h)"
          value={formatCount(health.message_failures_24h)}
          tone={warn(health.message_failures_24h)}
        />
        <Stat
          label="Webhooks turned off"
          value={formatCount(health.webhooks_disabled)}
          tone={warn(health.webhooks_disabled)}
          hint="After repeated failures"
        />
      </StatRow>
    </div>
  );
}

// --- Support access -----------------------------------------------------------------------------

const MINUTES = [15, 30, 60, 120, 240];

export function OpenWorkspaceDialog({
  workspaceId,
  workspaceName,
  suspended,
  open,
  onClose,
}: {
  workspaceId: UUID;
  workspaceName: string;
  suspended: boolean;
  open: boolean;
  onClose: () => void;
}) {
  const { enterWorkspace } = useSession();
  const navigate = useNavigate();
  const [reason, setReason] = useState("");
  const [minutes, setMinutes] = useState(60);
  const access = useMutation({
    mutationFn: () => platformApi.openAccess(workspaceId, { reason: reason.trim(), minutes }),
    onSuccess: (result) => {
      enterWorkspace(result);
      onClose();
      void navigate("/");
    },
  });
  const short = reason.trim().length < MIN_REASON;

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!short) access.mutate();
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Open ${workspaceName} as its owner`}
      footer={
        <>
          <Button onClick={onClose} disabled={access.isPending}>
            Cancel
          </Button>
          <Button
            variant="primary"
            type="submit"
            form="open-workspace"
            loading={access.isPending}
            disabled={short}
            icon={<ShieldAlert />}
          >
            Open workspace
          </Button>
        </>
      }
    >
      <form id="open-workspace" onSubmit={submit} className="space-y-4">
        <Notice tone="amber" title="You will see personal data">
          Parents' names, numbers, calls and chats. Open a workspace only to help it, and only for as long as you need.
          The visit, its reason and everything you do are recorded in the workspace's own log, which the school can
          read.
        </Notice>
        {suspended && (
          <Notice tone="red">
            This workspace is suspended. You can look and fix things; nothing will be dialled or sent.
          </Notice>
        )}
        <Field
          label="Reason"
          htmlFor="access-reason"
          hint="A ticket number and what you are looking into, e.g. “Ticket 4411: campaign will not publish”."
          error={reason && short ? `At least ${MIN_REASON} characters.` : undefined}
        >
          <Textarea id="access-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
        </Field>
        <Field label="Access ends after" htmlFor="access-minutes">
          <Select id="access-minutes" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
            {MINUTES.map((m) => (
              <option key={m} value={m}>
                {m < 60 ? `${m} minutes` : `${m / 60} hour${m > 60 ? "s" : ""}`}
              </option>
            ))}
          </Select>
        </Field>
        {access.error ? <ErrorBox error={access.error} /> : null}
      </form>
    </Dialog>
  );
}
