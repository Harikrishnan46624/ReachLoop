// One person's journey: the steps from enquiry to visit, then everything that happened in order,
// with each call's transcript and every WhatsApp message. Reading it is written to the audit log.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  CalendarCheck,
  Check,
  CheckCheck,
  ChevronDown,
  Clock,
  FileText,
  ListTodo,
  MessageCircle,
  Pause,
  Phone,
  PhoneIncoming,
  Play,
  RefreshCw,
  Send,
  TriangleAlert,
  UserPlus,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { api } from "../../api/endpoints";
import { isForbidden, keys, useContactJourney, useConversation, useWhatsappProfile } from "../../api/queries";
import type {
  ContactJourney,
  Conversation,
  ConversationTurn,
  HeavyUse,
  JourneyCall,
  JourneyCosts,
  JourneyMessage,
  MessageStatus,
  UsageMeasure,
} from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import { AdmissionBadge, LeadBadge } from "../../components/growth";
import { TranscriptLoader } from "../../components/Transcript";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  Field,
  Notice,
  Select,
  Spinner,
  StatusBadge,
  Textarea,
} from "../../components/ui";
import { cn } from "../../lib/cn";
import {
  actorName,
  formatDate,
  formatDateTime,
  formatDayMonth,
  formatDuration,
  formatInr,
  formatRelative,
  formatTime,
  humanize,
} from "../../lib/format";
import { useDocumentTitle } from "../../lib/hooks";
import {
  buildTimeline,
  chatTurnIds,
  eventIdFor,
  milestones,
  stageOf,
  timelineCounts,
  turnKey,
  type Milestone,
  type TimelineEvent,
  type TimelineFilter,
} from "../../lib/journey";
import { CONTACT_STATUSES, languageName, SYSTEM_OUTCOMES, TASK_KINDS } from "../../lib/labels";
import { AdmissionPanel, LeadPanel } from "./GrowthPanels";

const outcomeText = (label: string, sub?: string | null) =>
  sub && sub !== label ? `${humanize(label)} · ${humanize(sub)}` : humanize(label);

// --- The steps -------------------------------------------------------------------------------

function Steps({ steps, onPick }: { steps: Milestone[]; onPick: (step: Milestone) => void }) {
  return (
    <ol className="grid grid-cols-2 gap-px overflow-hidden rounded-card border border-rule bg-rule sm:grid-cols-4 xl:grid-cols-7">
      {steps.map((step, i) => (
        <li key={step.key} className="bg-paper">
          <button
            type="button"
            onClick={() => onPick(step)}
            disabled={!step.done || !step.eventId}
            className={cn(
              "flex h-full w-full flex-col items-start gap-1 px-3 py-3 text-left",
              "transition-colors duration-(--dur-micro) enabled:hover:bg-paper-2 enabled:active:bg-paper-3",
              "disabled:cursor-default",
            )}
          >
            <span className="flex items-center gap-2">
              <span
                className={cn(
                  "flex size-5 items-center justify-center rounded-full text-[11px] font-semibold tabular-nums",
                  step.done ? "bg-accent text-accent-ink" : "bg-paper-3 text-muted",
                )}
                aria-hidden
              >
                {step.done ? <Check className="size-3" strokeWidth={3} /> : i + 1}
              </span>
              <span className={cn("text-sm font-medium", step.done ? "text-ink" : "text-muted")}>{step.label}</span>
              <span className="sr-only">{step.done ? "done" : "not yet"}</span>
            </span>
            <span className="pl-7 text-xs text-muted" title={step.at ? formatDateTime(step.at) : undefined}>
              {step.done ? (step.at ? formatDayMonth(step.at) : "Done") : "Not yet"}
              {step.done && step.detail ? <span className="block text-ink-2">{step.detail}</span> : null}
            </span>
          </button>
        </li>
      ))}
    </ol>
  );
}

// --- Timeline entries ------------------------------------------------------------------------

function Rail({
  id,
  icon,
  tone = "default",
  focused,
  children,
}: {
  id: string;
  icon: ReactNode;
  tone?: "default" | "accent" | "chat" | "warn" | "good";
  focused: boolean;
  children: ReactNode;
}) {
  const ring = {
    default: "bg-paper-3 text-ink-2",
    accent: "bg-accent-soft text-accent-strong",
    chat: "bg-success-soft text-success",
    warn: "bg-warning-soft text-warning",
    good: "bg-success-soft text-success",
  }[tone];
  return (
    <li id={id} className="relative scroll-mt-24 pb-6 pl-11 last:pb-0">
      <span className="absolute top-8 bottom-0 left-[15px] w-px bg-rule" aria-hidden />
      <span
        className={cn(
          "absolute top-0 left-0 flex size-8 items-center justify-center rounded-full [&>svg]:size-4",
          ring,
        )}
        aria-hidden
      >
        {icon}
      </span>
      <div className={cn("rounded-card", focused && "outline-2 outline-offset-4 outline-focus")}>{children}</div>
    </li>
  );
}

