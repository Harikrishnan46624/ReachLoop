import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { createMemoryRouter, Link, Outlet, RouterProvider, useSearchParams, type RouteObject } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SessionProvider } from "../auth/session";
import { ToastProvider } from "../components/feedback";
import { RouteError } from "../components/RouteError";
import { UnsavedChangesGuard, useUnsavedChanges } from "../components/unsaved";
import { routes } from "../router";

function Editor() {
  const [dirty, setDirty] = useState(false);
  const [, setParams] = useSearchParams();
  useUnsavedChanges(dirty);
  return (
    <>
      <label>
        <input type="checkbox" checked={dirty} onChange={(e) => setDirty(e.target.checked)} /> Edited
      </label>
      <Link to="/elsewhere">Elsewhere</Link>
      <button onClick={() => setParams({ tab: "history" })}>History tab</button>
    </>
  );
}

function renderGuarded() {
  const router = createMemoryRouter(
    [
      {
        element: (
          <UnsavedChangesGuard>
            <Outlet />
          </UnsavedChangesGuard>
        ),
        children: [
          { path: "/edit", Component: Editor },
          { path: "/elsewhere", element: <h1>Elsewhere</h1> },
        ],
      },
    ],
    { initialEntries: ["/edit"] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("Unsaved changes", () => {
  it("lets a clean form go without asking", async () => {
    const user = userEvent.setup();
    const router = renderGuarded();
    await user.click(screen.getByRole("link", { name: "Elsewhere" }));
    expect(router.state.location.pathname).toBe("/elsewhere");
  });

  it("asks before leaving with unsaved edits, and stays if the person cancels", async () => {
    const user = userEvent.setup();
    const router = renderGuarded();
    await user.click(screen.getByLabelText("Edited"));
    await user.click(screen.getByRole("link", { name: "Elsewhere" }));

    expect(screen.getByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(router.state.location.pathname).toBe("/edit");
    expect(screen.getByLabelText("Edited")).toBeChecked();

    await user.click(screen.getByRole("link", { name: "Elsewhere" }));
    await user.click(screen.getByRole("button", { name: "Leave and discard" }));
    expect(router.state.location.pathname).toBe("/elsewhere");
  });

  it("also asks before switching to another tab of the same screen", async () => {
    const user = userEvent.setup();
    const router = renderGuarded();
    await user.click(screen.getByLabelText("Edited"));
    await user.click(screen.getByRole("button", { name: "History tab" }));
    expect(screen.getByRole("dialog", { name: "Leave without saving?" })).toBeInTheDocument();
    expect(router.state.location.search).toBe("");
  });

  it("warns before the browser tab closes only while there are unsaved edits", async () => {
    const user = userEvent.setup();
    renderGuarded();
    const unload = () => {
      const event = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented;
    };
    expect(unload()).toBe(false);
    await user.click(screen.getByLabelText("Edited"));
    expect(unload()).toBe(true);
    await user.click(screen.getByLabelText("Edited"));
    expect(unload()).toBe(false);
  });
});

function Boom({ error }: { error: Error }): never {
  throw error;
}

function renderFailing(error: Error) {
  const failing: RouteObject[] = [{ path: "/", element: <Boom error={error} />, ErrorBoundary: RouteError }];
  render(<RouterProvider router={createMemoryRouter(failing)} />);
}

describe("Route errors", () => {
  beforeEach(() => vi.spyOn(console, "error").mockImplementation(() => {}));
  afterEach(() => vi.restoreAllMocks());

  it("shows a recoverable message instead of a blank page", () => {
    renderFailing(new TypeError("Cannot read properties of undefined (reading 'facts')"));
    expect(screen.getByRole("heading", { name: "This screen hit a problem" })).toBeInTheDocument();
    expect(screen.getByText(/reading 'facts'/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to the overview" })).toHaveAttribute("href", "/");
    expect(document.title).toBe("Something went wrong · ReachLoop");
  });

  it("explains a screen whose code changed in a deploy", () => {
    renderFailing(new TypeError("Failed to fetch dynamically imported module: /assets/Settings-abc123.js"));
    expect(screen.getByRole("heading", { name: "A new version of ReachLoop is available" })).toBeInTheDocument();
  });
});

describe("App routes", () => {
  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify([]), { status: 200 })),
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    sessionStorage.clear();
  });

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

  it("shows the sign-in form at any address while signed out", async () => {
    renderApp("/campaigns/c1?tab=setup");
    expect(await screen.findByRole("heading", { name: "Sign in to your workspace" })).toBeInTheDocument();
    expect(document.title).toBe("Sign in · ReachLoop");
  });

  it("loads a screen's code on demand and names the tab after it", async () => {
    sessionStorage.setItem("reachloop.api_key", "rl_test_key_123456");
    renderApp("/knowledge");
    expect(await screen.findByRole("heading", { level: 1, name: "Knowledge" })).toBeInTheDocument();
    await waitFor(() => expect(document.title).toBe("Knowledge · ReachLoop"));
    expect(screen.getByRole("link", { name: "Skip to main content" })).toHaveAttribute("href", "#main");
  });

  it("answers an unknown address inside the layout", async () => {
    sessionStorage.setItem("reachloop.api_key", "rl_test_key_123456");
    renderApp("/no-such-screen");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument();
  });
});
