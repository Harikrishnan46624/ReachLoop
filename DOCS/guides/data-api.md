# Data API and webhooks

The data API gives a workspace's own systems, such as a CRM, an ERP or a data warehouse, read-only access to that workspace's data: contacts, campaign progress, calls and their outcomes, transcripts, WhatsApp delivery status and visit bookings. Webhooks tell those systems when something changed, so they don't have to poll.

- **Read-only.** Nothing can be changed through the data API.
- **One workspace per key.** A key reads only the workspace it was created in. The database enforces this with row-level security, not just the application.
- **Least privilege.** Each key holds scopes. Full phone numbers and transcripts are separate, audited scopes.
- **For servers.** Keys belong in a server's secret store. Never put a key in a browser, a mobile app, a spreadsheet or an email.

The contract is [data-api.openapi.json](../reference/data-api.openapi.json). Load it into Postman, Insomnia or an OpenAPI client generator. A running API also serves interactive docs at `/docs`.

## 1. Get a data key

An **owner or admin** creates keys in the console under **Settings > Data sharing > Create data key**:

| Field | Rule |
| --- | --- |
| Name | Which system holds the key, e.g. "Salesforce sync". Make one key per system, so you can revoke one without stopping the others |
| Purpose | What the data is used for, at least 10 characters. It is stored with the key and in the audit log, as India's DPDP Act requires: data is used only for its stated purpose |
| Scopes | What the key may read (see below). Choose the fewest that do the job |
| Expiry | 30 to 365 days. Every data key expires. Create the replacement before then |
| Allowed IP addresses | Optional. Your servers' public addresses or ranges. Requests from anywhere else get `403` |

The full key (`rld_…`) is shown **once**. ReachLoop stores only a hash of it, so a lost key can't be recovered: revoke it and create another. Revoking takes effect immediately.

### Scopes

| Scope | Reads | Sensitive |
| --- | --- | --- |
| `campaigns:read` | Campaign names, types and status | |
| `contacts:read` | Contacts with **masked** phone numbers (`+91 ******3210`), their imported fields, opt-outs, and each contact's progress in each campaign (enrolments) | |
| `contacts:phone` | Adds the full E.164 phone number to contacts. Needs `contacts:read` | Yes |
| `calls:read` | Calls, how they ended, duration and cost, and the analysed outcome and summary | |
| `transcripts:read` | What was said on a call, turn by turn. Needs `calls:read` | Yes |
| `messages:read` | WhatsApp message delivery status. Never message text | |
| `visits:read` | Campus visit bookings and their slots | |

Sensitive scopes have three extra rules:

1. They are **never** applied to a contact who opted out. That contact's `phone` is `null`, and their transcripts return `403`.
2. Every read is written to the workspace's audit log. That covers each page of phone numbers (with the contact ids) and each transcript.
3. The console flags keys that hold them.

## 2. Call the API

```http
GET /v1/data/contacts?limit=100 HTTP/1.1
Host: api.your-reachloop-host
Authorization: Bearer rld_ab12cd34_…
```

Check a key first with `GET /v1/data/key`. It returns the key's name, scopes, expiry and workspace.

### Endpoints

| Method and path | Scope | Notes |
| --- | --- | --- |
| `GET /v1/data/key` | any | The calling key |
| `GET /v1/data/campaigns` | `campaigns:read` | |
| `GET /v1/data/contacts`, `/contacts/{id}` | `contacts:read` | `phone` needs `contacts:phone` |
| `GET /v1/data/enrolments`, `/enrolments/{id}` | `contacts:read` | Filter by `campaign_id`, `contact_id` |
| `GET /v1/data/calls`, `/calls/{id}` | `calls:read` | Each call carries its `outcome`. After a human review, the outcome is the reviewer's correction |
| `GET /v1/data/calls/{id}/transcript` | `calls:read` + `transcripts:read` | `403` if the contact opted out |
| `GET /v1/data/messages` | `messages:read` | Filter by `campaign_id`, `contact_id` |
| `GET /v1/data/visits`, `/visits/{id}` | `visits:read` | |
| `GET /v1/data/events` | any | The change feed. Only the event types your scopes cover |
| `GET /v1/data/events/start` | any | A cursor at the current end of the feed |
| `GET /v1/data/event-types` | any | Every event type and the scope it needs |

### Lists and paging

Every list returns:

```json
{ "object": "list", "data": [ … ], "has_more": true, "next_cursor": "eyJ0Ijoi…" }
```

