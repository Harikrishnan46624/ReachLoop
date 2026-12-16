import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ReasonsReport } from "../api/growth";
import type { CampaignDetail, Funnel, FunnelStep, Returns, WeekResult } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { CampaignResults } from "../pages/campaigns/CampaignResults";
import { axeViolations } from "./axe";

const step = (over: Partial<FunnelStep> & Pick<FunnelStep, "key" | "count">): FunnelStep => ({
  base: null,
  rate: null,
  stuck: 0,
  groups: [],
  cost_per_family_inr: null,
  trusted: true,
  ...over,
});

const RETURNS: Returns = {
  average_fee_inr: "85000.00",
  joined: 2,
  fee_value_inr: "170000.00",
  return_multiple: 17,
  baseline_cost_per_admission_inr: "12000.00",
  saved_vs_baseline_inr: "14000.00",
  trusted: true,
};

const WEEKS: WeekResult[] = Array.from({ length: 8 }, (_, i) => ({
  week_start: `2026-${i < 4 ? "11" : "12"}-${String(i < 4 ? 2 + i * 7 : (i - 4) * 7 + 1).padStart(2, "0")}`,
  talked: i * 3,
  visits_booked: i,
  visited: Math.max(0, i - 2),
  joined: i === 7 ? 2 : 0,
  spend_inr: `${i * 1000}.00`,
  per_visit_booked_inr: i ? "1000.00" : null,
}));

const REASONS: ReasonsReport = {
  days: 365,
  campaign_id: "c1",
  objections: [
    { category: "fees", label: "Fees", count: 12, share: 0.6, examples: [] },
    { category: "distance", label: "Distance or transport", count: 8, share: 0.4, examples: [] },
  ],
  lost: [],
  competitors: [{ name: "City College", mentions: 5 }],
};

const FUNNEL: Funnel = {
  campaign_id: "c1",
  contacts: { total: 200, pending: 60, in_progress: 20, done: 120 },
  calls: {
    attempts: 310,
    contacts_reached: 90,
    reach_rate: 0.45,
    connected_minutes: 140.5,
    system_outcomes: { connected: 90 },
  },
  outcomes: { lead: 70 },
  visits: { booked: 16, visitors: 30, attended: 9, no_show: 3, confirmed: 10, unmarked: 2 },
  admissions: { applied: 5, fee_paid: 3, joined: 2, lost: 0, lost_by_reason: {} },
  completeness: { attendance: 1, admissions: 0.8, trusted_from: 0.7 },
  whatsapp: { messages: 50, by_status: { delivered: 50 } },
  spend_inr: {
    calls: "9000.00",
    whatsapp: "1000.00",
    total: "10000.00",
    per_visit_booked: "625.00",
    per_visit_attended: null,
    per_application: null,
    per_fee_paid: null,
    per_enrolment: "5000.00",
  },
  stages: {
    steps: [
      step({
        key: "listed",
        count: 200,
        stuck: 60,
        groups: [{ key: "not_tried", count: 60 }],
        cost_per_family_inr: "50.00",
      }),
      step({ key: "worked", count: 140, base: 200, rate: 0.7, stuck: 50, groups: [{ key: "not_reached", count: 50 }] }),
      step({
        key: "talked",
        count: 90,
        base: 140,
        rate: 0.643,
        stuck: 30,
        groups: [{ key: "no_interest", count: 30 }],
      }),
      step({
        key: "interested",
        count: 60,
        base: 90,
        rate: 0.667,
        stuck: 44,
        hot: 20,
        hot_no_visit: 8,
        groups: [{ key: "interested_no_visit", count: 44 }],
      }),
      step({
        key: "visit_booked",
        count: 16,
        base: 60,
        rate: 0.267,
        stuck: 7,
        groups: [
          { key: "visit_upcoming", count: 4 },
          { key: "missed_visit", count: 3 },
        ],
      }),
      step({
        key: "visited",
        count: 9,
        base: 12,
        rate: 0.75,
        stuck: 4,
        groups: [{ key: "came_no_application", count: 4 }],
      }),
      step({ key: "applied", count: 5, base: 9, rate: 0.556, stuck: 2, groups: [{ key: "applied_no_fee", count: 2 }] }),
      step({ key: "fee_paid", count: 3, base: 5, rate: 0.6, stuck: 1, groups: [{ key: "paid_not_joined", count: 1 }] }),
      step({ key: "joined", count: 2, base: 3, rate: 0.667, stuck: 2, cost_per_family_inr: "5000.00" }),
    ],
    biggest_drop: "visit_booked",
    min_base_for_drop: 20,
    next_actions: [
      { key: "hot_no_visit", count: 8 },
      { key: "missed_visit", count: 3 },
    ],
  },
  returns: RETURNS,
  weekly: WEEKS,
  savings: {
    first_touch_messages: 0,
    replied_on_whatsapp_no_call: 0,
    whatsapp_only_no_call: 0,
    dead_numbers_stopped: 0,
    never_answering_stopped: 0,
    voicemail_calls_not_charged: 0,
    voicemail_minutes_not_charged: 0,
  },
  experiment: null,
};

