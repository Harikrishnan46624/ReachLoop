import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { PlatformCallerId, WhatsAppNumber } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { Settings } from "../pages/Settings";

const PLATFORM: WhatsAppNumber = {
  source: "platform",
  display_number: "+91 98100 00000",
  sending: true,
  receiving_replies: true,
  platform_display_number: "+91 98100 00000",
  own_account: null,
};
const OWN: WhatsAppNumber = {
  ...PLATFORM,
  source: "own",
  display_number: "+91 98470 00001",
  own_account: {
    id: "a1",
    phone_number_id: "2065550002",
    waba_id: "2000002",
    display_number: "+91 98470 00001",
    status: "active",
    updated_at: "2026-12-08T05:30:00Z",
  },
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
  // jsdom has no modal dialogs; the confirm dialog only needs open and close.
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => vi.unstubAllGlobals());

describe("WhatsApp number", () => {
  it("uses ReachLoop's number until the workspace connects its own, and can go back", async () => {
    const user = userEvent.setup();
    const calls = serve({
      "GET /v1/whatsapp-number": () => PLATFORM,
      "GET /v1/whatsapp-templates": () => [],
      "PUT /v1/whatsapp-account": () => OWN,
      "DELETE /v1/whatsapp-account": () => PLATFORM,
    });
    renderSettings("whatsapp");

    expect(await screen.findByText("ReachLoop's")).toBeInTheDocument();
    expect(screen.getByText("+91 98100 00000")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Use your own number" }));
    await user.type(screen.getByLabelText("Display number"), "+91 98470 00001");
    await user.type(screen.getByLabelText(/Phone number ID/), "2065550002");
    await user.type(screen.getByLabelText("WhatsApp Business account ID"), "2000002");
    await user.type(screen.getByLabelText(/Access token/), "EAAG-own-token-0123456789");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(await screen.findByText("Your own")).toBeInTheDocument();
    expect(screen.getAllByText("+91 98470 00001").length).toBeGreaterThan(0);
    const put = calls.find((c) => c.key === "PUT /v1/whatsapp-account");
    expect(put?.body).toEqual({
      phone_number_id: "2065550002",
      waba_id: "2000002",
      display_number: "+91 98470 00001",
      access_token: "EAAG-own-token-0123456789",
    });

    await user.click(screen.getByRole("button", { name: "Use ReachLoop's number" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Use ReachLoop's number" }));
    expect(await screen.findByText("ReachLoop's")).toBeInTheDocument();
    expect(calls.some((c) => c.key === "DELETE /v1/whatsapp-account")).toBe(true);
  });
});

describe("Caller IDs", () => {
  const platform: PlatformCallerId = {
    number_e164: "+911409876543",
    series: "140",
    declared: true,
    any_series: false,
    trunks_configured: true,
  };
  const workspace = { id: "w", name: "Greenfield", plan: "pilot", regulated_entity: false, a2p_declaration_ref: "A" };

  it("says campaigns without a caller ID call from ReachLoop's number", async () => {
    serve({
      "GET /v1/workspace": () => workspace,
      "GET /v1/caller-ids": () => [],
      "GET /v1/platform-caller-id": () => platform,
    });
    renderSettings("compliance");
    expect(await screen.findByText("+911409876543")).toBeInTheDocument();
    expect(screen.getByText(/attaches none of your caller IDs calls from ReachLoop's number/)).toBeInTheDocument();
  });

  it("asks for a number of your own while ReachLoop has none", async () => {
    serve({
      "GET /v1/workspace": () => workspace,
      "GET /v1/caller-ids": () => [],
      "GET /v1/platform-caller-id": () => ({ ...platform, number_e164: null, series: null, declared: false }),
    });
    renderSettings("compliance");
    expect(await screen.findByText(/calling number is not set up yet/)).toBeInTheDocument();
  });
});