- Items come oldest first, ordered by `(created_at, id)`. That order is stable, so a backfill never skips or repeats an item.
- Pass `next_cursor` back as `cursor` until `has_more` is `false`. Cursors are opaque: don't build or edit them.
- `limit` is 1–500 and defaults to 100.
- `created_after` (ISO 8601) starts a list from a time.
- `ids=a,b,c` fetches up to 100 objects by id in one call. Use it to resolve a page of events.

## 3. Keep your copy in sync

Use the **event feed** to learn what changed, then fetch the changed objects.

```
1. cursor = GET /v1/data/events/start            # remember where the feed ends now
2. backfill: page through /contacts, /enrolments, /calls, /visits …
3. loop every minute or so:
     page = GET /v1/data/events?cursor=<cursor>
     for each event: fetch event.data.url (or batch with ?ids=) and upsert it
     save page.next_cursor as your cursor (only after the upserts succeed)
```

How the feed behaves:

- **In commit order, never skipped.** An event appears only once the change that caused it has committed, and the feed never moves a cursor past a change that is still being written. A slow transaction can't slip behind your cursor.
- **Always resumable.** `next_cursor` is returned even when a page is empty. Store it, and pass it back.
- **At least once.** After a crash you may see an event again. Upserting by object id makes that harmless.
- **Kept for 30 days.** A cursor older than that resumes at the oldest kept event. If your sync was down longer, run the backfill again.

### Event types

| Event | Object | Meaning |
| --- | --- | --- |
| `contact.created` | contact | A contact was added: uploaded, typed in, or from an inbound call or message |
| `contact.updated` | contact | A contact's shared details changed |
| `contact.opted_out` | contact | The person asked not to be contacted. **Stop contacting them in your systems too** |
| `contact.erased` | contact | The contact was erased. **Delete your copy.** Fetching it now returns `404` |
| `enrolment.updated` | enrolment | Campaign progress changed: status, final outcome, or a callback time |
| `call.completed` | call | A call ended and its result is known |
| `call.updated` | call | A call's result changed after it was reported (a late result arrived) |
| `call.analysed` | call | The call's outcome and summary are ready |
| `call.reviewed` | call | A person reviewed or corrected the outcome |
| `visit.booked` | visit | A campus visit was booked |
| `visit.cancelled` | visit | A booking was cancelled |

New event types may be added within v1. Ignore types you don't know.

## 4. Webhooks

Add a receiver under **Settings > Data sharing > Add endpoint**. Give it a public HTTPS URL and the events to send. The signing secret (`whsec_…`) is shown once.

### What arrives

```http
POST /hooks/reachloop HTTP/1.1
Content-Type: application/json
User-Agent: ReachLoop-Webhooks/0.1.0
ReachLoop-Event-Id: evt_1842
ReachLoop-Event-Type: call.analysed
ReachLoop-Delivery-Attempt: 1
ReachLoop-Signature: t=1797350506,v1=fd85d124…

{"id":"evt_1842","type":"call.analysed","created_at":"2026-12-15T10:31:02.114+00:00",
 "workspace_id":"6c76…","data":{"object":"call","id":"9d5b…"}}
```

A webhook carries **ids only, never personal data**. Your server fetches the object with its data key, so the key's scopes always apply, and a leaked URL or a misrouted request reveals nothing.

### Verify every request

Compute `HMAC-SHA256(secret, "<t>.<raw body>")` in hex and compare it, in constant time, with each `v1=` value. Reject the request if `t` is more than 5 minutes from your clock. Verify against the **raw** body bytes, before any JSON parsing.

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    parts = [p.split("=", 1) for p in header.split(",") if "=" in p]
    timestamp = next((int(v) for k, v in parts if k == "t"), None)
    if timestamp is None or abs(time.time() - timestamp) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return any(k == "v1" and hmac.compare_digest(expected, v) for k, v in parts)
```

```js
const crypto = require("crypto");

