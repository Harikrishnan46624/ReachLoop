// A contact's journey: the steps it moves through and one timeline of everything that happened.
// Pure functions over the API's data, so the journey screen only draws.

import type {
  ContactJourney,
  Conversation,
  ConversationTurn,
  JourneyCall,
  JourneyMessage,
  JourneyRow,
  JourneyStage,
  JourneyTask,
  JourneyVisit,
} from "../api/types";
import type { Tone } from "../components/ui";

export const STAGES: { key: JourneyStage; label: string; long: string; tone: Tone }[] = [
  { key: "new", label: "New", long: "Not called yet", tone: "gray" },
  { key: "called", label: "Called", long: "Called, not reached yet", tone: "amber" },
  { key: "reached", label: "Reached", long: "Spoke with the agent", tone: "blue" },
  { key: "messaged", label: "Messaged", long: "Sent a WhatsApp message", tone: "teal" },
  { key: "replied", label: "Replied", long: "Wrote back on WhatsApp", tone: "violet" },
  { key: "visit_booked", label: "Visit booked", long: "Booked a campus visit", tone: "green" },
];

export const stageOf = (key: JourneyStage) => STAGES.find((s) => s.key === key) ?? STAGES[0]!;

export function isStage(value: string | null): value is JourneyStage {
  return STAGES.some((s) => s.key === value);
}

// --- The steps -------------------------------------------------------------------------------

export type MilestoneKey = "added" | "called" | "reached" | "outcome" | "whatsapp" | "replied" | "visit";

export interface Milestone {
  key: MilestoneKey;
  label: string;
  done: boolean;
  at: string | null;
  detail: string | null;
  /** The timeline entry the step points at, to scroll to. */
  eventId: string | null;
  /** The timeline view that shows the step. */
  filter: TimelineFilter;
}

const first = <T>(items: T[], test: (item: T) => boolean): T | undefined => items.find(test);
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/**
 * The steps from enquiry to visit, each done or not. They come from the facts, not the stage, so a
 * step that was skipped (a contact messaged without being reached) shows as skipped.
 */
export function milestones(
  journey: ContactJourney,
  conversation: Conversation | null | undefined,
  outcomeLabel: (label: string) => string = (l) => l,
): Milestone[] {
  const { calls, messages, visits } = journey;
  const added = journey.journeys[0];
  const answered = first(calls, (c) => c.answered_at !== null);
  const analysed = calls.filter((c) => c.outcome).at(-1);
  const sent = messages.filter((m) => m.status !== "failed");
  const replyTurn = conversation?.turns.find((t) => t.channel === "whatsapp" && t.speaker === "person");
  const replied = Boolean(replyTurn) || journey.journeys.some((j) => j.replied);
  const visit = first(visits, (v) => v.status !== "cancelled");

  return [
    {
      key: "added",
      label: "Enquiry",
      done: true,
      at: journey.contact.enquiry_at ?? added?.added_at ?? journey.contact.created_at,
      detail: journey.contact.enquiry_source,
      eventId: added ? eventIdFor("added", added.campaign_id) : null,
      filter: "all",
    },
    {
      key: "called",
      label: "Called",
      done: calls.length > 0,
      at: calls[0]?.started_at ?? null,
      detail: calls.length ? plural(calls.length, "attempt") : null,
      eventId: calls[0] ? eventIdFor("call", calls[0].id) : null,
      filter: "calls",
    },
    {
      key: "reached",
      label: "Reached",
      done: Boolean(answered),
      at: answered?.answered_at ?? null,
      detail: answered?.duration_seconds ? `${Math.round(answered.duration_seconds / 60) || "<1"} min` : null,
      eventId: answered ? eventIdFor("call", answered.id) : null,
      filter: "calls",
    },
    {
      key: "outcome",
      label: "Outcome",
      done: Boolean(analysed),
      at: analysed?.ended_at ?? analysed?.started_at ?? null,
      detail: analysed?.outcome ? outcomeLabel(analysed.outcome.label) : null,
      eventId: analysed ? eventIdFor("call", analysed.id) : null,
      filter: "calls",
    },
    {
      key: "whatsapp",
      label: "WhatsApp",
      done: sent.length > 0,
      at: sent[0]?.sent_at ?? sent[0]?.created_at ?? null,
      detail: sent.length ? plural(sent.length, "message") : null,
      eventId: sent[0] ? messageAnchor(sent[0], conversation) : null,
      filter: "whatsapp",
    },
    {
      key: "replied",
      label: "Replied",
      done: replied,
      at: replyTurn?.at ?? null,
      detail: null,
      eventId: replyTurn ? eventIdFor("turn", turnKey(replyTurn)) : null,
      filter: "whatsapp",
    },
    {
      key: "visit",
      label: "Visit",
      done: Boolean(visit),
      at: visit?.starts_at ?? null,
      detail: visit ? plural(visit.visitors, "visitor") : null,
      eventId: visit ? eventIdFor("visit", visit.id) : null,
      filter: "all",
    },
  ];
}

