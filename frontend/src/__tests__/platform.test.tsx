import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { request, setApiKey, setPlatformKey } from "../api/client";
import type { PlatformOverview, PlatformWorkspaceDetail, SupportAccess, Tracing } from "../api/platform";
import { SessionProvider } from "../auth/session";
import { ToastProvider } from "../components/feedback";
import { routes } from "../router";

const PLATFORM_KEY = "rlp_ab12cd34_secret";
const SUPPORT_KEY = "rl_ef56ab78_support";

const OVERVIEW: PlatformOverview = {
  workspaces: 2,
  suspended: 1,
  balance_inr: "7300.00",
  spend_30d_inr: "1200.00",
  cost_30d_inr: "800.00",
  margin_30d_inr: "400.00",
  calls_30d: 240,
  contacts: 900,
  controls: {
    calls_paused: true,
    whatsapp_paused: false,
    reason: "Carrier outage",
    updated_at: "2026-12-15T10:00:00Z",
    updated_by: "platform:x",
  },
  health: {
    version: "0.1.0",
    database: "ok",
    cache: "off",
    jobs_due: 0,
    jobs_overdue: 0,
    jobs_stuck: 0,
    jobs_failed_24h: 0,
    calls_24h: 10,
    call_failures_24h: 0,
    messages_24h: 4,
    message_failures_24h: 0,
    webhooks_disabled: 0,
    runs_running: 1,
    runs_paused: 0,
  },
  low_balance: [],
};

const WORKSPACE: PlatformWorkspaceDetail = {
  id: "w1",
  name: "Greenfield Academy",
  plan: "pilot",
  created_at: "2026-12-01T00:00:00Z",
  status: "active",
  suspended_reason: null,
  suspended_at: null,
  balance_inr: "5000.00",
  spend_30d_inr: "0.00",
  cost_30d_inr: "0.00",
  contacts: 5,
  campaigns: 1,
  running_campaigns: 0,
  calls_30d: 0,
  last_call_at: null,
  regulated_entity: false,
  a2p_declaration_ref: null,
  timezone: "Asia/Kolkata",
  voice_rate_inr_per_minute: "5",
  keys: [],
  credit_entries: [],
  log: [],
};

type Route = (init: RequestInit | undefined) => unknown;

function serve(handlers: Record<string, Route>) {
  const calls: { key: string; auth: string | null; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.split("?")[0];
      const key = `${init?.method ?? "GET"} ${path}`;
      const headers = (init?.headers ?? {}) as Record<string, string>;
      calls.push({
        key,
        auth: headers.Authorization ?? null,
        body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
      });
      const route = handlers[key];
      if (!route) return new Response(JSON.stringify({ error: { code: "not_found", message: key } }), { status: 404 });
      return new Response(JSON.stringify(route(init)), { status: key.startsWith("POST") ? 201 : 200 });
    }),
  );
  return calls;
}

function renderApp(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <QueryClientProvider client={client}>
      <SessionProvider>
        <ToastProvider>
          <RouterProvider router={router} />
        </ToastProvider>
      </SessionProvider>
    </QueryClientProvider>,
  );
  return router;
}

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
  setApiKey(null);
  setPlatformKey(null);
});

describe("Keys", () => {
  it("signs workspace requests with the workspace key and platform requests with the platform key", async () => {
    const calls = serve({ "GET /v1/workspace": () => ({}), "GET /v1/platform/me": () => ({}) });
    setApiKey("rl_workspace_key");
    setPlatformKey(PLATFORM_KEY);
    await request("/v1/workspace");
    await request("/v1/platform/me", { key: "platform" });
    expect(calls.map((c) => c.auth)).toEqual(["Bearer rl_workspace_key", `Bearer ${PLATFORM_KEY}`]);
  });
});

