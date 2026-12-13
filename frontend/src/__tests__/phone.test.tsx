import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { CampaignDetail, InboundLine, TestCallSetup } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { CampaignPhone } from "../pages/campaigns/CampaignPhone";

const CAMPAIGN = { id: "c1", name: "2027-28 intake" } as CampaignDetail;
const OFF: InboundLine = {
  number_e164: "+918064271393",
  calling_configured: true,
  held_elsewhere: false,
  enabled: false,
  source_campaign_id: null,
  source_campaign_name: null,
  answer_campaign_id: null,
  version: null,
  enabled_by: null,
  updated_at: null,
};
const ON: InboundLine = {
  ...OFF,
  enabled: true,
  source_campaign_id: "c1",
  source_campaign_name: "2027-28 intake",
  answer_campaign_id: "c1-inbound",
  version: 1,
  enabled_by: "api_key:k1",
  updated_at: "2026-12-09T05:30:00Z",
};
const SETUP: TestCallSetup = {
  available: true,
  reason: null,
  from_number: "+918064271393",
  phones: [
    { index: 0, masked: "+91 ******0098" },
    { index: 1, masked: "+91 ******0099" },
  ],
};

type Route = (init: RequestInit | undefined) => unknown;

function serve(routes: Record<string, Route>) {
  const calls: { key: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${url}`;
      calls.push({ key, body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined });
      const route = routes[key];
      if (!route) return new Response(JSON.stringify({ error: { code: "not_found", message: key } }), { status: 404 });
      return new Response(JSON.stringify(route(init)), { status: 200 });
    }),
  );
  return calls;
}

function renderPhone() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter>
          <CampaignPhone campaign={CAMPAIGN} />
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => vi.unstubAllGlobals());

describe("Phone tab", () => {
  it("switches incoming calls on with this campaign, after a confirmation", async () => {
    const user = userEvent.setup();
    const calls = serve({
      "GET /v1/inbound-line": () => OFF,
      "PUT /v1/inbound-line": () => ON,
      "GET /v1/test-calls": () => SETUP,
    });
    renderPhone();

    expect(await screen.findByText("Not answering")).toBeTruthy();
    expect(screen.getByText("+918064271393", { selector: "strong" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Answer calls with this campaign" }));
    const dialog = screen.getByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Answer calls" }));

    expect(await screen.findByText(/Answering with this campaign/)).toBeTruthy();
    expect(calls.find((c) => c.key === "PUT /v1/inbound-line")?.body).toEqual({ campaign_id: "c1" });
    expect(screen.getByRole("button", { name: "Stop answering" })).toBeTruthy();
    expect(screen.getByRole("link", { name: "See incoming calls" }).getAttribute("href")).toBe("/campaigns/c1-inbound");
  });

  it("rings the chosen team phone and links to the call", async () => {
    const user = userEvent.setup();
    const calls = serve({
      "GET /v1/inbound-line": () => OFF,
      "GET /v1/test-calls": () => SETUP,
      "POST /v1/campaigns/c1/test-calls": () => ({
        attempt_id: "a1",
        test_campaign_id: "c1-test",
        version: 1,
        to_masked: "+91 ******0099",
      }),
    });
    renderPhone();

    await user.selectOptions(await screen.findByLabelText("Ring"), "1");
    await user.click(screen.getByRole("button", { name: "Ring my phone" }));

    expect(await screen.findByRole("link", { name: "the call's page" })).toBeTruthy();
    expect(calls.find((c) => c.key === "POST /v1/campaigns/c1/test-calls")?.body).toEqual({
      phone_index: 1,
      name: null,
    });
  });

  it("says why test calls are not available", async () => {
    serve({
      "GET /v1/inbound-line": () => ({ ...OFF, number_e164: null }),
      "GET /v1/test-calls": () => ({ ...SETUP, available: false, reason: "No team phones are listed." }),
    });
    renderPhone();
    expect(await screen.findByText("No team phones are listed.")).toBeTruthy();
    expect(await screen.findByText("No phone number yet")).toBeTruthy();
  });
});