function verify(secret, header, rawBody, tolerance = 300) {
  const parts = header.split(",").map((p) => p.split("="));
  const t = Number(parts.find(([k]) => k === "t")?.[1]);
  if (!t || Math.abs(Date.now() / 1000 - t) > tolerance) return false;
  const expected = crypto.createHmac("sha256", secret).update(`${t}.`).update(rawBody).digest("hex");
  return parts.some(([k, v]) => k === "v1" && v.length === expected.length &&
    crypto.timingSafeEqual(Buffer.from(v), Buffer.from(expected)));
}
```

### Delivery rules

| Rule | Detail |
| --- | --- |
| Answer fast | Return any `2xx` within 10 seconds, then do the work in the background. Redirects aren't followed |
| At least once | Retries reuse the same `ReachLoop-Event-Id`. De-duplicate on it |
| Order not guaranteed | Use the object's own timestamps, or fetch its current state. The event feed is the ordered record |
| Retries | After any non-`2xx` answer, timeout or network error: 1 m, 5 m, 30 m, 1 h, 3 h, 6 h, 12 h, 24 h. After about two days the delivery is marked failed |
| Auto-disable | After 50 failed attempts in a row the endpoint is paused and its waiting deliveries are dropped. Fix the receiver, press **Resume**, then catch up from the event feed |
| Rotating the secret | **Rotate secret** issues a new one. For 24 hours each request carries two `v1=` signatures, one per secret, so you can switch without missing events |
| Test | **Send test** posts a signed `ping` event and shows your receiver's answer. **Deliveries** lists recent attempts and their results |

ReachLoop only calls public addresses. URLs on private networks (`10.x`, `192.168.x`, `localhost` and the like) are refused when you add them. The host is also checked again at every delivery, and the request goes to the address that was checked.

## 5. Errors and limits

Errors use the console API's shape:

```json
{ "error": { "code": "cursor_invalid", "message": "The cursor is not one this API issued.", "details": [] } }
```

| Status | `code` | When |
| --- | --- | --- |
| `401` | `unauthorized` | No key, an unknown or revoked key, an expired key, or a console key used on the data API |
| `403` | `scope_missing` | The key lacks a scope the route needs. `details` lists it |
| `403` | `ip_not_allowed` | The request came from outside the key's IP allowlist |
| `403` | `withheld` | A transcript of a contact who opted out |
| `404` | `not_found` | Not found, or not in this key's workspace |
| `422` | `request_invalid`, `cursor_invalid`, `ids_invalid`, `event_types_invalid` | A bad parameter. `details` says which |
| `429` | `rate_limited` | Over the rate limit. Wait for the `Retry-After` seconds, then retry |

Each key may send 600 requests a minute, in bursts of up to 60. Responses carry `Cache-Control: no-store`: don't let a proxy cache them.

**Versioning.** Within `/v1`, changes are additive only: new optional fields, new endpoints, new event types. Nothing is renamed, retyped or removed. A breaking change would come as `/v2`, with at least six months' notice for `/v1`.

## 6. Your responsibilities with the data

The data is your institution's, about your enquirers, many of them families of minors (`subject_is_minor`). Once it leaves ReachLoop, your systems are responsible for it.

- Use it only for the purpose recorded on the key.
- Act on `contact.opted_out` and `contact.erased` promptly. Stop contacting the person, and delete erased contacts.
- Keep copies of phone numbers and transcripts encrypted and access-controlled, and keep them no longer than you need them.
- Revoke a key as soon as the system using it is retired, or if it may have leaked. Then check the audit log for what it read.

## For the operator

| Setting (`REACHLOOP_…`) | Default | Meaning |
| --- | --- | --- |
| `DATA_KEY_MAX_DAYS` | 365 | The longest expiry a data key may have |
| `MAX_DATA_KEYS`, `MAX_WEBHOOK_ENDPOINTS` | 25, 10 | Per workspace |
| `DATA_EVENT_RETENTION_DAYS` | 30 | How long events stay in the feed. The worker prunes hourly |
| `WEBHOOK_TIMEOUT_SECONDS` | 10 | Per delivery attempt |
| `WEBHOOK_DISABLE_AFTER_FAILURES` | 50 | Consecutive failures before an endpoint is paused |
| `WEBHOOK_ALLOW_PRIVATE_URLS` | false | Development only: allow `http://` and private receivers. Refused in production |

- **Webhooks are sent by the worker** (`python -m reachloop.worker`), alongside journey jobs. No extra process is needed.
- **IP allowlists need the real client address.** The API runs uvicorn with `--proxy-headers`, which trusts `X-Forwarded-For` only from `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). Behind a load balancer, set `FORWARDED_ALLOW_IPS` to the balancer's addresses. Otherwise every request appears to come from the balancer, and allowlists don't work.
- **How it works:** migration `0014` adds data keys to `api_keys` (`kind = 'data'`), the `data_events` table and the triggers that fill it, `webhook_endpoints`, `webhook_deliveries`, and the SECURITY DEFINER functions `claim_webhook_deliveries()` and `prune_data_events()`. The code is in `api/data_routes.py`, `api/data_access_routes.py`, and `services/data_keys.py`, `data_events.py`, `data_api.py` and `webhooks.py`.
- **After changing the data API**, regenerate the contract with `reachloop data-api-spec --out ../DOCS/reference/data-api.openapi.json`. A unit test fails while it is out of date.
