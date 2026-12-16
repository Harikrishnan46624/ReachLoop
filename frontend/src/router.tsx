// The console's routes. Each screen's code loads when it is first opened, so the sign-in page and
// the first screen do not wait for the rest. Data comes from React Query inside each screen, not
// from route loaders.

import type { ComponentType } from "react";
import { createBrowserRouter, Navigate, Outlet, type RouteObject } from "react-router";
import { useSession } from "./auth/session";
import { Layout } from "./components/Layout";
import { RouteError } from "./components/RouteError";
import { Spinner } from "./components/ui";
import { NotFound } from "./pages/NotFound";
import { SignIn } from "./pages/SignIn";

/** Signed out, every address shows the sign-in form; after signing in the same address opens. */
function RequireSession() {
  const { apiKey } = useSession();
  return apiKey ? <Outlet /> : <SignIn />;
}

/** A route whose screen is the named export of a lazily imported module. */
function screen<M>(load: () => Promise<M>, pick: (module: M) => ComponentType): Pick<RouteObject, "lazy"> {
  return { lazy: async () => ({ Component: pick(await load()) }) };
}

export const routes: RouteObject[] = [
  {
    Component: RequireSession,
    ErrorBoundary: RouteError,
    HydrateFallback: () => <Spinner />,
    children: [
      {
        Component: Layout,
        children: [
          {
            // Errors inside a screen render here, inside the layout, so the sidebar still works.
            ErrorBoundary: RouteError,
            children: [
              {
                index: true,
                ...screen(
                  () => import("./pages/Overview"),
                  (m) => m.Overview,
                ),
              },
              {
                path: "campaigns",
                ...screen(
                  () => import("./pages/campaigns/CampaignList"),
                  (m) => m.CampaignList,
                ),
              },
              {
                path: "campaigns/:campaignId",
                ...screen(
                  () => import("./pages/campaigns/CampaignDetail"),
                  (m) => m.CampaignDetail,
                ),
              },
              {
                path: "people/:contactId?",
                ...screen(
                  () => import("./pages/people/People"),
                  (m) => m.People,
                ),
              },
              {
                path: "calls",
                ...screen(
                  () => import("./pages/Calls"),
                  (m) => m.Calls,
                ),
              },
              {
                path: "calls/:callId",
                ...screen(
                  () => import("./pages/CallDetail"),
                  (m) => m.CallDetail,
                ),
              },
              {
                path: "review",
                ...screen(
                  () => import("./pages/ReviewQueue"),
                  (m) => m.ReviewQueue,
                ),
              },
              {
                path: "tasks",
                ...screen(
                  () => import("./pages/Tasks"),
                  (m) => m.Tasks,
                ),
              },
              {
                path: "knowledge",
                ...screen(
                  () => import("./pages/knowledge/KnowledgeList"),
                  (m) => m.KnowledgeList,
                ),
              },
              {
                path: "knowledge/:setId",
                ...screen(
                  () => import("./pages/knowledge/KnowledgeDetail"),
                  (m) => m.KnowledgeDetail,
                ),
              },
              {
                path: "visits",
                ...screen(
                  () => import("./pages/Visits"),
                  (m) => m.Visits,
                ),
              },
              {
                path: "insights",
                ...screen(
                  () => import("./pages/Insights"),
                  (m) => m.Insights,
                ),
              },
              {
                path: "settings",
                ...screen(
                  () => import("./pages/Settings"),
                  (m) => m.Settings,
                ),
              },
              { path: "sign-in", element: <Navigate to="/" replace /> },
              { path: "*", Component: NotFound },
            ],
          },
        ],
      },
    ],
  },
];

export function createRouter() {
  return createBrowserRouter(routes);
}