// --- The timeline ----------------------------------------------------------------------------

export type TimelineFilter = "all" | "calls" | "whatsapp" | "follow-ups";

export type TimelineEvent =
  | { type: "added"; id: string; at: string; journey: JourneyRow }
  | { type: "call"; id: string; at: string; call: JourneyCall }
  | { type: "chat"; id: string; at: string; turns: ConversationTurn[] }
  | { type: "message"; id: string; at: string; message: JourneyMessage }
  | { type: "task"; id: string; at: string; task: JourneyTask }
  | { type: "visit"; id: string; at: string; visit: JourneyVisit };

export function eventIdFor(kind: string, key: string): string {
  return `event-${kind}-${key}`;
}

/** A stable key for a turn: its message, its call, or its time and speaker. */
export function turnKey(turn: ConversationTurn): string {
  return turn.message_id ?? turn.call_attempt_id ?? `${turn.at}-${turn.speaker}-${turn.kind}`;
}

function messageAnchor(message: JourneyMessage, conversation: Conversation | null | undefined): string {
  const turn = conversation?.turns.find((t) => t.message_id === message.id);
  return turn ? eventIdFor("turn", turnKey(turn)) : eventIdFor("message", message.id);
}

type Flat = Exclude<TimelineEvent, { type: "chat" }> | { type: "turn"; id: string; at: string; turn: ConversationTurn };

/**
 * Every entry, oldest first. WhatsApp messages next to each other share one chat block, so a
 * conversation reads as one; a call, task or visit between them starts a new block.
 *
 * Without the conversation (the role cannot read it, or it is still loading) each outbound
 * message is shown from its delivery record instead, without its text.
 */
export function buildTimeline(
  journey: ContactJourney,
  conversation: Conversation | null | undefined,
  filter: TimelineFilter = "all",
): TimelineEvent[] {
  const flat: Flat[] = [];
  const show = (kind: TimelineFilter) => filter === "all" || filter === kind;

  if (filter === "all") {
    for (const j of journey.journeys) {
      flat.push({ type: "added", id: eventIdFor("added", j.campaign_id), at: j.added_at, journey: j });
    }
  }
  if (show("calls")) {
    for (const call of journey.calls)
      flat.push({ type: "call", id: eventIdFor("call", call.id), at: call.started_at, call });
  }
  if (show("whatsapp")) {
    const inChat = new Set<string>();
    for (const turn of conversation?.turns ?? []) {
      if (turn.channel !== "whatsapp") continue; // calls come from the call records, with their outcome
      if (turn.message_id) inChat.add(turn.message_id);
      flat.push({ type: "turn", id: eventIdFor("turn", turnKey(turn)), at: turn.at, turn });
    }
    for (const message of journey.messages) {
      if (inChat.has(message.id)) continue;
      // A session reply is in the chat under its own key; only its failure needs a line of its own.
      const needed = !conversation || message.kind === "template" || message.status === "failed";
      if (!needed) continue;
      flat.push({ type: "message", id: eventIdFor("message", message.id), at: message.created_at, message });
    }
  }
  if (show("follow-ups")) {
    for (const task of journey.tasks)
      flat.push({ type: "task", id: eventIdFor("task", task.id), at: task.created_at, task });
    for (const visit of journey.visits)
      flat.push({ type: "visit", id: eventIdFor("visit", visit.id), at: visit.created_at, visit });
  }
  flat.sort((a, b) => a.at.localeCompare(b.at) || ORDER[a.type] - ORDER[b.type]);

  const events: TimelineEvent[] = [];
  for (const item of flat) {
    if (item.type !== "turn") {
      events.push(item);
      continue;
    }
    const last = events.at(-1);
    if (last?.type === "chat") last.turns.push(item.turn);
    else events.push({ type: "chat", id: `chat-${item.id}`, at: item.at, turns: [item.turn] });
  }
  return events;
}

// At the same moment: joining first, then the call, then what it led to.
const ORDER: Record<Flat["type"], number> = { added: 0, call: 1, visit: 2, task: 3, message: 4, turn: 5 };

/** The ids of every turn in a chat block, so a step can point into the middle of one. */
export function chatTurnIds(event: Extract<TimelineEvent, { type: "chat" }>): string[] {
  return event.turns.map((t) => eventIdFor("turn", turnKey(t)));
}

/** How many entries each view holds, for the counts on the view switch. */
export function timelineCounts(journey: ContactJourney, conversation: Conversation | null | undefined) {
  const whatsapp = conversation
    ? conversation.turns.filter((t) => t.channel === "whatsapp").length +
      journey.messages.filter((m) => m.status === "failed" && !conversation.turns.some((t) => t.message_id === m.id))
        .length
    : journey.messages.length;
  return {
    all: null,
    calls: journey.calls.length,
    whatsapp,
    "follow-ups": journey.tasks.length + journey.visits.length,
  } satisfies Record<TimelineFilter, number | null>;
}
