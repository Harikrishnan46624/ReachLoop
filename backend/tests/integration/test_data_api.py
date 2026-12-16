"""The data-sharing API: data keys, scoped reads, the change feed and signed webhooks."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select, text, update

from reachloop.db.models import ApiKey, AuditEvent, WebhookDelivery, WebhookEndpoint
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.common import KeyRing
from reachloop.services.webhooks import DeliveryRunner, WebhookSender, verify_signature
from tests.factories import NOW, answer
from tests.integration import test_post_call_loop
from tests.integration.conftest import auth
from tests.integration.test_post_call_loop import Clock, connected, dial, ready_campaign, report

pytestmark = pytest.mark.integration

make_runner = test_post_call_loop.make_runner  # the post-call tests' runner fixture, shared

ALL_BASE = ["campaigns:read", "contacts:read", "calls:read", "messages:read", "visits:read"]


async def make_key(client, owner_key: str, scopes: list[str], **extra) -> dict:
    body = {"name": "CRM sync", "purpose": "Nightly sync into our admissions CRM", "scopes": scopes, **extra}
    created = await client.post("/v1/data-keys", json=body, headers=auth(owner_key))
    assert created.status_code == 201, created.text
    return created.json()


async def all_pages(client, path: str, key: str, **params) -> list[dict]:
    items, cursor = [], None
    for _ in range(50):
        query = {**params, **({"cursor": cursor} if cursor else {})}
        page = (await client.get(path, params=query, headers=auth(key))).json()
        items.extend(page["data"])
        if not page["has_more"]:
            return items
        cursor = page["next_cursor"]
    raise AssertionError("paging did not end")


# --- Keys -----------------------------------------------------------------------------------------


async def test_a_data_key_is_shown_once_reads_only_the_data_api_and_stops_when_revoked(
    client, admin_db, new_workspace
):
    workspace_id, owner = await new_workspace()
    created = await make_key(client, owner, ["contacts:read"])
    key = created["key"]
    assert key.startswith("rld_") and created["prefix"] == key[: len(created["prefix"])]
    assert created["status"] == "active" and created["sensitive"] is False

    listed = (await client.get("/v1/data-keys", headers=auth(owner))).json()
    assert [k["id"] for k in listed] == [created["id"]]
    assert "key" not in listed[0]  # the full key is never shown again

    me = await client.get("/v1/data/key", headers=auth(key))
    assert me.status_code == 200 and me.json()["scopes"] == ["contacts:read"]
    # A data key is not a console key, and a console key is not a data key.
    assert (await client.get("/v1/workspace", headers=auth(key))).status_code == 401
    assert (await client.get("/v1/data/contacts", headers=auth(owner))).status_code == 401
    # It has only the scopes it was given.
    lacking = await client.get("/v1/data/calls", headers=auth(key))
    assert lacking.status_code == 403 and lacking.json()["error"]["code"] == "scope_missing"
    unknown = await client.get("/v1/data/key", headers=auth("rld_00000000_" + "x" * 43))
    assert unknown.status_code == 401 and unknown.json()["error"]["code"] == "unauthorized"
    assert unknown.headers["www-authenticate"] == "Bearer"
    too_many = await client.get("/v1/data/contacts", params={"limit": 501}, headers=auth(key))
    assert too_many.status_code == 422 and too_many.json()["error"]["code"] == "request_invalid"

    async with admin_db.tenant(workspace_id) as session:
        used = await session.scalar(select(ApiKey.last_used_at).where(ApiKey.id == created["id"]))
    assert used is not None

    revoked = await client.delete(f"/v1/data-keys/{created['id']}", headers=auth(owner))
    assert revoked.json()["status"] == "revoked"
    assert (await client.get("/v1/data/key", headers=auth(key))).status_code == 401

    async with admin_db.tenant(workspace_id) as session:
        actions = list(
            await session.scalars(
                select(AuditEvent.action).where(AuditEvent.target_id == created["id"]).order_by(AuditEvent.id)
            )
        )
    assert actions == ["data_key.issued", "data_key.revoked"]


async def test_an_expired_key_or_one_used_from_outside_its_allowlist_is_refused(
    client, admin_db, new_workspace
):
    workspace_id, owner = await new_workspace()
    office = await make_key(client, owner, ["contacts:read"], allowed_cidrs=["10.20.0.0/16"])
    local = await make_key(client, owner, ["contacts:read"], allowed_cidrs=["127.0.0.1"])
    # The test client connects from 127.0.0.1.
    refused = await client.get("/v1/data/key", headers=auth(office["key"]))
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "ip_not_allowed"
    assert (await client.get("/v1/data/key", headers=auth(local["key"]))).status_code == 200

    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            update(ApiKey)
            .where(ApiKey.id == local["id"])
            .values(expires_at=text("now() - interval '1 minute'"))
        )
    assert (await client.get("/v1/data/key", headers=auth(local["key"]))).status_code == 401


async def test_key_rules_are_enforced(client, new_workspace):
    _, owner = await new_workspace()
    h = auth(owner)
    base = {"name": "x", "purpose": "Warehouse export for reports"}
    cases = [
        ({**base, "scopes": ["contacts:phone"]}, "scopes_invalid"),  # sensitive without its base scope
        ({**base, "scopes": ["everything"]}, "scopes_invalid"),
        ({**base, "scopes": ["contacts:read"], "allowed_cidrs": ["0.0.0.0/0"]}, "cidrs_invalid"),
        ({**base, "scopes": ["contacts:read"], "expires_in_days": 400}, "expiry_invalid"),
    ]
    for body, code in cases:
        answer_ = await client.post("/v1/data-keys", json=body, headers=h)
        assert answer_.status_code == 422 and answer_.json()["error"]["code"] == code, answer_.text
    short = await client.post(
        "/v1/data-keys", json={**base, "purpose": "crm", "scopes": ["contacts:read"]}, headers=h
    )
    assert short.status_code == 422  # a purpose must say something


async def test_only_owners_and_admins_manage_data_sharing(client, admin_db, new_workspace):
    from reachloop.services.workspaces import issue_api_key

    workspace_id, _ = await new_workspace()
    async with admin_db.unscoped() as session:
        manager, _ = await issue_api_key(session, workspace_id, name="m", role="campaign_manager")
    h = auth(manager)
    assert (await client.get("/v1/data-keys", headers=h)).status_code == 403
    assert (await client.post("/v1/data-keys", json={}, headers=h)).status_code in (403, 422)
    assert (await client.get("/v1/webhook-endpoints", headers=h)).status_code == 403


# --- Reads --------------------------------------------------------------------------------------


async def test_reads_are_paged_scoped_tiered_and_confined_to_the_workspace(
    client, admin_db, app_container, new_workspace, make_runner
):
    workspace_id, owner, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    ramesh, leela = contacts["Ramesh Nair"], contacts["Leela Menon"]
    clock = Clock(NOW + timedelta(minutes=3))
    runner, _, _ = make_runner(answer(), clock=clock)
    attempt = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    await report(app_container, workspace_id, attempt, connected(attempt), clock.now)
    await runner.run_until_idle()

    basic = (await make_key(client, owner, ALL_BASE))["key"]
    full = (await make_key(client, owner, [*ALL_BASE, "contacts:phone", "transcripts:read"], name="Full"))[
        "key"
    ]

    # Paging walks every contact once, in a stable order.
    paged = await all_pages(client, "/v1/data/contacts", basic, limit=2)
    assert len(paged) == 5 and len({c["id"] for c in paged}) == 5
    assert all(c["phone"] is None and c["phone_masked"].endswith(c["phone_last4"]) for c in paged)

    # The phone scope adds full numbers and is audited.
    with_phones = await all_pages(client, "/v1/data/contacts", full)
    assert {c["phone"] for c in with_phones} >= {"+919810000001", "+919810000002"}

    # An opted-out contact keeps their record but loses the sensitive extras.
    opted = await client.post("/v1/opt-outs", json={"phone": "9810000001"}, headers=auth(owner))
    assert opted.status_code in (200, 201), opted.text
    contact = (await client.get(f"/v1/data/contacts/{ramesh}", headers=auth(full))).json()
    assert contact["opted_out"] is True and contact["phone"] is None
    withheld = await client.get(f"/v1/data/calls/{attempt}/transcript", headers=auth(full))
    assert withheld.status_code == 403 and withheld.json()["error"]["code"] == "withheld"

    # Calls carry their outcome; transcripts need their own scope.
    call = (await client.get(f"/v1/data/calls/{attempt}", headers=auth(basic))).json()
    assert call["result"] == "connected" and call["has_transcript"] is True
    assert call["outcome"]["label"] == "lead" and call["outcome"]["sub_label"] == "hot"
    assert (await client.get(f"/v1/data/calls/{attempt}/transcript", headers=auth(basic))).status_code == 403

    leela_call = await dial(app_container, workspace_id, campaign_id, leela, NOW)
    await report(app_container, workspace_id, leela_call, connected(leela_call), clock.now)
    transcript = await client.get(f"/v1/data/calls/{leela_call}/transcript", headers=auth(full))
    assert transcript.status_code == 200 and transcript.json()["turns"]

    enrolments = await all_pages(client, "/v1/data/enrolments", basic, campaign_id=campaign_id)
    assert len(enrolments) == 5
    campaigns = await all_pages(client, "/v1/data/campaigns", basic)
    assert [c["id"] for c in campaigns] == [campaign_id]
    by_id = (
        await client.get("/v1/data/calls", params={"ids": f"{attempt},{leela_call}"}, headers=auth(basic))
    ).json()
    assert {c["id"] for c in by_id["data"]} == {str(attempt), str(leela_call)}

    async with admin_db.tenant(workspace_id) as session:
        actions = set(
            await session.scalars(select(AuditEvent.action).where(AuditEvent.workspace_id == workspace_id))
        )
    assert {"data_api.phones_read", "data_api.transcript_read"} <= actions

    # Another workspace's key sees none of it.
    _, other_owner = await new_workspace(name="Other School")
    other = (await make_key(client, other_owner, ALL_BASE))["key"]
    assert (await client.get(f"/v1/data/contacts/{ramesh}", headers=auth(other))).status_code == 404
    assert (await client.get(f"/v1/data/calls/{attempt}", headers=auth(other))).status_code == 404
    assert (await client.get("/v1/data/contacts", headers=auth(other))).json()["data"] == []

    bad = await client.get("/v1/data/contacts", params={"cursor": "not-a-cursor"}, headers=auth(basic))
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "cursor_invalid"
    answer_ = await client.get("/v1/data/contacts", headers=auth(basic))
    assert answer_.headers["cache-control"] == "no-store"


# --- The change feed ----------------------------------------------------------------------------


async def test_the_feed_lists_changes_once_in_order_and_only_those_the_key_may_see(
    client, admin_db, app_container, new_workspace, make_runner
):
    workspace_id, owner, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    everything = (await make_key(client, owner, ALL_BASE))["key"]
    contacts_only = (await make_key(client, owner, ["contacts:read"]))["key"]

    first = (await client.get("/v1/data/events", headers=auth(everything))).json()
    created = [e for e in first["data"] if e["type"] == "contact.created"]
    assert len(created) == 5
    assert created[0]["data"]["url"] == f"/v1/data/contacts/{created[0]['data']['id']}"
    cursor = first["next_cursor"]

    # Nothing new: the cursor holds its place.
    again = (await client.get("/v1/data/events", params={"cursor": cursor}, headers=auth(everything))).json()
    assert again["data"] == [] and again["next_cursor"] == cursor

    ramesh = contacts["Ramesh Nair"]
    clock = Clock(NOW + timedelta(minutes=3))
    runner, _, _ = make_runner(answer(), clock=clock)
    attempt = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    await report(app_container, workspace_id, attempt, connected(attempt), clock.now)
    await runner.run_until_idle()
    await client.post("/v1/opt-outs", json={"phone": "9810000002"}, headers=auth(owner))

    later = (await client.get("/v1/data/events", params={"cursor": cursor}, headers=auth(everything))).json()
    types = [e["type"] for e in later["data"]]
    assert "call.completed" in types and "call.analysed" in types and "contact.opted_out" in types
    assert types.index("call.completed") < types.index("call.analysed")
    assert not any(e["type"] == "contact.created" for e in later["data"])  # nothing twice

    # A contacts-only key never hears about calls.
    narrow = (await client.get("/v1/data/events", headers=auth(contacts_only))).json()
    assert {e["type"].split(".")[0] for e in narrow["data"]} <= {"contact", "enrolment"}

    start = (await client.get("/v1/data/events/start", headers=auth(everything))).json()["cursor"]
    tail = (await client.get("/v1/data/events", params={"cursor": start}, headers=auth(everything))).json()
    assert tail["data"] == []


async def test_an_event_from_a_transaction_still_open_waits_until_it_commits(
    client, admin_db, app_container, new_workspace
):
    """The ordering guarantee: a reader never moves past a change that has not committed yet."""
    workspace_id, owner = await new_workspace()
    key = (await make_key(client, owner, ["contacts:read"]))["key"]
    cursor = (await client.get("/v1/data/events/start", headers=auth(key))).json()["cursor"]

    async with admin_db.tenant(workspace_id) as slow:
        await slow.execute(
            text(
                "INSERT INTO contacts (workspace_id, phone_ciphertext, phone_hash, phone_last4, subject_is_minor) "
                "VALUES (:w, '\\x00', '\\x01', '0001', false)"
            ),
            {"w": workspace_id},
        )
        # Another transaction commits a change while the first is still open.
        async with admin_db.tenant(workspace_id) as quick:
            await quick.execute(
                text(
                    "INSERT INTO contacts (workspace_id, phone_ciphertext, phone_hash, phone_last4, "
                    "subject_is_minor) VALUES (:w, '\\x00', '\\x02', '0002', false)"
                ),
                {"w": workspace_id},
            )
        early = (await client.get("/v1/data/events", params={"cursor": cursor}, headers=auth(key))).json()
        assert early["data"] == []  # the later commit waits behind the open transaction
        assert early["next_cursor"] == cursor

    after = (await client.get("/v1/data/events", params={"cursor": cursor}, headers=auth(key))).json()
    assert [e["type"] for e in after["data"]] == ["contact.created", "contact.created"]


# --- Webhooks -----------------------------------------------------------------------------------


async def test_webhooks_are_signed_thin_retried_and_disabled_when_they_keep_failing(
    client, admin_db, app_container, settings, new_workspace, monkeypatch
):
    # Deliveries fall due at the database's own now(), so the API and the runner keep real time here.
    monkeypatch.setattr(app_container, "clock", lambda: datetime.now(UTC))
    workspace_id, owner = await new_workspace()
    h = auth(owner)
    for unsafe in (
        "http://hooks.example.com/x",
        "https://localhost/x",
        "https://10.1.2.3/x",
        "https://u:p@example.com/",
    ):
        refused = await client.post(
            "/v1/webhook-endpoints", json={"url": unsafe, "event_types": ["*"]}, headers=h
        )
        assert refused.status_code == 422, unsafe

    created = await client.post(
        "/v1/webhook-endpoints",
        json={
            "url": "https://hooks.example.com/reachloop",
            "event_types": ["contact.created", "contact.erased"],
        },
        headers=h,
    )
    assert created.status_code == 201, created.text
    endpoint = created.json()
    secret = endpoint["secret"]
    assert secret.startswith("whsec_")
    assert "secret" not in (await client.get("/v1/webhook-endpoints", headers=h)).json()[0]

    received: list[httpx.Request] = []
    answers = iter([500, 200])

    def receiver(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(next(answers, 200))

    async def public_dns(host: str, port: int) -> list[str]:
        assert host == "hooks.example.com"
        return ["93.184.216.34"]

    def soon() -> datetime:
        # A little ahead: the database container's clock may run ahead of this machine's.
        return datetime.now(UTC) + timedelta(seconds=5)

    clock = Clock(soon())
    runner = DeliveryRunner(
        db=app_container.db,
        keyring=KeyRing(LocalKeyWrapper(settings.master_key_bytes)),
        sender=WebhookSender(
            timeout=5, allow_private=False, resolver=public_dns, transport=httpx.MockTransport(receiver)
        ),
        clock=clock,
        disable_after=3,
        retention=timedelta(days=30),
    )

    async with admin_db.tenant(workspace_id) as session:
        contact_id = await session.scalar(
            text(
                "INSERT INTO contacts (workspace_id, phone_ciphertext, phone_hash, phone_last4, subject_is_minor) "
                "VALUES (:w, '\\x00', '\\x03', '0003', true) RETURNING id"
            ),
            {"w": workspace_id},
        )

    clock.now = soon()
    assert await runner.run_until_idle() == 1  # the first attempt fails (500) and waits
    clock.now += timedelta(minutes=2)
    assert await runner.run_until_idle() == 1  # the retry succeeds
    first, retry = received
    assert first.url.host == "93.184.216.34"  # sent to the vetted address ...
    assert first.headers["host"] == "hooks.example.com"  # ... for the named host
    body = json.loads(retry.content)
    assert body["type"] == "contact.created" and body["data"] == {"object": "contact", "id": str(contact_id)}
    assert set(body) == {"id", "type", "created_at", "workspace_id", "data"}  # no personal data
    assert retry.headers["reachloop-event-id"] == body["id"] == first.headers["reachloop-event-id"]
    assert verify_signature(secret, retry.headers["reachloop-signature"], retry.content, now=int(time.time()))
    assert not verify_signature(
        "whsec_wrong", retry.headers["reachloop-signature"], retry.content, now=int(time.time())
    )

    deliveries = (await client.get(f"/v1/webhook-endpoints/{endpoint['id']}/deliveries", headers=h)).json()
    assert deliveries[0]["status"] == "delivered" and deliveries[0]["attempts"] == 2

    # After a rotation both secrets sign for a while, so the receiver can switch without a gap.
    rotated = (await client.post(f"/v1/webhook-endpoints/{endpoint['id']}/rotate-secret", headers=h)).json()
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(text("DELETE FROM contacts WHERE id = :c"), {"c": contact_id})
    clock.now = soon()
    await runner.run_until_idle()
    erased = received[-1]
    assert json.loads(erased.content)["type"] == "contact.erased"
    for s in (secret, rotated["secret"]):
        assert verify_signature(
            s, erased.headers["reachloop-signature"], erased.content, now=int(time.time())
        )

    # A receiver that keeps failing is disabled, and its waiting deliveries are cancelled.
    answers = iter([503] * 10)
    for n in range(3):
        async with admin_db.tenant(workspace_id) as session:
            await session.execute(
                text(
                    "INSERT INTO contacts (workspace_id, phone_ciphertext, phone_hash, phone_last4, "
                    "subject_is_minor) VALUES (:w, '\\x00', :h, '0009', false)"
                ),
                {"w": workspace_id, "h": bytes([9, n])},
            )
        clock.now = soon()
        await runner.run_until_idle()
    async with admin_db.tenant(workspace_id) as session:
        row = await session.get(WebhookEndpoint, endpoint["id"])
        pending = await session.scalar(
            select(WebhookDelivery.id).where(
                WebhookDelivery.endpoint_id == endpoint["id"], WebhookDelivery.status == "pending"
            )
        )
    assert row.status == "disabled" and "3 failed" in (row.disabled_reason or "")
    assert pending is None

    # A test ping reports the receiver's answer straight away.
    app_container.webhook_sender = runner.sender
    answers = iter([204])
    ping = (await client.post(f"/v1/webhook-endpoints/{endpoint['id']}/test", headers=h)).json()
    assert ping["ok"] is True and ping["status_code"] == 204


async def test_a_host_that_resolves_to_a_private_address_is_never_contacted():
    contacted: list[httpx.Request] = []

    async def rebinding_dns(host: str, port: int) -> list[str]:
        return ["169.254.169.254"]  # the cloud metadata address

    sender = WebhookSender(
        timeout=5,
        allow_private=False,
        resolver=rebinding_dns,
        transport=httpx.MockTransport(lambda r: contacted.append(r) or httpx.Response(200)),
    )
    result = await sender.send("https://hooks.example.com/x", b"{}", {}, ["whsec_x"])
    assert result.ok is False and "private" in (result.error or "")
    assert contacted == []