function CallEntry({
  call,
  open,
  onToggle,
  focused,
}: {
  call: JourneyCall;
  open: boolean;
  onToggle: () => void;
  focused: boolean;
}) {
  const answered = call.system_outcome === "connected";
  return (
    <Rail
      id={`event-call-${call.id}`}
      icon={call.direction === "inbound" ? <PhoneIncoming /> : <Phone />}
      tone={answered ? "accent" : "default"}
      focused={focused}
    >
      <div className="rounded-card border border-rule bg-paper">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-semibold text-ink">
              {call.direction === "inbound" ? "They called in" : `Call attempt ${call.attempt_no}`}
            </span>
            {call.system_outcome ? (
              <StatusBadge
                status={answered ? "done" : call.system_outcome === "no_answer" ? "pending" : "closed"}
                label={SYSTEM_OUTCOMES[call.system_outcome] ?? humanize(call.system_outcome)}
              />
            ) : (
              <Badge tone="blue">In progress</Badge>
            )}
          </div>
          <span className="text-xs text-muted">
            {formatDateTime(call.started_at)}
            {call.duration_seconds ? ` · ${formatDuration(call.duration_seconds)}` : ""}
            {call.band ? ` · ${humanize(call.band)}` : ""}
            {Number(call.cost_inr) > 0 ? ` · ${formatInr(call.cost_inr)}` : ""}
          </span>
        </div>
        <div className="px-4 pt-2 pb-3">
          {call.outcome ? (
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone="teal">{outcomeText(call.outcome.label, call.outcome.sub_label)}</Badge>
                {call.outcome.validation_status === "needs_review" && (
                  <Link to={`/review?item=${call.outcome.id}`}>
                    <Badge tone="amber">Waiting for review</Badge>
                  </Link>
                )}
                {call.outcome.next_action && call.outcome.next_action !== "none" && (
                  <span className="text-xs text-muted">Next: {humanize(call.outcome.next_action)}</span>
                )}
              </div>
              {call.outcome.summary && <p className="max-w-[72ch] text-sm text-ink-2">{call.outcome.summary}</p>}
            </div>
          ) : answered ? (
            <p className="text-sm text-muted">Being analysed.</p>
          ) : (
            <p className="text-sm text-muted">Nobody spoke with the agent on this call.</p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t border-rule px-4 py-2">
          {call.has_transcript ? (
            <Button
              size="sm"
              variant="ghost"
              aria-expanded={open}
              onClick={onToggle}
              icon={<ChevronDown className={cn("size-3.5", open && "rotate-180")} />}
            >
              {open ? "Hide transcript" : `Show transcript${call.turn_count ? ` · ${call.turn_count} turns` : ""}`}
            </Button>
          ) : (
            <span className="px-2 text-xs text-muted">No transcript</span>
          )}
          <Link
            to={`/calls/${call.id}`}
            className="ml-auto px-2 text-xs font-medium text-accent-strong hover:underline"
          >
            Call details
          </Link>
        </div>
        {open && (
          <div className="border-t border-rule bg-paper-2 px-4 py-4">
            <TranscriptLoader callId={call.id} />
          </div>
        )}
      </div>
    </Rail>
  );
}

const SPEAKER: Record<ConversationTurn["speaker"], string> = {
  person: "They wrote",
  assistant: "Assistant",
  agent: "Agent",
  counsellor: "Counsellor",
  system: "Template",
};

function Ticks({ status }: { status: MessageStatus | null }) {
  if (!status) return null;
  if (status === "failed")
    return (
      <span className="inline-flex items-center gap-0.5 text-error">
        <TriangleAlert className="size-3" aria-hidden /> Not delivered
      </span>
    );
  const label = { queued: "Queued", sent: "Sent", delivered: "Delivered", read: "Read", replied: "Replied" }[status];
  const Icon = status === "sent" || status === "queued" ? Check : CheckCheck;
  return (
    <span
      className={cn("inline-flex items-center", status === "read" || status === "replied" ? "text-info" : "text-muted")}
      title={label}
    >
      {status === "queued" ? <Clock className="size-3" aria-hidden /> : <Icon className="size-3.5" aria-hidden />}
      <span className="sr-only">{label}</span>
    </span>
  );
}

function Bubble({ turn, focused }: { turn: ConversationTurn; focused: boolean }) {
  const incoming = turn.speaker === "person";
  return (
    <li
      id={eventIdFor("turn", turnKey(turn))}
      className={cn("flex scroll-mt-24", incoming ? "justify-start" : "justify-end")}
    >
      <div
        className={cn(
          "max-w-[85%] rounded-card px-3 pt-1.5 pb-1 text-sm text-ink sm:max-w-[75%]",
          incoming ? "rounded-tl-none bg-paper" : "rounded-tr-none bg-success-soft",
          focused && "outline-2 outline-offset-2 outline-focus",
        )}
      >
        {!incoming && <p className="text-[11px] font-medium text-success">{SPEAKER[turn.speaker]}</p>}
        <p className="whitespace-pre-wrap">{turn.text}</p>
        <p className="mt-0.5 flex items-center justify-end gap-1 text-[11px] text-muted">
          {turn.kind !== "text" && turn.kind !== "reply" && turn.kind !== "template" && (
            <span>{humanize(turn.kind)} ·</span>
          )}
          {formatTime(turn.at)}
          {!incoming && <Ticks status={turn.message_status} />}
        </p>
      </div>
    </li>
  );
}

function ChatEntry({
  event,
  focusedId,
}: {
  event: Extract<TimelineEvent, { type: "chat" }>;
  focusedId: string | null;
}) {
  const ids = chatTurnIds(event);
  const first = event.turns[0]!;
  const last = event.turns.at(-1)!;
  const sameDay = formatDate(first.at) === formatDate(last.at);
  return (
    <Rail id={event.id} icon={<MessageCircle />} tone="chat" focused={false}>
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <span className="text-sm font-semibold text-ink">WhatsApp</span>
        <span className="text-xs text-muted">
          {formatDateTime(first.at)}
          {event.turns.length > 1 && (sameDay ? ` – ${formatTime(last.at)}` : ` – ${formatDateTime(last.at)}`)}
        </span>
      </div>
      <ol className="space-y-1.5 rounded-card bg-chat p-3">
        {event.turns.map((turn, i) => (
          <Bubble key={ids[i]} turn={turn} focused={ids[i] === focusedId} />
        ))}
      </ol>
    </Rail>
  );
}

function MessageEntry({ message, focused }: { message: JourneyMessage; focused: boolean }) {
  const failed = message.status === "failed";
  return (
    <Rail id={`event-message-${message.id}`} icon={<MessageCircle />} tone={failed ? "warn" : "chat"} focused={focused}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium text-ink">
          {message.kind === "template" ? "WhatsApp template" : "WhatsApp reply"}{" "}
          <span className="font-mono text-xs text-ink-2">{message.template_name}</span>
        </span>
        <Badge tone={failed ? "red" : message.status === "read" || message.status === "replied" ? "blue" : "gray"}>
          {humanize(message.status)}
        </Badge>
        <span className="text-xs text-muted">
          {formatDateTime(message.created_at)}
          {Number(message.cost_inr) > 0 ? ` · ${formatInr(message.cost_inr)}` : ""}
        </span>
      </div>
      {message.error && <p className="mt-1 text-xs text-error">{humanize(message.error)}</p>}
    </Rail>
  );
}

function Timeline({
  events,
  openCalls,
  toggleCall,
  focusedId,
}: {
  events: TimelineEvent[];
  openCalls: Set<string>;
  toggleCall: (id: string) => void;
  focusedId: string | null;
}) {
  if (!events.length) return <p className="py-6 text-sm text-muted">Nothing here yet.</p>;
  return (
    <ol aria-label="What happened, oldest first">
      {events.map((event) => {
        const focused = event.id === focusedId;
        switch (event.type) {
          case "added":
            return (
              <Rail key={event.id} id={event.id} icon={<UserPlus />} focused={focused}>
                <p className="pt-1.5 text-sm text-ink">
                  Added to{" "}
                  <Link to={`/campaigns/${event.journey.campaign_id}`} className="font-medium hover:underline">
                    {event.journey.campaign_name}
                  </Link>
                  <span className="text-muted"> · {formatDateTime(event.at)}</span>
                </p>
              </Rail>
            );
          case "call":
            return (
              <CallEntry
                key={event.id}
                call={event.call}
                open={openCalls.has(event.call.id)}
                onToggle={() => toggleCall(event.call.id)}
                focused={focused}
              />
            );
          case "chat":
            return <ChatEntry key={event.id} event={event} focusedId={focusedId} />;
          case "message":
            return <MessageEntry key={event.id} message={event.message} focused={focused} />;
          case "task":
            return (
              <Rail key={event.id} id={event.id} icon={<ListTodo />} tone="warn" focused={focused}>
                <div className="flex flex-wrap items-center gap-2 pt-1 text-sm">
                  <span className="font-medium text-ink">
                    {TASK_KINDS[event.task.kind] ?? humanize(event.task.kind)} task
                  </span>
                  <StatusBadge status={event.task.status} />
                  <span className="text-xs text-muted">
                    {formatDateTime(event.at)} · due {formatRelative(event.task.due_at)}
                  </span>
                </div>
                <p className="mt-0.5 text-sm text-ink-2">{event.task.reason}</p>
                {event.task.completed_at && (
                  <p className="text-xs text-muted">
                    Done {formatRelative(event.task.completed_at)} by {actorName(event.task.completed_by)}
                  </p>
                )}
              </Rail>
            );
          case "visit":
            return (
              <Rail key={event.id} id={event.id} icon={<CalendarCheck />} tone="good" focused={focused}>
                <div className="flex flex-wrap items-center gap-2 pt-1 text-sm">
                  <span className="font-medium text-ink">{VISIT_TITLES[event.visit.status]}</span>
                  <StatusBadge status={event.visit.status} />
                </div>
                <p className="mt-0.5 text-sm text-ink-2">
                  {event.visit.label}, {formatDateTime(event.visit.starts_at)} · {event.visit.visitors}{" "}
                  {event.visit.visitors === 1 ? "visitor" : "visitors"}
                  {event.visit.call_attempt_id ? " · booked on a call" : " · booked on WhatsApp"}
                </p>
              </Rail>
            );
        }
      })}
    </ol>
  );
}

// --- Side panel ------------------------------------------------------------------------------

function CostPanel({ costs }: { costs: JourneyCosts }) {
  const lines = [
    {
      label: "Calls",
      amount: costs.calls_inr,
      detail:
        costs.calls === 0
          ? "No calls yet"
          : `${costs.calls_charged} of ${costs.calls} ${costs.calls === 1 ? "call" : "calls"} charged` +
            (costs.connected_seconds ? ` · ${formatDuration(costs.connected_seconds)}` : ""),
    },
    {
      label: "WhatsApp",
      amount: costs.whatsapp_inr,
      detail:
        costs.messages === 0
          ? "No messages yet"
          : `${costs.messages_charged} of ${costs.messages} ${costs.messages === 1 ? "message" : "messages"} charged`,
    },
  ];
  return (
    <Card>
      <CardHeader title="Cost" />
      <CardBody className="space-y-3 text-sm">
        <dl className="space-y-3">
          {lines.map((line) => (
            <div key={line.label} className="flex items-baseline justify-between gap-3">
              <dt className="text-ink-2">
                {line.label}
                <span className="block text-xs text-muted">{line.detail}</span>
              </dt>
              <dd className="font-medium text-ink tabular-nums">{formatInr(line.amount)}</dd>
            </div>
          ))}
          <div className="flex items-baseline justify-between gap-3 border-t border-rule pt-3">
            <dt className="font-medium text-ink">Total</dt>
            <dd className="text-base font-semibold text-ink tabular-nums">{formatInr(costs.total_inr)}</dd>
          </div>
        </dl>
        <p className="text-xs text-muted">
          Charged to your credits. Unanswered calls, failed messages and replies inside the 24-hour window are free.
        </p>
      </CardBody>
    </Card>
  );
}

function About({ journey }: { journey: ContactJourney }) {
  const c = journey.contact;
  const fields = Object.entries(c.fields).filter(([, v]) => v !== null && v !== "");
  return (
    <Card>
      <CardHeader title="About" />
      <CardBody>
        <dl className="space-y-2.5 text-sm">
          <Row label="Number">
            <span className="font-mono">{c.phone_masked}</span>
          </Row>
          <Row label="Language">{languageName(c.language)}</Row>
          {c.enquiry_at && <Row label="Enquired">{formatDate(c.enquiry_at)}</Row>}
          {c.enquiry_source && <Row label="Source">{c.enquiry_source}</Row>}
          {fields.map(([key, value]) => (
            <Row key={key} label={humanize(key)}>
              {String(value)}
            </Row>
          ))}
        </dl>
      </CardBody>
      <div className="border-t border-rule px-5 py-3">
        <h3 className="mb-2 text-xs font-medium text-muted">Campaigns</h3>
        <ul className="space-y-2 text-sm">
          {journey.journeys.map((j) => (
            <li key={j.campaign_id} className="flex flex-wrap items-center justify-between gap-2">
              <Link to={`/campaigns/${j.campaign_id}`} className="font-medium text-ink hover:underline">
                {j.campaign_name}
              </Link>
              <span className="text-xs text-muted">
                {CONTACT_STATUSES[j.status] ?? humanize(j.status)}
                {j.callback_at ? ` · call back ${formatDateTime(j.callback_at)}` : ""}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </Card>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[7rem_1fr] gap-2">
      <dt className="text-muted">{label}</dt>
      <dd className="min-w-0 break-words text-ink">{children}</dd>
    </div>
  );
}

function useAssistantToggle(contactId: string) {
  const queryClient = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: (paused: boolean) => api.setAssistant(contactId, paused),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.conversation(contactId), updated);
      toast(updated.assistant_paused ? "Assistant paused. Their messages now become tasks." : "Assistant back on.");
    },
    onError: (error) => toast(isForbidden(error) ? "Your role cannot pause the assistant." : error.message, "error"),
  });
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Warns when the person's own calls to the line or messages to the assistant reach a limit. */
function HeavyUseWarning({
  usage,
  contactId,
  conversation,
}: {
  usage: HeavyUse;
  contactId: string;
  conversation: Conversation | undefined;
}) {
  const toggle = useAssistantToggle(contactId);
  const windows = [
    { label: "Last 24 hours", w: usage.last_24h },
    { label: "Last 7 days", w: usage.last_7d },
  ].filter(({ w }) => w.over.length > 0);
  return (
    <section
      aria-label="Heavy use warning"
      className="flex flex-wrap items-start justify-between gap-4 rounded-card bg-error-soft px-5 py-4"
    >
      <div className="min-w-0 space-y-2 text-sm">
        <h3 className="flex items-center gap-2 font-semibold text-error">
          <TriangleAlert className="size-4" aria-hidden /> Heavy use: check this person
        </h3>
        <ul className="space-y-1 text-ink">
          {windows.map(({ label, w }) => {
            const measures: { key: UsageMeasure; text: string; limit: string }[] = [
              { key: "calls_in", text: `${plural(w.calls_in, "call")} to your line`, limit: `${w.limits.calls_in}` },
              {
                key: "call_minutes",
                text: `${formatDuration(w.call_seconds)} on calls`,
                limit: `${w.limits.call_minutes} min`,
              },
              {
                key: "messages",
                text: `${plural(w.messages, "WhatsApp message")} sent`,
                limit: `${w.limits.messages}`,
              },
            ];
            return (
              <li key={label}>
                <span className="font-medium">{label}: </span>
                {measures.map((m, i) => (
                  <span key={m.key}>
                    {i > 0 && " · "}
                    {w.over.includes(m.key) ? (
                      <>
                        <strong className="font-semibold text-error">{m.text}</strong>
                        <span className="text-muted"> (limit {m.limit})</span>
                      </>
                    ) : (
                      <span className="text-ink-2">{m.text}</span>
                    )}
                  </span>
                ))}
              </li>
            );
          })}
        </ul>
        <p className="max-w-[72ch] text-ink-2">
          Calls they make are charged by the minute, and the assistant answers every message they send. If this is not a
          real enquiry, pause the assistant: their messages then become tasks instead of replies. Calls to your line are
          still answered.
        </p>
      </div>
      {conversation &&
        (conversation.assistant_paused ? (
          <Badge tone="amber">Assistant paused</Badge>
        ) : (
          <Button
            size="sm"
            icon={<Pause className="size-3.5" />}
            loading={toggle.isPending}
            onClick={() => toggle.mutate(true)}
          >
            Pause the assistant
          </Button>
        ))}
    </section>
  );
}

function AssistantPanel({ contactId, conversation }: { contactId: string; conversation: Conversation }) {
  const toggle = useAssistantToggle(contactId);
  const notes = conversation.memory;
  const empty = !notes.summary && !notes.facts.length && !notes.open_items.length && !notes.next_step;
  return (
    <Card>
      <CardHeader
        title="WhatsApp assistant"
        actions={
          <Button
            size="sm"
            icon={conversation.assistant_paused ? <Play className="size-3.5" /> : <Pause className="size-3.5" />}
            loading={toggle.isPending}
            onClick={() => toggle.mutate(!conversation.assistant_paused)}
          >
            {conversation.assistant_paused ? "Resume" : "Pause"}
          </Button>
        }
      />
      <CardBody className="space-y-3 text-sm">
        <div className="flex flex-wrap gap-1.5">
          {conversation.assistant_paused ? (
            <Badge tone="amber">Paused by {actorName(conversation.assistant_paused_by)}</Badge>
          ) : (
            <Badge tone="green">Answering</Badge>
          )}
          <Badge tone={conversation.whatsapp_window_open ? "blue" : "gray"}>
            {conversation.whatsapp_window_open ? "Reply window open" : "Reply window closed"}
          </Badge>
        </div>
        {conversation.last_inbound_at && (
          <p className="text-xs text-muted">Last wrote {formatRelative(conversation.last_inbound_at)}</p>
        )}
        {conversation.documents_sent.length > 0 && (
          <div>
            <h3 className="mb-1 text-xs font-medium text-muted">Sent to them</h3>
            <ul className="space-y-1">
              {conversation.documents_sent.map((d) => (
                <li key={`${d.at}-${d.name}`} className="flex items-start gap-1.5 text-ink-2">
                  <FileText className="mt-0.5 size-3.5 shrink-0 text-muted" aria-hidden />
                  <span className="min-w-0 break-words">
                    {d.name}{" "}
                    <span className="text-xs text-muted">
                      {formatDayMonth(d.at)} · {d.by === "counsellor" ? "counsellor" : "assistant"}
                    </span>
                  </span>
                </li>
              ))}
            </ul>
            <p className="mt-1 text-xs text-muted">The assistant and the call agent know these were sent.</p>
          </div>
        )}
        {empty ? (
          <p className="text-muted">No notes yet. They are written after a call or a WhatsApp exchange.</p>
        ) : (
          <>
            {notes.summary && <p className="text-ink-2">{notes.summary}</p>}
            {notes.next_step && (
              <p>
                <span className="font-medium text-ink">Next step: </span>
                <span className="text-ink-2">{notes.next_step}</span>
              </p>
            )}
            {notes.facts.length > 0 && (
              <dl className="space-y-1">
                {notes.facts.map((f) => (
                  <div key={f.name} className="grid grid-cols-[7rem_1fr] gap-2">
                    <dt className="text-muted">{f.name}</dt>
                    <dd className="text-ink">{f.value}</dd>
                  </div>
                ))}
              </dl>
            )}
            {notes.open_items.length > 0 && (
              <div>
                <h3 className="mb-1 text-xs font-medium text-muted">Still open</h3>
                <ul className="list-disc space-y-0.5 pl-5 text-ink-2">
                  {notes.open_items.map((o) => (
                    <li key={o.item}>
                      {o.item} <span className="text-xs text-muted">({humanize(o.owner)})</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <p className="text-xs text-muted">Written by a model: check before acting on it.</p>
          </>
        )}
      </CardBody>
    </Card>
  );
}

// --- Replying as a counsellor ----------------------------------------------------------------

const BROCHURE = "brochure";
const TEXT_MAX = 4096;

const newRef = () => crypto.randomUUID();

/** Send the person a WhatsApp message by hand: what the assistant could not answer, or a document. */
function ReplyBox({ journey, conversation }: { journey: ContactJourney; conversation: Conversation }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const profile = useWhatsappProfile();
  const contactId = journey.contact.id;
  const [text, setText] = useState("");
  const [document, setDocument] = useState("");
  const openReplies = journey.tasks.filter(
    (t) => t.kind === "reply" && (t.status === "open" || t.status === "acknowledged"),
  ).length;
  const [doneTasks, setDoneTasks] = useState(true);
  // One id per message written, so a second click or a retry after a lost answer sends it once.
  const ref = useRef(newRef());

  const library = useMemo(() => {
    const p = profile.data;
    const options: { key: string; label: string }[] = [];
    if (p?.brochure_url) options.push({ key: BROCHURE, label: "Brochure" });
    for (const d of p?.documents ?? []) options.push({ key: `doc:${d.name}`, label: d.name });
    return options;
  }, [profile.data]);
  const sentNames = new Set(conversation.documents_sent.map((d) => d.name.toLowerCase()));
  const wasSent = (label: string) =>
    [...sentNames].some((n) => n === `${label.toLowerCase()}.pdf` || n.endsWith(`${label.toLowerCase()}.pdf`));

  const send = useMutation({
    mutationFn: () =>
      api.sendWhatsapp(contactId, {
        text: text.trim() || null,
        document: document || null,
        client_ref: ref.current,
        done_tasks: openReplies > 0 && doneTasks,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.conversation(contactId), updated);
      void queryClient.invalidateQueries({ queryKey: keys.contact(contactId), exact: true });
      setText("");
      setDocument("");
      ref.current = newRef();
      toast("Sent. The assistant and the call agent will know about it.");
      // The worker sends within seconds: refresh once to show the delivery ticks.
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: keys.conversation(contactId) }), 5000);
    },
    onError: (error) => toast(isForbidden(error) ? "Your role cannot send WhatsApp messages." : error.message, "error"),
  });

  if (journey.contact.opted_out_at) {
    return (
      <Notice tone="red" className="mt-6">
        They opted out, so no WhatsApp messages can be sent.
      </Notice>
    );
  }
  if (!conversation.whatsapp_window_open) {
    return (
      <Notice tone="amber" className="mt-6">
        <span className="font-medium">You can reply on WhatsApp once they write to you.</span> They have not written in
        the last 24 hours, and until they do WhatsApp allows only approved templates. Call them instead, or wait for
        their message.
      </Notice>
    );
  }
  const empty = !text.trim() && !document;
  return (
    <section aria-labelledby="reply-title" className="mt-6 rounded-card border border-rule bg-paper p-4">
      <h3 id="reply-title" className="flex items-center gap-2 text-sm font-semibold text-ink">
        <MessageCircle className="size-4 text-success" aria-hidden /> Reply on WhatsApp as a counsellor
      </h3>
      <p className="mt-1 text-xs text-muted">
        For questions the assistant could not answer. It goes from the number they wrote to, and the assistant and the
        call agent read it before their next reply or call.
        {conversation.assistant_paused ? "" : " The assistant stays on: pause it if you want to take over."}
      </p>
      <form
        className="mt-3 space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (!empty) send.mutate();
        }}
      >
        <Field label="Message" htmlFor="reply-text" hint={`${text.length} / ${TEXT_MAX}`}>
          <Textarea
            id="reply-text"
            value={text}
            maxLength={TEXT_MAX}
            rows={3}
            placeholder="Type your answer…"
            onChange={(e) => setText(e.target.value)}
          />
        </Field>
        <Field
          label="Attach a document"
          htmlFor="reply-document"
          hint={
            library.length === 0 ? (
              <>
                No documents yet. An admin can add the brochure and others in{" "}
                <Link to="/settings" className="font-medium text-accent-strong hover:underline">
                  Settings
                </Link>
                .
              </>
            ) : document && text.trim().length > 0 && text.trim().length <= 1024 ? (
              "Your message goes as the document's caption."
            ) : undefined
          }
        >
          <Select
            id="reply-document"
            value={document}
            disabled={library.length === 0}
            onChange={(e) => setDocument(e.target.value)}
          >
            <option value="">No document</option>
            {library.map((o) => (
              <option key={o.key} value={o.key}>
                {o.label}
                {wasSent(o.label) || (o.key === BROCHURE && [...sentNames].some((n) => n.endsWith("brochure.pdf")))
                  ? " (sent before)"
                  : ""}
              </option>
            ))}
          </Select>
        </Field>
        {openReplies > 0 && (
          <Checkbox
            checked={doneTasks}
            onChange={(e) => setDoneTasks(e.target.checked)}
            label={`Mark their ${openReplies === 1 ? "open reply task" : `${openReplies} open reply tasks`} done`}
          />
        )}
        <div className="flex justify-end">
          <Button type="submit" variant="primary" icon={<Send />} loading={send.isPending} disabled={empty}>
            Send
          </Button>
        </div>
      </form>
    </section>
  );
}

// --- The view --------------------------------------------------------------------------------

const VISIT_TITLES = {
  booked: "Visit booked",
  attended: "Came to the visit",
  no_show: "Missed the visit",
  cancelled: "Visit cancelled",
} as const;

const VIEWS: { key: TimelineFilter; label: string }[] = [
  { key: "all", label: "Everything" },
  { key: "calls", label: "Calls" },
  { key: "whatsapp", label: "WhatsApp" },
  { key: "follow-ups", label: "Tasks and visits" },
];

export function JourneyView({ contactId }: { contactId: string }) {
  const journey = useContactJourney(contactId);
  const conversation = useConversation(contactId);
  const [filter, setFilter] = useState<TimelineFilter>("all");
  const [openCalls, setOpenCalls] = useState<Set<string>>(new Set());
  const [focusedId, setFocusedId] = useState<string | null>(null);
  // The entry a step asked to scroll to, kept until it is drawn (switching views draws it first).
  const scrollTo = useRef<string | null>(null);

  const data = journey.data;
  const convo = conversation.data;
  const name = data?.contact.name ?? (data ? "No name" : null);
  useDocumentTitle(name ? `${name} · People` : "People");

  const steps = useMemo(() => (data ? milestones(data, convo, (l) => humanize(l)) : []), [data, convo]);
  const events = useMemo(() => (data ? buildTimeline(data, convo, filter) : []), [data, convo, filter]);
  const counts = useMemo(() => (data ? timelineCounts(data, convo) : null), [data, convo]);

  useEffect(() => {
    const target = scrollTo.current ? document.getElementById(scrollTo.current) : null;
    if (!target) return;
    target.scrollIntoView({ block: "center", behavior: "smooth" });
    scrollTo.current = null;
  });

  if (journey.isLoading) return <Spinner label="Loading journey" />;
  if (journey.error || !data) return <ErrorBox error={journey.error} />;

  const latest = data.journeys.reduce<(typeof data.journeys)[number] | undefined>(
    (best, j) => (!best || j.last_activity_at > best.last_activity_at ? j : best),
    undefined,
  );
  const stage = latest ? stageOf(latest.stage) : null;
  const transcriptCalls = data.calls.filter((c) => c.has_transcript).map((c) => c.id);
  const allOpen = transcriptCalls.length > 0 && transcriptCalls.every((id) => openCalls.has(id));

  const pick = (step: Milestone) => {
    if (!step.eventId) return;
    const callId = step.eventId.startsWith("event-call-") ? step.eventId.slice("event-call-".length) : null;
    if (filter !== "all" && filter !== step.filter) setFilter(step.filter);
    if (callId && step.key === "outcome") setOpenCalls((open) => new Set(open).add(callId));
    setFocusedId(step.eventId);
    const shown = filter === "all" || filter === step.filter ? document.getElementById(step.eventId) : null;
    if (shown) shown.scrollIntoView({ block: "center", behavior: "smooth" });
    else scrollTo.current = step.eventId;
  };
  const toggleCall = (id: string) =>
    setOpenCalls((open) => {
      const next = new Set(open);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2
            className={cn(
              "text-xl font-semibold tracking-[-0.01em]",
              data.contact.name ? "text-ink" : "text-muted italic",
            )}
          >
            {name}
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-muted">
            <span className="font-mono">{data.contact.phone_masked}</span>
            {data.contact.language && <span>{languageName(data.contact.language)}</span>}
            {latest && <span>Last activity {formatRelative(latest.last_activity_at)}</span>}
          </p>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {stage && <Badge tone={stage.tone}>{stage.long}</Badge>}
            <LeadBadge tier={data.contact.lead_tier} score={data.contact.lead_score} />
            <AdmissionBadge stage={data.contact.admission_stage} />
            {data.contact.opted_out_at && <Badge tone="red">Opted out {formatDate(data.contact.opted_out_at)}</Badge>}
            {data.contact.subject_is_minor && <Badge tone="gray">Speaks for a minor</Badge>}
            {data.contact.invalid_reason && <Badge tone="red">{humanize(data.contact.invalid_reason)}</Badge>}
          </div>
        </div>
        <Button
          size="sm"
          variant="ghost"
          icon={<RefreshCw className="size-3.5" />}
          loading={journey.isFetching || conversation.isFetching}
          onClick={() => {
            void journey.refetch();
            void conversation.refetch();
          }}
        >
          Refresh
        </Button>
      </header>

      {data.usage.heavy && <HeavyUseWarning usage={data.usage} contactId={contactId} conversation={convo} />}

      <section aria-label="Journey steps">
        <Steps steps={steps} onPick={pick} />
        <p className="mt-2 text-xs text-muted">Select a step to jump to it below.</p>
      </section>

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_18rem]">
        <section aria-label="Timeline" className="min-w-0">
          <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
            <div role="group" aria-label="Show" className="inline-flex rounded-control bg-paper-3 p-0.5">
              {VIEWS.map((view) => {
                const count = counts?.[view.key];
                return (
                  <button
                    key={view.key}
                    type="button"
                    aria-pressed={filter === view.key}
                    onClick={() => setFilter(view.key)}
                    className={cn(
                      "h-8 rounded-[5px] px-3 text-xs font-medium transition-colors duration-(--dur-micro)",
                      filter === view.key ? "bg-paper text-ink ring-1 ring-rule" : "text-ink-2 hover:text-ink",
                    )}
                  >
                    {view.label}
                    {count !== null && count !== undefined && (
                      <span className="ml-1 text-muted tabular-nums">{count}</span>
                    )}
                  </button>
                );
              })}
            </div>
            {transcriptCalls.length > 0 && filter !== "whatsapp" && filter !== "follow-ups" && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setOpenCalls(allOpen ? new Set() : new Set(transcriptCalls))}
              >
                {allOpen ? "Hide all transcripts" : "Show all transcripts"}
              </Button>
            )}
          </div>

          {isForbidden(conversation.error) ? (
            <Notice tone="amber" className="mb-4">
              Your role cannot read what people wrote, so WhatsApp messages show only their delivery.
            </Notice>
          ) : conversation.error ? (
            <ErrorBox error={conversation.error} title="WhatsApp messages could not be loaded" className="mb-4" />
          ) : conversation.isLoading ? (
            <p className="mb-4 text-xs text-muted">Loading WhatsApp messages…</p>
          ) : null}

          <Timeline events={events} openCalls={openCalls} toggleCall={toggleCall} focusedId={focusedId} />
          {convo && <ReplyBox journey={data} conversation={convo} />}
          <p className="mt-6 text-xs text-muted">
            Opening a person, their messages or a transcript is recorded in the audit log.
          </p>
        </section>

        <aside className="space-y-6">
          <CostPanel costs={data.costs} />
          {convo && <AssistantPanel contactId={contactId} conversation={convo} />}
          <LeadPanel journey={data} />
          <AdmissionPanel journey={data} />
          <About journey={data} />
        </aside>
      </div>
    </div>
  );
}
