import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { ContactJourney, Conversation, JourneyPage, JourneyRow, Transcript } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { buildTimeline, milestones, timelineCounts } from "../lib/journey";
import { People } from "../pages/people/People";
import { axeViolations } from "./axe";

const ROW: JourneyRow = {
  contact_id: "p1",
  name: "Ramesh Nair",
  phone_masked: "******0001",
  language: "en-IN",
  opted_out: false,
  lead_score: 75,
  lead_tier: "hot",
  admission_stage: null,
  counsellor_id: "k1",
  counsellor_name: "Priya",
  campaign_id: "c1",
  campaign_name: "2027-28 intake",
  status: "done",
  final_outcome: "lead",
  callback_at: null,
  added_at: "2026-12-07T04:00:00Z",
  calls: 2,
  reached: true,
  last_call_at: "2026-12-08T05:30:00Z",
  latest_outcome: "lead",
  latest_outcome_status: "valid",
  messages: 2,
  failed_messages: 1,
  replied: true,
  visit_at: null,
  open_tasks: 1,
  stage: "replied",
  last_activity_at: "2026-12-08T06:00:00Z",
};

const JOURNEY: ContactJourney = {
  contact: {
    id: "p1",
    name: "Ramesh Nair",
    phone_masked: "******0001",
    language: "en-IN",
    subject_is_minor: true,
    enquiry_at: "2026-12-06T00:00:00Z",
    enquiry_source: "Website form",
    fields: { student_name: "Ananya", grade: "Grade 6" },
    opted_out_at: null,
    invalid_reason: null,
    created_at: "2026-12-07T04:00:00Z",
    lead_score: 75,
    lead_tier: "hot",
    lead_score_reasons: [{ points: 35, reason: "Hot lead on the last call" }],
    lead_scored_at: "2026-12-08T06:00:00Z",
    admission_stage: null,
    admission_stage_on: null,
    counsellor_id: "k1",
    counsellor_name: "Priya",
  },
  journeys: [ROW],
  calls: [
    {
      id: "a1",
      campaign_id: "c1",
      direction: "outbound",
      attempt_no: 1,
      band: "morning",
      system_outcome: "no_answer",
      started_at: "2026-12-07T05:00:00Z",
      answered_at: null,
      ended_at: "2026-12-07T05:00:40Z",
      duration_seconds: null,
      has_transcript: false,
      turn_count: null,
      opening_language: null,
      outcome: null,
    },
    {
      id: "a2",
      campaign_id: "c1",
      direction: "outbound",
      attempt_no: 2,
      band: "evening",
      system_outcome: "connected",
      started_at: "2026-12-08T05:30:00Z",
      answered_at: "2026-12-08T05:30:05Z",
      ended_at: "2026-12-08T05:32:35Z",
      duration_seconds: 150,
      has_transcript: true,
      turn_count: 2,
      opening_language: "en-IN",
      outcome: {
        id: "o1",
        label: "lead",
        sub_label: "hot",
        summary: "Wants to visit on Saturday with his wife.",
        next_action: "confirm_visit",
        validation_status: "valid",
        confidence: 0.92,
      },
    },
  ],
  messages: [
    {
      id: "m1",
      campaign_id: "c1",
      kind: "template",
      template_name: "visit_confirmation",
      language: "en-IN",
      status: "read",
      error: null,
      created_at: "2026-12-08T05:35:00Z",
      sent_at: "2026-12-08T05:35:00Z",
      delivered_at: "2026-12-08T05:35:02Z",
      read_at: "2026-12-08T05:40:00Z",
      replied_at: null,
    },
    {
      id: "m2",
      campaign_id: "c1",
      kind: "template",
      template_name: "brochure_and_fees",
      language: "en-IN",
      status: "failed",
      error: "template_paused",
      created_at: "2026-12-08T05:36:00Z",
      sent_at: null,
      delivered_at: null,
      read_at: null,
      replied_at: null,
    },
  ],
  tasks: [
    {
      id: "t1",
      campaign_id: "c1",
      kind: "follow_up",
      reason: "Lead (hot): follow up with the contact",
      status: "open",
      due_at: "2026-12-08T05:50:00Z",
      created_at: "2026-12-08T05:35:00Z",
      completed_at: null,
      completed_by: null,
    },
  ],
  visits: [],
};