function serve(funnel: Funnel = FUNNEL) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = url.split("?")[0] ?? url;
      if (path.endsWith("/analytics")) return new Response(JSON.stringify(funnel), { status: 200 });
      if (path.endsWith("/insights/reasons")) return new Response(JSON.stringify(REASONS), { status: 200 });
      return new Response(JSON.stringify({ error: { code: "not_found", message: path } }), { status: 404 });
    }),
  );
}

afterEach(() => vi.unstubAllGlobals());

function renderResults() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const campaign = { id: "c1", name: "Admissions", current_version: 1 } as unknown as CampaignDetail;
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <CampaignResults campaign={campaign} live={false} />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const card = (title: string) => screen.getByRole("heading", { name: title }).closest("section")!;

describe("Campaign results", () => {
  it("leads with the admission funnel, the biggest drop-off and who is stuck where", async () => {
    serve();
    renderResults();

    const funnel = (await screen.findByRole("heading", { name: "Admission funnel" })).closest("section")!;
    expect(
      within(funnel).getByText("27% of interested families booked a visit. 44 families are waiting at this step."),
    ).toBeInTheDocument();
    const rows = within(funnel).getAllByRole("row");
    // A header row, then one row per step from the list to joined.
    expect(rows).toHaveLength(10);
    const booked = rows.find((r) => within(r).queryByText("Visit booked"))!;
    expect(within(booked).getByText("Biggest drop-off")).toBeInTheDocument();
    // Each stuck note is rendered twice: in its own column, and under the step for small screens.
    // Each opens those families on the People page.
    const missed = within(booked).getAllByRole("link", { name: "3 missed the visit, not rebooked" });
    expect(missed).toHaveLength(2);
    expect(missed[0]).toHaveAttribute("href", "/people?campaign=c1&funnel=missed_visit");
    expect(within(funnel).getAllByText("44 interested, no visit booked, 8 of them hot")).toHaveLength(2);
    expect(within(funnel).getAllByText("60 not tried yet")).toHaveLength(2);

    // What to do next, most urgent first, ending with attendance to mark.
    const next = within(card("Do this next")).getAllByRole("listitem");
    expect(next.map((li) => within(li).getByRole("link").getAttribute("href"))).toEqual([
      "/people?campaign=c1&funnel=hot_no_visit",
      "/people?campaign=c1&funnel=missed_visit",
      "/visits?campaign=c1&unmarked=1",
    ]);

    // Why families say no, from this campaign's calls.
    const why = card("Why families say no");
    expect(await within(why).findByText("Fees")).toBeInTheDocument();
    expect(within(why).getByText("City College")).toBeInTheDocument();

    // The return on spend, and against the old cost per admission.
    const ret = card("Return on spend");
    expect(within(ret).getByText("17×")).toBeInTheDocument();
    expect(within(ret).getByText(/would have cost ₹14,000\.00 more than this campaign spent/)).toBeInTheDocument();

    // Eight weeks, the last one so far.
    const weeks = within(card("Week by week")).getAllByRole("row");
    expect(weeks).toHaveLength(9);
    expect(within(weeks[8]!).getByText("so far")).toBeInTheDocument();

    // The operational detail sits in a closed section below the results.
    const running = screen.getByText("How the campaign is running").closest("details")!;
    expect(running).not.toHaveAttribute("open");
    expect(within(running).getByRole("heading", { name: "Call attempts by result" })).toBeInTheDocument();
    expect(await axeViolations(document.body)).toEqual([]);
  });

  it("asks for the average fee before it can show a return", async () => {
    serve({ ...FUNNEL, returns: { ...RETURNS, average_fee_inr: null, fee_value_inr: null, return_multiple: null } });
    renderResults();
    await screen.findByRole("heading", { name: "Admission funnel" });
    const set = within(card("Return on spend")).getByRole("link", { name: "Set the average fee" });
    expect(set).toHaveAttribute("href", "/settings?tab=growth");
  });
});
