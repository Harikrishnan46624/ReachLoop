// The setup sections' save flow against a mocked API: each save names the draft revision it was
// edited from; a stale revision is explained, with a way to load the latest draft; and unsaved
// edits hold navigation.

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { createMemoryRouter, Link, Outlet, RouterProvider } from "react-router";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { keys, useCampaign } from "../api/queries";
import type { CampaignDetail, CampaignSpec } from "../api/types";
import { ToastProvider } from "../components/feedback";
import { Field, Input } from "../components/ui";
import { UnsavedChangesGuard } from "../components/unsaved";
import { SetupSection, useDraftState, useSaveDraft } from "../pages/campaigns/setupParts";

const BASE: CampaignDetail = {
  id: "c1",
  name: "2027-28 intake",
  campaign_type: "promotional",
  template_key: "admissions",
  template_version: "1.3.0",
  status: "draft",
  draft_revision: 4,
  current_version: null,
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
  draft_spec: { institution_name: "Greenfield Academy" } as CampaignSpec,
};

let server_campaign: CampaignDetail = BASE;
const patches: unknown[] = [];

const server = setupServer(
  http.get("*/v1/campaigns/c1", () => HttpResponse.json(server_campaign)),
  http.get("*/v1/campaigns/c1/eligibility", () => HttpResponse.json({})),
  http.get("*/v1/campaigns", () => HttpResponse.json([])),
  http.patch("*/v1/campaigns/c1/draft", async ({ request }) => {
    const body = (await request.json()) as { revision: number; changes: Partial<CampaignSpec> };
    patches.push(body);
    if (body.revision !== server_campaign.draft_revision) {
      return HttpResponse.json(
        { error: { code: "stale_revision", message: "The draft changed since you loaded it.", details: [] } },
        { status: 409 },
      );
    }
    server_campaign = {
      ...server_campaign,
      draft_revision: server_campaign.draft_revision + 1,
      draft_spec: { ...server_campaign.draft_spec, ...body.changes },
    };
    return HttpResponse.json(server_campaign);
  }),
);

beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterEach(() => {
  server.resetHandlers();
  server_campaign = BASE;
  patches.length = 0;
});
afterAll(() => server.close());

/** The Basics section's shape: one field, saved through the shared section machinery. */
function NameSection({ campaign }: { campaign: CampaignDetail }) {
  const draft = useDraftState({ institution_name: campaign.draft_spec.institution_name });
  const save = useSaveDraft(campaign);
  return (
    <SetupSection
      id="basics"
      title="Basics"
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={() => save.mutate(draft.value, { onSuccess: draft.saved })}
    >
      <Field label="Institution name" htmlFor="institution-name">
        <Input
          id="institution-name"
          value={draft.value.institution_name}
          onChange={(e) => draft.set({ institution_name: e.target.value })}
        />
      </Field>
    </SetupSection>
  );
}

function Screen() {
  const campaign = useCampaign("c1");
  if (!campaign.data) return <p>Loading</p>;
  return (
    <>
      <p>Revision {campaign.data.draft_revision}</p>
      <NameSection campaign={campaign.data} />
      <Link to="/campaigns">All campaigns</Link>
    </>
  );
}

function renderSetup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createMemoryRouter(
    [
      {
        element: (
          <UnsavedChangesGuard>
            <Outlet />
          </UnsavedChangesGuard>
        ),
        children: [
          { path: "/campaigns/c1", Component: Screen },
          { path: "/campaigns", element: <h1>Campaigns</h1> },
        ],
      },
    ],
    { initialEntries: ["/campaigns/c1"] },
  );
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { client, router };
}

describe("Draft sections", () => {
  it("saves against the revision it was edited from, then follows the saved draft", async () => {
    const user = userEvent.setup();
    renderSetup();
    const name = await screen.findByLabelText("Institution name");
    await user.clear(name);
    await user.type(name, "Greenfield Public School");
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Draft saved (revision 5).")).toBeInTheDocument();
    expect(patches).toEqual([{ revision: 4, changes: { institution_name: "Greenfield Public School" } }]);
    expect(screen.getByText("Revision 5")).toBeInTheDocument();
    expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("explains a save refused because someone else saved first, and loads their draft on request", async () => {
    const user = userEvent.setup();
    const { client } = renderSetup();
    const name = await screen.findByLabelText("Institution name");

    // A colleague saves revision 5 meanwhile.
    server_campaign = {
      ...BASE,
      draft_revision: 5,
      draft_spec: { institution_name: "Greenfield Academy, Kochi" } as CampaignSpec,
    };
    await user.type(name, " (Trivandrum)");
    await user.click(screen.getByRole("button", { name: "Save" }));

    expect(await screen.findByText("Someone else changed this draft")).toBeInTheDocument();
    expect(patches).toEqual([{ revision: 4, changes: { institution_name: "Greenfield Academy (Trivandrum)" } }]);

    // Discarding drops the local edit; loading the latest draft shows the colleague's.
    await user.click(screen.getByRole("button", { name: "Load the latest draft" }));
    expect(await screen.findByText("Revision 5")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Institution name")).toHaveValue("Greenfield Academy, Kochi");
    expect(client.getQueryData<CampaignDetail>(keys.campaign("c1"))?.draft_revision).toBe(5);
  });

  it("asks before leaving the screen with an unsaved section, and lets it go once saved", async () => {
    const user = userEvent.setup();
    const { router } = renderSetup();
    await user.type(await screen.findByLabelText("Institution name"), "!");

    await user.click(screen.getByRole("link", { name: "All campaigns" }));
    expect(screen.getByRole("dialog", { name: "Leave without saving?" })).toHaveTextContent(
      "A section has changes that are not saved.",
    );
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("Draft saved (revision 5).");
    await user.click(screen.getByRole("link", { name: "All campaigns" }));
    expect(router.state.location.pathname).toBe("/campaigns");
  });
});
