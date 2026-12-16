import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { DataAccessCatalogue, DataKey } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { Settings } from "../pages/Settings";
import { axeViolations } from "./axe";

const CATALOGUE: DataAccessCatalogue = {
  scopes: [
    { scope: "contacts:read", description: "Contacts with masked phones.", sensitive: false, needs: null },
    { scope: "contacts:phone", description: "Full phone numbers. Audited.", sensitive: true, needs: "contacts:read" },
    { scope: "calls:read", description: "Calls and outcomes.", sensitive: false, needs: null },
  ],
  event_types: [
    { type: "contact.created", scope: "contacts:read", description: "A contact was added." },
    { type: "call.completed", scope: "calls:read", description: "A call ended." },
  ],
  max_key_days: 365,
  data_api_url: "https://api.reachloop.test/v1/data",
};

const KEY: DataKey = {
  id: "k1",
  name: "CRM sync",
  purpose: "Nightly sync into our CRM",
  prefix: "rld_ab12cd34",
  scopes: ["contacts:read"],
  sensitive: false,
  allowed_cidrs: [],
  status: "active",
  expires_at: "2027-03-15T00:00:00Z",
  last_used_at: null,
  created_by: "api_key:x",
  created_at: "2026-12-15T00:00:00Z",
  revoked_at: null,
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
      return new Response(JSON.stringify(route(init)), { status: key.startsWith("POST") ? 201 : 200 });
    }),
  );
  return calls;
}

function renderTab() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <MemoryRouter initialEntries={["/settings?tab=data-sharing"]}>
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

describe("Data sharing", () => {
  it("lists keys without their secret and passes the accessibility check", async () => {
    serve({
      "GET /v1/data-access/catalogue": () => CATALOGUE,
      "GET /v1/data-keys": () => [KEY],
      "GET /v1/webhook-endpoints": () => [],
    });
    const { container } = renderTab();
    expect(await screen.findByText("CRM sync")).toBeInTheDocument();
    expect(screen.getByText("rld_ab12cd34…")).toBeInTheDocument();
    expect(screen.getByText("No webhook endpoints")).toBeInTheDocument();
    expect(await axeViolations(container)).toEqual([]);
  });

  it("adds the base scope with a sensitive one, warns, and shows the new key once", async () => {
    const user = userEvent.setup();
    const calls = serve({
      "GET /v1/data-access/catalogue": () => CATALOGUE,
      "GET /v1/data-keys": () => [],
      "GET /v1/webhook-endpoints": () => [],
      "POST /v1/data-keys": () => ({ ...KEY, scopes: ["contacts:read", "contacts:phone"], key: "rld_ab12cd34_secret" }),
    });
    renderTab();
    await user.click(await screen.findByRole("button", { name: "Create data key" }));
    const dialog = screen.getByRole("dialog");
    await user.type(within(dialog).getByLabelText("Name"), "CRM sync");
    await user.type(within(dialog).getByLabelText(/Purpose/), "Nightly sync into our CRM");
    await user.click(within(dialog).getByRole("checkbox", { name: /contacts:phone/ }));
    expect(within(dialog).getByRole("checkbox", { name: /contacts:read/ })).toBeChecked();
    expect(within(dialog).getByText("This key can read personal data")).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: "Create key" }));
    expect(await within(dialog).findByDisplayValue("rld_ab12cd34_secret")).toBeInTheDocument();
    const create = calls.find((c) => c.key === "POST /v1/data-keys");
    expect(create?.body).toEqual({
      name: "CRM sync",
      purpose: "Nightly sync into our CRM",
      scopes: ["contacts:phone", "contacts:read"],
      expires_in_days: 90,
      allowed_cidrs: [],
    });
  });
});
