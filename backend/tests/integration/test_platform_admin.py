"""The platform admin: platform keys, every workspace, money, keys, support access, holds and logs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from reachloop.db.models import JourneyJob, PlatformAdmin, PlatformAuditEvent, Workspace
from reachloop.db.session import Database
from reachloop.observability import tracing
from reachloop.services import platform
from reachloop.services.holds import RECHECK_AFTER, Holds, holds, tracing_switch
from reachloop.services.journeys import _sends_whatsapp
from tests.factories import NOW, answer
from tests.integration import test_post_call_loop
from tests.integration.conftest import APP_URL, auth
from tests.integration.test_post_call_loop import Clock, connected, dial, ready_campaign, report

pytestmark = pytest.mark.integration

P = "/v1/platform"
make_runner = test_post_call_loop.make_runner  # the post-call tests' runner fixture, shared


@pytest.fixture
async def platform_key(admin_db: Database) -> str:
    async with admin_db.platform() as session:
        key, _ = await platform.issue_admin(
            session, name="Asha", email=None, allowed_cidrs=[], created_by="test"
        )
    return key


@pytest.fixture
async def app_db(migrated):
    db = Database(APP_URL, pool_size=2)
    yield db
    await db.dispose()


@pytest.fixture
def real_clock(app_container, monkeypatch):
    """Support keys expire against the database's own clock, so these tests use the real time."""
    monkeypatch.setattr(app_container, "clock", lambda: datetime.now(UTC))


@pytest.fixture(autouse=True)
async def controls_reset(admin_db: Database):
    yield
    async with admin_db.platform() as session:
        await session.execute(
            text(
                "UPDATE platform_controls SET calls_paused = false, whatsapp_paused = false, llm_tracing = true"
            )
        )
    tracing.set_switch(True)


# --- Keys keep to their own routes ------------------------------------------------------------


async def test_platform_and_workspace_keys_each_open_only_their_own_routes(
    client, platform_key, new_workspace
):
    _, owner = await new_workspace()
    me = await client.get(f"{P}/me", headers=auth(platform_key))
    assert me.status_code == 200 and me.json()["name"] == "Asha"
    assert platform_key.startswith("rlp_")

    assert (await client.get(f"{P}/me", headers=auth(owner))).status_code == 401
    assert (await client.get("/v1/workspace", headers=auth(platform_key))).status_code == 401
    assert (await client.get(f"{P}/me")).status_code == 401
    assert (await client.get(f"{P}/me", headers=auth("rlp_nothing_here"))).status_code == 401


async def test_a_revoked_or_out_of_range_platform_key_is_refused(client, admin_db, platform_key):
    async with admin_db.platform() as session:
        other, row = await platform.issue_admin(
            session, name="Ravi", email=None, allowed_cidrs=["203.0.113.0/24"], created_by="test"
        )
    # The test client's address is not in Ravi's range.
    assert (await client.get(f"{P}/me", headers=auth(other))).status_code == 403

    revoked = await client.post(f"{P}/admins/{row.id}/revoke", headers=auth(platform_key))
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert (await client.get(f"{P}/me", headers=auth(other))).status_code == 401


async def test_an_admin_cannot_revoke_their_own_key_and_new_admins_get_a_key_once(client, platform_key):
    me = (await client.get(f"{P}/me", headers=auth(platform_key))).json()
    refused = await client.post(f"{P}/admins/{me['id']}/revoke", headers=auth(platform_key))
    assert refused.status_code == 409

    added = await client.post(f"{P}/admins", json={"name": "Meera"}, headers=auth(platform_key))
    assert added.status_code == 201
    body = added.json()
    assert body["key"].startswith("rlp_") and body["prefix"] == body["key"][: len(body["prefix"])]
    assert (await client.get(f"{P}/me", headers=auth(body["key"]))).json()["name"] == "Meera"
    listed = (await client.get(f"{P}/admins", headers=auth(platform_key))).json()
    assert "key" not in listed[0]


# --- Workspaces ---------------------------------------------------------------------------------


