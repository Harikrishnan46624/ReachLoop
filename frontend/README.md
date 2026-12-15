# ReachLoop console

The web console for ReachLoop. Staff at an institution use it to:

- set up and publish campaigns;
- import contacts;
- start, pause and stop calling;
- review outcomes the analyser was unsure of;
- work through counsellor tasks;
- run the knowledge sets, visit slots and compliance settings the agent depends on.

It is a single-page app that talks only to the ReachLoop v1 API. It holds no state of its own beyond the signed-in API key.

## Run it

You need Node 20.19+ or 22.12+, and the API running (see "Getting started" in the [root README](../README.md#getting-started)).

```powershell
cd frontend
npm install
npm run dev            # http://localhost:5173
```

The dev server proxies `/v1` and `/healthz` to the API at `http://127.0.0.1:8000`, so the API needs no CORS settings. If the API runs elsewhere, set `REACHLOOP_API_URL`:

- in the shell, for one run; or
- in `frontend/.env`, starting from `.env.example`.

Sign in with a workspace API key: the owner key that `create-workspace` prints, or one from `create-api-key`. The key's role decides what the console shows. A viewer can't review outcomes or read transcripts, for example. Pages the role can't use say so instead of failing.

| Command | What it does |
| --- | --- |
| `npm run dev` | Development server with hot reload |
| `npm run build` | Type-checks, then builds static files into `dist/` |
| `npm run preview` | Serves `dist/` with the same proxy, to check a build |
| `npm test` | Unit, component and accessibility tests (Vitest, jsdom, MSW, axe) |
| `npm run typecheck` | TypeScript only |
| `npm run lint` | Oxlint: type-aware rules, React hooks, accessibility; warnings fail |
| `npm run format` | Prettier over `src/` |

## In production

`npm run build` produces static files. Serve them and the API from one origin, with `/v1/*` and `/healthz` routed to the API and every other path falling back to `index.html`. The console calls the API by relative path and sends the key as a bearer token. It never uses cookies, so it needs no CSRF handling. It does need the same origin, because the API sets no CORS headers.

The image in `Dockerfile` does all of this with nginx (`nginx.conf.template`). It also:

- compresses scripts, styles and API JSON with gzip;
- caches the hashed files under `/assets/` for a year, and never caches `index.html`;
- sends the headers in `nginx/security-headers.conf`. The most important is a Content-Security-Policy that allows scripts only from the console's own origin. The API key lives in browser storage, so an injected script is the main way it could leak. The console loads nothing from other origins and the build has no inline scripts, so keep it that way: a new third-party script, font or API origin needs adding to the policy.

## How it behaves

- **Times are IST.** Every date is shown in Asia/Kolkata time. Date-and-time inputs are read as IST and sent with `+05:30`, whatever the browser's time zone.
- **The key is kept per tab.** It goes in session storage unless "Stay signed in" is ticked, which keeps it in local storage. Any 401 signs the user out.
- **Server errors are shown as the server sends them.** Every error is normalised into one message plus the list of problems the server reported: field errors, publish blocks, import issues. The server stays the authority. The publish checklist mirrors the server's checks so you can see problems early, but publishing still shows the server's own list if it refuses.
- **Risky actions ask first.** These need a confirmation and are recorded in the audit log:
  - starting, pausing or stopping calling;
  - publishing;
  - approving a knowledge set;
  - adding an opt-out.
- **Transcripts load only on request.** Each transcript read is audited, so a transcript loads only when someone clicks "Show transcript".
- **Draft edits are per section.** Each setup section saves its own part of the draft against the draft revision. If someone else saved in between, the section says so and offers to load the latest draft. Unsaved edits in other sections are kept.
- **Reviewed outcomes show the reviewer's verdict.** The view also notes what the model said where the two differ.
- **Unsaved edits are not lost by accident.** While a setup section or fact sheet has unsaved changes, moving to another screen or tab asks first, and closing or reloading the browser tab warns.
- **Screens load on demand.** Each screen's code is fetched the first time it opens. If a deploy replaced it meanwhile, the screen offers a reload instead of failing.
- **A failing screen does not blank the app.** It shows what went wrong, with Reload and a way back to the overview, and the sidebar keeps working.
- **Long lists say when they stop.** The API has no paging yet, so the review queue, tasks, visit slots and bookings fetch up to a fixed number (`LIST_LIMITS` in `api/queries.ts`) and say so when they reach it.
- **Accessible by default.** Pages set the tab title and move focus to the content after navigation; there is a skip link; tabs work with the arrow keys; field hints and errors are tied to their inputs; errors are announced at once and toasts pause while hovered or focused. `npm run lint` checks the JSX rules and the tests run axe on the shared components.

## Layout

```
src/
  router.tsx    routes, each screen loaded lazily, with error boundaries
  api/          client (timeouts, error normalising), one function per endpoint, query hooks, types
  auth/         the signed-in key
  components/   shared UI, layout, error screen, unsaved-changes guard, charts, outcome view, transcript
  lib/          IST formatting, labels for API enums, small hooks
  pages/        one folder or file per screen
  __tests__/    unit, component and flow tests; MSW for the API, axe for accessibility
```

## What the API does not offer yet

The console works around these gaps, and each would make a screen better:

- **No list of calls for a campaign.** A call is reached from the review queue or a task, not browsed.
- **No list of a campaign's contacts.** The Contacts tab handles imports, and the funnel and eligibility counts summarise the rest.
- **No endpoint that says who the key belongs to, or its role.** The console finds out the role when a request returns 403.
- **No list of past imports.** An import in progress is kept in the page address so a reload doesn't lose it.
- **No paging, and no counts.** Lists stop at a fixed size (see above), and the sidebar badges fetch the whole review queue and open tasks just to count them. Cursor paging and a counts endpoint would fix both.