describe("Platform admin", () => {
  it("signs in with a platform key and lands on the platform, never a workspace", async () => {
    serve({
      "GET /v1/platform/me": () => ({ id: "a1", name: "Asha" }),
      "GET /v1/platform/overview": () => OVERVIEW,
      "GET /v1/platform/audit": () => [],
    });
    const user = userEvent.setup();
    const router = renderApp("/");
    await user.type(await screen.findByLabelText("API key"), PLATFORM_KEY);
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("heading", { name: "Platform", level: 1 })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/platform");
    expect(screen.getByText("Paused across the platform")).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Main" })).not.toBeInTheDocument();
    expect(sessionStorage.getItem("reachloop.platform_key")).toBe(PLATFORM_KEY);
  });

  it("opens a workspace as its owner only with a reason, and shows that it is a support visit", async () => {
    sessionStorage.setItem("reachloop.platform_key", PLATFORM_KEY);
    const access: SupportAccess = {
      key_id: "k9",
      key: SUPPORT_KEY,
      workspace_id: "w1",
      workspace_name: "Greenfield Academy",
      expires_at: new Date(Date.now() + 60 * 60_000).toISOString(),
    };
    const calls = serve({
      "GET /v1/platform/me": () => ({ id: "a1", name: "Asha" }),
      "GET /v1/platform/overview": () => OVERVIEW,
      "GET /v1/platform/workspaces/w1": () => WORKSPACE,
      "POST /v1/platform/workspaces/w1/access": () => access,
      "POST /v1/platform/workspaces/w1/keys/k9/revoke": () => ({}),
      "GET /v1/workspace": () => ({ id: "w1", name: "Greenfield Academy", plan: "pilot" }),
    });
    const user = userEvent.setup();
    const router = renderApp("/platform/workspaces/w1");

    await user.click(await screen.findByRole("button", { name: "Open as owner" }));
    const open = screen.getByRole("button", { name: "Open workspace" });
    expect(open).toBeDisabled();
    await user.type(screen.getByLabelText("Reason"), "Ticket 4411: will not publish");
    await user.click(open);

    expect(await screen.findByText(/as its owner\. Everything you do is in its log/)).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/");
    const sent = calls.find((c) => c.key === "POST /v1/platform/workspaces/w1/access");
    expect(sent?.body).toEqual({ reason: "Ticket 4411: will not publish", minutes: 60 });
    expect(calls.find((c) => c.key === "GET /v1/workspace")?.auth).toBe(`Bearer ${SUPPORT_KEY}`);

    // Ending the visit revokes the support key and returns to the workspace's platform page.
    await user.click(screen.getByRole("button", { name: "End and return to the platform" }));
    expect(await screen.findByRole("button", { name: "Open as owner" })).toBeInTheDocument();
    expect(calls.some((c) => c.key === "POST /v1/platform/workspaces/w1/keys/k9/revoke")).toBe(true);
    expect(sessionStorage.getItem("reachloop.api_key")).toBeNull();
  });

  it("switches language-model tracing off and on from Controls & health", async () => {
    sessionStorage.setItem("reachloop.platform_key", PLATFORM_KEY);
    let tracing: Tracing = {
      enabled_in_env: true,
      configured: true,
      host: "us.cloud.langfuse.com",
      capture_content: false,
      switch_on: true,
      active: true,
      updated_at: "2026-12-16T10:00:00Z",
      updated_by: null,
    };
    const calls = serve({
      "GET /v1/platform/me": () => ({ id: "a1", name: "Asha" }),
      "GET /v1/platform/overview": () => OVERVIEW,
      "GET /v1/platform/health": () => OVERVIEW.health,
      "GET /v1/platform/tracing": () => tracing,
      "PUT /v1/platform/tracing": (init) => {
        const enabled = (JSON.parse(init?.body as string) as { enabled: boolean }).enabled;
        tracing = { ...tracing, switch_on: enabled, active: enabled };
        return tracing;
      },
    });
    const user = userEvent.setup();
    renderApp("/platform/controls");

    expect(
      await screen.findByText(/Sending to us\.cloud\.langfuse\.com: .*Never what people said\./),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Switch off" }));
    expect(await screen.findByRole("button", { name: "Switch on" })).toBeInTheDocument();
    expect(screen.getByText(/Switched off here/)).toBeInTheDocument();
    expect(calls.find((c) => c.key === "PUT /v1/platform/tracing")?.body).toEqual({ enabled: false });
  });

  it("offers no tracing switch when the servers' settings turn Langfuse off", async () => {
    sessionStorage.setItem("reachloop.platform_key", PLATFORM_KEY);
    serve({
      "GET /v1/platform/me": () => ({ id: "a1", name: "Asha" }),
      "GET /v1/platform/overview": () => OVERVIEW,
      "GET /v1/platform/health": () => OVERVIEW.health,
      "GET /v1/platform/tracing": (): Tracing => ({
        enabled_in_env: false,
        configured: true,
        host: "us.cloud.langfuse.com",
        capture_content: false,
        switch_on: true,
        active: false,
        updated_at: "2026-12-16T10:00:00Z",
        updated_by: null,
      }),
    });
    renderApp("/platform/controls");

    expect(await screen.findByText(/REACHLOOP_LANGFUSE_ENABLED=false/)).toBeInTheDocument();
    expect(screen.getByText("Not available")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Switch (on|off)/ })).not.toBeInTheDocument();
  });
});
