import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { Counsellor, LeadSource } from "../api/growth";
import { ToastProvider } from "../components/feedback";
import { Settings } from "../pages/Settings";

type Route = (body: unknown) => unknown;

function serve(routes: Record<string, Route>) {
  const calls: { key: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const key = `${init?.method ?? "GET"} ${url.split("?")[0]}`;
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
      calls.push({ key, body });
      const route = routes[key];
      if (!route) return new Response(JSON.stringify({ error: { code: "not_found", message: key } }), { status: 404 });
      return new Response(JSON.stringify(route(body)), { status: 200 });
    }),
  );
  return calls;
}

function renderSettings(tab: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={[`/settings?tab=${tab}`]}>
          <Settings />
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

const CAMPAIGN = { id: "c1", name: "Admission 2026-2027", status: "running" };

describe("Lead sources", () => {
  it("shows a new source's token once, with how to send enquiries", async () => {
    const user = userEvent.setup();
    const created: LeadSource = {
      id: "s1",
      campaign_id: "c1",
      name: "Website enquiry form",
      kind: "webhook",
      token_prefix: "rllead_ab12",
      meta_page_id: null,
      meta_form_ids: [],
      status: "active",
      lead_count: 0,
      last_lead_at: null,
      created_by: "Owner key",
      created_at: "2026-12-15T05:30:00Z",
      token: "rllead_ab12secret",
    };
    let sources: LeadSource[] = [];
    const calls = serve({
      "GET /v1/lead-sources": () => sources,
      "GET /v1/campaigns": () => [CAMPAIGN],
      "POST /v1/lead-sources": () => {
        sources = [{ ...created, token: null }];
        return created;
      },
    });
    renderSettings("leads");

    expect(await screen.findByText("No lead sources yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add lead source" }));
    const form = screen.getByRole("dialog", { name: "Add a lead source" });
    await user.selectOptions(within(form).getByLabelText("Enquiries go to"), "c1");
    await user.click(within(form).getByRole("button", { name: "Add" }));

    const reveal = await screen.findByRole("dialog", { name: "Copy the token now" });
    expect(within(reveal).getByLabelText("Token")).toHaveValue("rllead_ab12secret");
    expect(within(reveal).getByText(/Authorization: Bearer rllead_ab12secret/)).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /v1/lead-sources")?.body).toMatchObject({
      campaign_id: "c1",
      kind: "webhook",
      meta_page_id: null,
    });

    await user.click(within(reveal).getByRole("button", { name: "I have copied it" }));
    expect(await screen.findByText("rllead_ab12…", { exact: false })).toBeInTheDocument();
    expect(screen.queryByText(/rllead_ab12secret/)).not.toBeInTheDocument();
  });
});

describe("Counsellors", () => {
  it("adds a counsellor linked to the key they sign in with", async () => {
    const user = userEvent.setup();
    let counsellors: Counsellor[] = [];
    const calls = serve({
      "GET /v1/counsellors": () => counsellors,
      "GET /v1/console-keys": () => [
        { id: "k1", name: "Anita's key", key_prefix: "rl_ab", role: "counsellor", created_at: "2026-12-15T05:30:00Z" },
      ],
      "GET /v1/growth-settings": () => ({
        minutes_per_connected_call: 6,
        minutes_per_unanswered_dial: 1,
        minutes_per_whatsapp_conversation: 4,
        counsellor_hourly_cost_inr: 250,
        baseline_cost_per_admission_inr: null,
        auto_assign_hot_leads: true,
      }),
      "POST /v1/counsellors": (body) => {
        const made = { id: "n1", active: true, families: 0, open_tasks: 0, created_at: "", ...(body as object) };
        counsellors = [made as Counsellor];
        return made;
      },
    });
    renderSettings("growth");

    expect(await screen.findByText("No counsellors yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Add counsellor" }));
    const form = screen.getByRole("dialog", { name: "Add a counsellor" });
    await user.type(within(form).getByLabelText("Name"), "Anita");
    await user.selectOptions(within(form).getByLabelText(/Console key/), "k1");
    await user.click(within(form).getByRole("button", { name: "Add" }));

    expect(await screen.findByText("Anita")).toBeInTheDocument();
    expect(calls.find((c) => c.key === "POST /v1/counsellors")?.body).toEqual({ name: "Anita", api_key_id: "k1" });
    // The value-report assumptions load beside it.
    expect(screen.getByLabelText("What a counsellor hour costs (₹)")).toHaveValue(250);
  });
});
