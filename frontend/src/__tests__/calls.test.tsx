import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CallPage, CallRow, RetryQueued } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { Calls } from "../pages/Calls";
import { axeViolations } from "./axe";

const ANSWERED: CallRow = {
  id: "a1",
  campaign_id: "c1",
  campaign_name: "2027-28 intake",
  contact_id: "p1",
  contact_name: "Ramesh Nair",
  phone_masked: "******0001",
  direction: "outbound",
  attempt_no: 1,
  band: "morning",
  system_outcome: "connected",
  started_at: "2026-12-08T05:30:00Z",
  answered_at: "2026-12-08T05:30:05Z",
  duration_seconds: 150,
  has_transcript: true,
  turn_count: 12,
  opening_language: "en-IN",
  outcome_id: "o1",
  outcome_label: "lead",
  outcome_sub_label: "hot",
  outcome_summary: "Wants a visit on Saturday.",
  outcome_status: "valid",
  can_retry: false,
  retry_queued: false,
};

const MISSED: CallRow = {
  ...ANSWERED,
  id: "a2",
  contact_id: "p2",
  contact_name: "Leela Menon",
  phone_masked: "******0002",
  attempt_no: 3,
  system_outcome: "no_answer",
  answered_at: null,
  duration_seconds: null,
  has_transcript: false,
  turn_count: null,
  opening_language: null,
  outcome_id: null,
  outcome_label: null,
  outcome_sub_label: null,
  outcome_summary: null,
  outcome_status: null,
  can_retry: true,
};

function serve(routes: Record<string, () => unknown>) {
  const requested: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
      requested.push(path);
      const route = routes[path];
      if (!route) return new Response(JSON.stringify({ error: { code: "not_found", message: path } }), { status: 404 });
      return new Response(JSON.stringify(route()), { status: 200 });
    }),
  );
  return requested;
}

function renderCalls() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter([{ path: "/calls", Component: Calls }], { initialEntries: ["/calls"] });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("Calls screen", () => {
  it("retries an unanswered call, and shows it queued", async () => {
    const user = userEvent.setup();
    let page: CallPage = { items: [ANSWERED, MISSED], total: 2 };
    const queued: RetryQueued = {
      call_id: "a2",
      campaign_id: "c1",
      contact_id: "p2",
      queued_at: "2026-12-08T05:40:00Z",
      campaign_running: false,
    };
    const requested = serve({
      "GET /v1/calls": () => page,
      "GET /v1/campaigns": () => [],
      "POST /v1/calls/a2/retry": () => {
        page = { ...page, items: [ANSWERED, { ...MISSED, can_retry: false, retry_queued: true }] };
        return queued;
      },
    });
    const { container } = renderCalls();

    const retry = await screen.findByRole("button", { name: "Retry the call to Leela Menon" });
    // Only the unanswered call offers it.
    expect(screen.queryByRole("button", { name: "Retry the call to Ramesh Nair" })).toBeNull();
    expect(await axeViolations(container)).toEqual([]);

    await user.click(retry);
    expect(requested).toContain("POST /v1/calls/a2/retry");
    const status = await screen.findByRole("status");
    expect(
      await within(status).findByText(
        "Leela Menon is queued. 2027-28 intake is not calling now, so the call goes out when it starts.",
      ),
    ).toBeTruthy();
    expect(await screen.findByText("Retry queued")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Retry the call/ })).toBeNull();
  });

  it("says why a retry was refused", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const path = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
        if (path === "GET /v1/calls") return new Response(JSON.stringify({ items: [MISSED], total: 1 }));
        if (path === "GET /v1/campaigns") return new Response("[]");
        return new Response(
          JSON.stringify({ error: { code: "opted_out", message: "******0002 asked not to be contacted." } }),
          { status: 409 },
        );
      }),
    );
    renderCalls();

    await user.click(await screen.findByRole("button", { name: "Retry the call to Leela Menon" }));
    expect(await screen.findByText("******0002 asked not to be contacted.")).toBeTruthy();
  });
});