const CONVERSATION: Conversation = {
  contact_id: "p1",
  assistant_paused: false,
  assistant_paused_at: null,
  assistant_paused_by: null,
  whatsapp_window_open: true,
  last_inbound_at: "2026-12-08T06:00:00Z",
  memory: {
    summary: "Parent of a Grade 6 applicant, visiting Saturday.",
    facts: [{ name: "Grade", value: "Grade 6" }],
    asked_about: ["fees"],
    open_items: [{ item: "Send the fee sheet", owner: "whatsapp" }],
    next_step: "Remind them the day before",
  },
  memory_version: 3,
  turns: [
    {
      at: "2026-12-08T05:32:35Z",
      channel: "call",
      speaker: "agent",
      kind: "call",
      text: "Lead (hot): wants to visit",
      call_attempt_id: "a2",
      message_id: null,
      message_status: null,
    },
    {
      at: "2026-12-08T05:35:00Z",
      channel: "whatsapp",
      speaker: "system",
      kind: "template",
      text: "Your visit is confirmed for Sat 12 Dec, 10:30 AM.",
      call_attempt_id: null,
      message_id: "m1",
      message_status: "read",
    },
    {
      at: "2026-12-08T06:00:00Z",
      channel: "whatsapp",
      speaker: "person",
      kind: "text",
      text: "Thank you, is there parking?",
      call_attempt_id: null,
      message_id: null,
      message_status: null,
    },
    {
      at: "2026-12-08T06:00:05Z",
      channel: "whatsapp",
      speaker: "assistant",
      kind: "reply",
      text: "Yes, parking is free inside the campus.",
      call_attempt_id: null,
      message_id: null,
      message_status: null,
    },
  ],
};

const TRANSCRIPT: Transcript = {
  schema_version: 1,
  call_attempt_id: "a2",
  started_at: "2026-12-08T05:30:05Z",
  ended_at: "2026-12-08T05:32:35Z",
  opening_language: "en-IN",
  end_reason: "agent_end_call",
  turns: [
    {
      speaker: "agent",
      text: "Hello, this is Asha from Greenfield Academy.",
      language: "en-IN",
      started_at: null,
      ended_at: null,
      interrupted: false,
    },
    {
      speaker: "caller",
      text: "Yes, we would like to visit on Saturday.",
      language: "en-IN",
      started_at: null,
      ended_at: null,
      interrupted: false,
    },
  ],
  tool_calls: [],
};

describe("journey timeline", () => {
  it("puts everything in order and keeps WhatsApp messages next to each other in one chat", () => {
    const events = buildTimeline(JOURNEY, CONVERSATION);
    expect(events.map((e) => e.type)).toEqual(["added", "call", "call", "task", "chat", "message", "chat"]);
    // The call summary turn is not repeated: the call shows from its own record.
    const chats = events.filter((e) => e.type === "chat");
    expect(chats.flatMap((c) => c.turns.map((t) => t.speaker))).toEqual(["system", "person", "assistant"]);
    // The failed message has no turn, so it gets a line of its own; the read one is in the chat.
    const lines = events.filter((e) => e.type === "message");
    expect(lines.map((e) => e.message.id)).toEqual(["m2"]);
  });

  it("shows each message from its delivery record when the conversation cannot be read", () => {
    const events = buildTimeline(JOURNEY, null, "whatsapp");
    expect(events.map((e) => e.type)).toEqual(["message", "message"]);
    expect(timelineCounts(JOURNEY, null).whatsapp).toBe(2);
    expect(timelineCounts(JOURNEY, CONVERSATION)).toEqual({ all: null, calls: 2, whatsapp: 4, "follow-ups": 1 });
  });

  it("filters to one kind of entry", () => {
    expect(buildTimeline(JOURNEY, CONVERSATION, "calls").map((e) => e.type)).toEqual(["call", "call"]);
    expect(buildTimeline(JOURNEY, CONVERSATION, "follow-ups").map((e) => e.type)).toEqual(["task"]);
  });

  it("marks each step done from the facts, and points it at its entry", () => {
    const steps = milestones(JOURNEY, CONVERSATION);
    expect(steps.map((s) => [s.key, s.done])).toEqual([
      ["added", true],
      ["called", true],
      ["reached", true],
      ["outcome", true],
      ["whatsapp", true],
      ["replied", true],
      ["visit", false],
    ]);
    const byKey = Object.fromEntries(steps.map((s) => [s.key, s]));
    expect(byKey.called!.detail).toBe("2 attempts");
    expect(byKey.reached!.eventId).toBe("event-call-a2");
    expect(byKey.outcome!.detail).toBe("lead");
    expect(byKey.whatsapp!.detail).toBe("1 message"); // the failed one never went out
    expect(byKey.whatsapp!.eventId).toBe("event-turn-m1");
  });
});

// --- The screen ------------------------------------------------------------------------------

function serve(routes: Record<string, () => unknown>) {
  const requested: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
      requested.push(`${init?.method ?? "GET"} ${url}`);
      const route = routes[path];
      if (!route) return new Response(JSON.stringify({ error: { code: "not_found", message: path } }), { status: 404 });
      return new Response(JSON.stringify(route()), { status: 200 });
    }),
  );
  return requested;
}

const PAGE: JourneyPage = {
  items: [ROW, { ...ROW, contact_id: "p2", name: "Leela Menon", phone_masked: "******0002", stage: "called" }],
  total: 2,
  stage_counts: { new: 3, called: 1, reached: 0, messaged: 0, replied: 1, visit_booked: 0 },
};

