# Platform admin

A platform admin runs ReachLoop as a whole: every workspace, its money and keys, the switches that pause the platform, and its health. This guide covers signing in, what each screen does, and the rules that keep schools' data safe while an admin works.

## Signing in

A platform admin signs in to the same console as everyone else, with a **platform key** (`rlp_…`) instead of a workspace key (`rl_…`). The console sees the prefix and opens the **Platform** area (`/platform`).

- A platform key opens only `/v1/platform/*`. A workspace key never opens those routes, and a platform key opens no workspace route.
- Keys are stored hashed. A key may be held to an IP allowlist.

The first admin is created on the command line, connected as the schema owner:

```
python -m reachloop.cli create-platform-admin --name "Asha (ops)" [--email asha@example.in] [--allow 203.0.113.0/24]
```

The key is printed once. Later admins are added in **Platform admins**. An admin cannot revoke their own key, so at least one always remains. If a key is lost or leaked, revoke it from the console or the command line:

```
python -m reachloop.cli revoke-platform-admin --id <admin id>
```

## What the platform area does

| Screen | What you can do |
|---|---|
| Overview | Workspaces, credit held, credit charged, cost to serve and margin (last 30 days); workspaces low on credit; recent admin activity |
| Workspaces | Every workspace with its status, balance, spend, calls and contacts. Create a workspace and its owner key (shown once), optionally with opening credit |
| One workspace | Change its name, plan, voice rate, A2P reference and regulated flag; add credit or correct it; issue or revoke any key (console or data); read its own log; suspend or reactivate it; open it as its owner |
| Controls & health | Pause all outbound calls and/or all WhatsApp sends for every workspace; database, cache, worker queue, call, message and webhook health |
| Platform admins | Add and revoke admins |
| Platform log | Everything admins did, filterable by workspace |

## Money

- **Add credit** after a payment, with its invoice or payment reference. A reference can be used once per workspace, so a double submit credits once.
- **Take credit away** to correct a mistake. This needs a reason. Corrections do not count as spend.
- A workspace's own keys still cannot add credit to it.

## Suspending a workspace

Suspending needs a reason. While a workspace is suspended:

- its console keys and data keys are refused (`403 workspace_suspended`);
- the dialler starts no call for it (calls already ringing finish);
- the worker holds its jobs, so nothing is analysed or sent. Held jobs wait without using a retry attempt and run after reactivation;
- its data is untouched, and an admin can still open it with a support key.

## Pausing the platform

**Pause everywhere** on Controls stops either outbound calls or WhatsApp sends for every workspace, and needs a reason.

- Calls: no campaign starts a call, and test calls are refused.
- WhatsApp: follow-ups, conversation replies and assistant turns wait; call analysis and counsellor tasks carry on.

Held work is checked again every 5 minutes and goes out after you resume.

## Opening a workspace (support access)

**Open as owner** issues a short-lived owner key of that workspace (5 minutes to 4 hours) and switches the console into it. A banner shows whose workspace you are in and when access ends.

- It needs a written reason, such as a ticket number and the problem.
- The key appears in the workspace's key list, marked *Support*, with the reason as its purpose.
- Opening, everything done during the visit, and ending it are all recorded in the **workspace's own log**, which the school can read, as well as in the platform log.
- **End and return to the platform** revokes the key at once. Otherwise it expires by itself.

You will see personal data (parents' names, numbers, calls and chats). Open a workspace only to help it, and only for as long as needed.

## How the database keeps this safe

- Workspace requests run exactly as before: row-level security confines each one to its workspace.
- Platform requests run in a transaction marked `app.platform = 'on'`. Read-only `platform_read` policies then let it count and sum across workspaces. Any write to a workspace still runs with that workspace's id set, so `tenant_isolation` confines it.
- `platform_admins`, `platform_audit_events`, `platform_controls` and `workspace_suspensions` are reachable only inside platform sessions. Platform keys are looked up through `authenticate_platform_key()`, and the platform log is append-only.
- The dialler (`dialler_runs()`) and the worker (`platform_holds()`) read the holds through SECURITY DEFINER functions.

Migration `0015` (`7d3f0b8a2c15`) adds all of this.