async def test_creating_a_workspace_gives_a_working_owner_key_and_opening_credit(client, platform_key):
    created = await client.post(
        f"{P}/workspaces",
        json={
            "name": "Hillside School",
            "plan": "starter",
            "opening_credit_inr": "2500",
            "opening_credit_ref": f"INV-{uuid.uuid4().hex[:6]}",
        },
        headers=auth(platform_key),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["workspace"]["plan"] == "starter"
    assert body["workspace"]["balance_inr"] == "2500.00"
    owner = body["owner_key"]
    workspace = await client.get("/v1/workspace", headers=auth(owner))
    assert workspace.status_code == 200 and workspace.json()["name"] == "Hillside School"

    listed = (await client.get(f"{P}/workspaces", headers=auth(platform_key))).json()
    assert body["workspace"]["id"] in {w["id"] for w in listed}


async def test_opening_credit_needs_its_reference(client, platform_key):
    refused = await client.post(
        f"{P}/workspaces",
        json={"name": "No Ref School", "opening_credit_inr": "100"},
        headers=auth(platform_key),
    )
    assert refused.status_code == 422


async def test_changing_a_workspace_is_logged_in_both_logs(client, admin_db, platform_key, new_workspace):
    workspace_id, _ = await new_workspace("Old Name")
    patched = await client.patch(
        f"{P}/workspaces/{workspace_id}",
        json={"name": "New Name", "plan": "growth", "voice_rate_inr_per_minute": "4.5"},
        headers=auth(platform_key),
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert (body["name"], body["plan"], body["voice_rate_inr_per_minute"]) == ("New Name", "growth", "4.5")
    assert body["log"][0]["action"] == "platform.workspace_updated"
    assert body["log"][0]["actor_type"] == "platform"

    log = (
        await client.get(f"{P}/audit", params={"workspace_id": str(workspace_id)}, headers=auth(platform_key))
    ).json()
    assert log[0]["action"] == "workspace_updated" and log[0]["admin_name"] == "Asha"
    assert log[0]["workspace_name"] == "New Name"


# --- Suspension ---------------------------------------------------------------------------------


async def test_a_suspended_workspace_cannot_sign_in_until_reactivated(client, platform_key, new_workspace):
    workspace_id, owner = await new_workspace()
    short = await client.post(
        f"{P}/workspaces/{workspace_id}/suspend", json={"reason": "x"}, headers=auth(platform_key)
    )
    assert short.status_code == 422  # a reason has words

    suspended = await client.post(
        f"{P}/workspaces/{workspace_id}/suspend",
        json={"reason": "Invoice unpaid for 60 days"},
        headers=auth(platform_key),
    )
    assert suspended.status_code == 200 and suspended.json()["status"] == "suspended"
    refused = await client.get("/v1/workspace", headers=auth(owner))
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "workspace_suspended"

    back = await client.post(f"{P}/workspaces/{workspace_id}/reactivate", json={}, headers=auth(platform_key))
    assert back.json()["status"] == "active"
    assert (await client.get("/v1/workspace", headers=auth(owner))).status_code == 200


async def test_suspension_and_pauses_hold_the_dialler_and_the_worker(
    client, admin_db, app_db, platform_key, new_workspace
):
    workspace_id, _ = await new_workspace()
    async with app_db.tenant(workspace_id) as session:
        assert await holds(session, workspace_id) == Holds()

    await client.put(
        f"{P}/controls",
        json={"calls_paused": True, "whatsapp_paused": False, "reason": "Carrier outage"},
        headers=auth(platform_key),
    )
    async with app_db.tenant(workspace_id) as session:
        held = await holds(session, workspace_id)
    assert held.no_calls and not held.no_whatsapp

    await client.post(
        f"{P}/workspaces/{workspace_id}/suspend",
        json={"reason": "Abuse report under review"},
        headers=auth(platform_key),
    )
    async with app_db.tenant(workspace_id) as session:
        held = await holds(session, workspace_id)
    assert held.suspended and held.no_whatsapp


async def test_pausing_needs_a_reason_and_is_logged(client, platform_key):
    refused = await client.put(
        f"{P}/controls", json={"calls_paused": False, "whatsapp_paused": True}, headers=auth(platform_key)
    )
    assert refused.status_code == 422
    paused = await client.put(
        f"{P}/controls",
        json={"calls_paused": False, "whatsapp_paused": True, "reason": "Meta quality rating dropped"},
        headers=auth(platform_key),
    )
    assert paused.status_code == 200 and paused.json()["whatsapp_paused"] is True
    log = (await client.get(f"{P}/audit", headers=auth(platform_key))).json()
    assert log[0]["action"] == "controls_changed"
    assert log[0]["data"]["after"] == {"calls_paused": False, "whatsapp_paused": True}


async def test_the_tracing_switch_reaches_every_process_and_is_logged(
    client, app_db, platform_key, new_workspace
):
    _, owner = await new_workspace()
    assert (await client.get(f"{P}/tracing", headers=auth(owner))).status_code in (401, 403)
    shown = (await client.get(f"{P}/tracing", headers=auth(platform_key))).json()
    assert shown["switch_on"] is True

    off = await client.put(f"{P}/tracing", json={"enabled": False}, headers=auth(platform_key))
    assert off.status_code == 200
    assert off.json()["switch_on"] is False and off.json()["active"] is False
    # The API follows at once; the worker and dialler read it as the app role, as here.
    assert tracing.status().switch_on is False
    async with app_db.unscoped() as session:
        assert await tracing_switch(session) is False
    log = (await client.get(f"{P}/audit", headers=auth(platform_key))).json()
    assert log[0]["action"] == "tracing_changed"
    assert log[0]["data"] == {"before": True, "after": False}

    await client.put(f"{P}/tracing", json={"enabled": True}, headers=auth(platform_key))
    async with app_db.unscoped() as session:
        assert await tracing_switch(session) is True


async def test_a_suspended_workspace_s_jobs_wait_without_using_an_attempt(
    client, admin_db, app_container, platform_key, new_workspace, make_runner
):
    workspace_id, _, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    clock = Clock(NOW + timedelta(minutes=3))
    runner, _, _ = make_runner(answer(), clock=clock)
    attempt = await dial(app_container, workspace_id, campaign_id, contacts["Ramesh Nair"], NOW)
    await report(app_container, workspace_id, attempt, connected(attempt), clock.now)
    await client.post(
        f"{P}/workspaces/{workspace_id}/suspend",
        json={"reason": "Checking a complaint"},
        headers=auth(platform_key),
    )

    await runner.run_due(50)
    async with admin_db.tenant(workspace_id) as session:
        job = await session.scalar(
            select(JourneyJob).where(JourneyJob.call_attempt_id == attempt, JourneyJob.kind == "analyse_call")
        )
    assert job is not None and job.status == "scheduled"
    assert job.attempts == 0 and job.last_error == "held: workspace suspended"
    assert job.run_at == clock.now + RECHECK_AFTER

    await client.post(f"{P}/workspaces/{workspace_id}/reactivate", json={}, headers=auth(platform_key))
    clock.now = job.run_at
    await runner.run_until_idle()
    async with admin_db.tenant(workspace_id) as session:
        job = await session.get(JourneyJob, job.id)
    assert job is not None and job.status == "done"


def test_a_whatsapp_pause_holds_only_the_jobs_that_send():
    def job(kind: str, action: str | None = None) -> JourneyJob:
        return JourneyJob(kind=kind, step={"action": action} if action else {})

    assert _sends_whatsapp(job("whatsapp_reply")) and _sends_whatsapp(job("assistant_turn"))
    assert _sends_whatsapp(job("playbook_step", "send_whatsapp"))
    assert not _sends_whatsapp(job("playbook_step", "create_task"))
    assert not _sends_whatsapp(job("analyse_call"))


# --- Money --------------------------------------------------------------------------------------


async def test_credit_is_added_once_per_reference_and_corrections_need_a_note(
    client, platform_key, new_workspace
):
    workspace_id, owner = await new_workspace()
    url = f"{P}/workspaces/{workspace_id}/credits"
    added = await client.post(url, json={"amount_inr": "5000", "ref": "INV-1"}, headers=auth(platform_key))
    assert added.status_code == 201 and added.json()["balance_inr"] == "5000.00"
    again = await client.post(url, json={"amount_inr": "5000", "ref": "INV-1"}, headers=auth(platform_key))
    assert again.status_code == 409

    no_note = await client.post(url, json={"amount_inr": "-200", "ref": "FIX-1"}, headers=auth(platform_key))
    assert no_note.status_code == 422
    fixed = await client.post(
        url, json={"amount_inr": "-200", "ref": "FIX-1", "note": "Double top-up"}, headers=auth(platform_key)
    )
    assert fixed.json()["balance_inr"] == "4800.00"

    detail = (await client.get(f"{P}/workspaces/{workspace_id}", headers=auth(platform_key))).json()
    assert detail["balance_inr"] == "4800.00" and detail["spend_30d_inr"] == "0.00"
    # The workspace's own key still cannot add credit to itself: there is no such route for it.
    assert (
        await client.post(url, json={"amount_inr": "1", "ref": "x"}, headers=auth(owner))
    ).status_code == 401


# --- Keys and support access -------------------------------------------------------------------


async def test_issuing_and_revoking_a_workspace_key(client, platform_key, new_workspace):
    workspace_id, _ = await new_workspace()
    issued = await client.post(
        f"{P}/workspaces/{workspace_id}/keys",
        json={"name": "Counsellor desk", "role": "counsellor"},
        headers=auth(platform_key),
    )
    assert issued.status_code == 201
    key = issued.json()
    assert (await client.get("/v1/workspace", headers=auth(key["key"]))).status_code == 200
    revoked = await client.post(
        f"{P}/workspaces/{workspace_id}/keys/{key['id']}/revoke",
        json={"reason": "Staff left"},
        headers=auth(platform_key),
    )
    assert revoked.json()["status"] == "revoked"
    assert (await client.get("/v1/workspace", headers=auth(key["key"]))).status_code == 401


async def test_support_access_is_owner_level_time_limited_and_visible_to_the_workspace(
    client, platform_key, new_workspace, real_clock
):
    workspace_id, owner = await new_workspace()
    short = await client.post(
        f"{P}/workspaces/{workspace_id}/access", json={"reason": "help"}, headers=auth(platform_key)
    )
    assert short.status_code == 422
    opened = await client.post(
        f"{P}/workspaces/{workspace_id}/access",
        json={"reason": "Ticket 4411: campaign will not publish", "minutes": 30},
        headers=auth(platform_key),
    )
    assert opened.status_code == 201, opened.text
    access = opened.json()
    assert (await client.get("/v1/workspace", headers=auth(access["key"]))).status_code == 200

    # It works while the workspace is suspended, when the workspace's own keys do not.
    await client.post(
        f"{P}/workspaces/{workspace_id}/suspend",
        json={"reason": "Checking a complaint"},
        headers=auth(platform_key),
    )
    assert (await client.get("/v1/workspace", headers=auth(owner))).status_code == 403
    assert (await client.get("/v1/workspace", headers=auth(access["key"]))).status_code == 200

    detail = (await client.get(f"{P}/workspaces/{workspace_id}", headers=auth(platform_key))).json()
    support = [k for k in detail["keys"] if k["support"]]
    assert len(support) == 1 and support[0]["purpose"] == "Ticket 4411: campaign will not publish"
    assert "platform.support_access_opened" in {e["action"] for e in detail["log"]}

    ended = await client.post(
        f"{P}/workspaces/{workspace_id}/keys/{access['key_id']}/revoke", json={}, headers=auth(platform_key)
    )
    assert ended.json()["status"] == "revoked"
    assert (await client.get("/v1/workspace", headers=auth(access["key"]))).status_code == 401


# --- Overview and health ------------------------------------------------------------------------


async def test_overview_sums_every_workspace(client, platform_key, new_workspace):
    workspace_id, _ = await new_workspace()
    overview = await client.get(f"{P}/overview", headers=auth(platform_key))
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["workspaces"] >= 1 and body["health"]["database"] == "ok"
    assert str(workspace_id) in {w["id"] for w in body["low_balance"]}


# --- The database keeps platform data to platform sessions -------------------------------------


async def test_workspace_sessions_see_no_platform_rows_or_other_workspaces(
    app_db, admin_db, platform_key, new_workspace
):
    first, _ = await new_workspace("First")
    second, _ = await new_workspace("Second")
    async with app_db.tenant(first) as session:
        assert (await session.scalars(select(PlatformAdmin))).all() == []
        assert (await session.scalars(select(PlatformAuditEvent))).all() == []
        seen = set((await session.scalars(text("SELECT id FROM workspaces"))).all())
        assert seen == {first}
    async with app_db.platform() as session:
        seen = set((await session.scalars(text("SELECT id FROM workspaces"))).all())
        assert {first, second} <= seen
        # A platform session with no workspace set writes into none.
        changed = await session.execute(update(Workspace).where(Workspace.id == second).values(name="Taken"))
        assert changed.rowcount == 0


async def test_the_platform_log_is_append_only(app_db, client, platform_key):
    await client.get(f"{P}/me", headers=auth(platform_key))
    async with app_db.platform() as session:
        session.add(PlatformAuditEvent(actor="test", action="probe"))
    with pytest.raises(DBAPIError):
        async with app_db.platform() as session:
            await session.execute(update(PlatformAuditEvent).values(reason="rewritten"))