function renderPeople(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([{ path: "/people/:contactId?", Component: People }], { initialEntries: [path] });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const scrolled = vi.fn<(options?: ScrollIntoViewOptions) => void>();

beforeAll(() => {
  Element.prototype.scrollIntoView = scrolled;
});

afterEach(() => vi.unstubAllGlobals());

describe("People screen", () => {
  it("lists people with their step and filters by step", async () => {
    const user = userEvent.setup();
    const requested = serve({ "GET /v1/contacts": () => PAGE, "GET /v1/campaigns": () => [] });
    const { container } = renderPeople("/people");

    expect(await screen.findByText("Ramesh Nair")).toBeTruthy();
    expect(screen.getByText("Leela Menon")).toBeTruthy();
    const steps = screen.getByRole("group", { name: "Step reached" });
    expect(within(steps).getByRole("button", { name: /All\s*5/ })).toHaveAttribute("aria-pressed", "true");

    await user.click(within(steps).getByRole("button", { name: /Called\s*1/ }));
    expect(within(steps).getByRole("button", { name: /Called\s*1/ })).toHaveAttribute("aria-pressed", "true");
    expect(requested.some((r) => r.includes("stage=called"))).toBe(true);
    expect(await axeViolations(container)).toEqual([]);
  });

  it("lists one funnel group from a campaign's results, and can show everyone again", async () => {
    const user = userEvent.setup();
    const requested = serve({
      "GET /v1/contacts": () => PAGE,
      "GET /v1/campaigns": () => [{ id: "c1", name: "Admissions 2027" }],
    });
    const { container } = renderPeople("/people?campaign=c1&funnel=missed_visit");

    expect(await screen.findByText("Missed the visit, not rebooked")).toBeTruthy();
    expect(await screen.findByText("From the results of Admissions 2027")).toBeTruthy();
    expect(requested.some((r) => r.includes("campaign_id=c1") && r.includes("funnel_group=missed_visit"))).toBe(true);
    expect(await axeViolations(container)).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Show everyone" }));
    expect(screen.queryByText("Missed the visit, not rebooked")).toBeNull();
    expect(requested.at(-1)).not.toContain("funnel_group");
  });

  it("ignores a funnel group it does not know, or one without its campaign", async () => {
    const requested = serve({ "GET /v1/contacts": () => PAGE, "GET /v1/campaigns": () => [] });
    renderPeople("/people?funnel=missed_visit");
    expect(await screen.findByText("Ramesh Nair")).toBeTruthy();
    expect(requested.some((r) => r.includes("funnel_group"))).toBe(false);
  });

  it("opens a journey: steps, calls, the WhatsApp chat and a transcript on request", async () => {
    const user = userEvent.setup();
    const requested = serve({
      "GET /v1/contacts": () => PAGE,
      "GET /v1/campaigns": () => [],
      "GET /v1/contacts/p1": () => JOURNEY,
      "GET /v1/contacts/p1/conversation": () => CONVERSATION,
      "GET /v1/calls/a2/transcript": () => TRANSCRIPT,
    });
    const { container } = renderPeople("/people/p1");

    expect(await screen.findByRole("heading", { name: "Ramesh Nair" })).toBeTruthy();
    const steps = screen.getByRole("region", { name: "Journey steps" });
    expect(within(steps).getByRole("button", { name: /Replied\s*done/ })).toBeEnabled();
    expect(within(steps).getByRole("button", { name: /Visit\s*not yet/ })).toBeDisabled();

    // The WhatsApp conversation reads as a chat, with what was sent and what came back.
    expect(await screen.findByText("Thank you, is there parking?")).toBeTruthy();
    expect(screen.getByText("Yes, parking is free inside the campus.")).toBeTruthy();
    expect(screen.getByText("Your visit is confirmed for Sat 12 Dec, 10:30 AM.")).toBeTruthy();
    // A message that never went out shows on its own line, with why.
    expect(screen.getByText("brochure_and_fees")).toBeTruthy();
    expect(screen.getByText("Template paused")).toBeTruthy();
    expect(screen.getByText("Wants to visit on Saturday with his wife.")).toBeTruthy();
    expect(screen.getByText("Remind them the day before")).toBeTruthy();

    // Transcripts are audited, so one loads only when asked for.
    expect(requested.some((r) => r.includes("/transcript"))).toBe(false);
    await user.click(screen.getByRole("button", { name: /Show transcript/ }));
    expect(await screen.findByText("Yes, we would like to visit on Saturday.")).toBeTruthy();

    // A view shows one kind of entry.
    await user.click(screen.getByRole("button", { name: /^Calls/ }));
    expect(screen.queryByText("Thank you, is there parking?")).toBeNull();
    expect(screen.getAllByText(/Call attempt/)).toHaveLength(2);

    // A step jumps to its entry.
    await user.click(within(steps).getByRole("button", { name: /Replied\s*done/ }));
    expect(screen.getByText("Thank you, is there parking?")).toBeTruthy();
    expect(scrolled).toHaveBeenCalled();
    expect(await axeViolations(container)).toEqual([]);
  });
});
