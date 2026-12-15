"""Own number or the platform's: a workspace may bring its own numbers, and otherwise uses ours.

Calls: a campaign that attaches a caller ID calls from it; one that attaches none calls from the
platform's number, over the platform's trunks, under the same dial checks. WhatsApp: a workspace
may connect its own WhatsApp Business number; until it does, and after it disconnects it, its
follow-ups go out from the platform's number.

Runs against the test database as the restricted application role. The clock is
Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update

from reachloop.api.app import build_container, create_app
from reachloop.api.deps import Container
from reachloop.channels.whatsapp import RecordingWhatsAppSender, WhatsAppCredentials
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender
from reachloop.db.models import (
    AuditEvent,
    CallAttempt,
    JourneyJob,
    OptOut,
    WhatsAppAccount,
    WhatsAppSend,
)
from reachloop.services.dialler import Dialler, RecordingDispatcher
from reachloop.worker import build_runner
from tests.factories import NOW, answer, scripted_gateway
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import PLATFORM_NUMBER, credit, delivery, ours, rows, signed
from tests.integration.test_post_call_loop import (
    Clock,
    connected,
    dial,
    ready_campaign,
    report,
)

pytestmark = pytest.mark.integration

PLATFORM_CALLER = "+911409876543"
OWN_NUMBER = "2065550002"  # a workspace's own phone number id at the provider
OWN_TOKEN = "EAAG-own-" + "x" * 32


# --- Calls -----------------------------------------------------------------------------------


@pytest.fixture
async def platform_calling(settings, admin_db) -> AsyncIterator[tuple[Container, httpx.AsyncClient]]:
    """An API whose platform has a declared 140-series calling number on a Sarvam connection."""
    configured = settings.model_copy(
        update={
            "platform_caller_number": PLATFORM_CALLER,
            "platform_caller_declaration_ref": "PLATFORM-A2P-1",
            "sarvam_agents_api_key": SecretStr("sarvam-agents-key"),
            "sarvam_org_id": "org1",
            "sarvam_workspace_id": "ws1",
            "sarvam_app_id": "reachloop-agent",
            "sarvam_app_version": 3,
            "sarvam_connection_id": "conn_platform",
        }
    )
    container = build_container(configured)
    container.clock = lambda: NOW
    app = create_app(container=container)
    app.state.container = container
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield container, http
    await container.db.dispose()


async def test_a_campaign_without_a_caller_id_calls_from_the_platforms_number(
    platform_calling, admin_db, new_workspace
):
    container, client = platform_calling
    workspace_id, key, campaign_id, _ = await ready_campaign(
        client, admin_db, new_workspace, own_caller_id=False
    )
    h = auth(key)

    number = (await client.get("/v1/platform-caller-id", headers=h)).json()
    assert number == {
        "number_e164": PLATFORM_CALLER,
        "series": "140",
        "declared": True,
        "any_series": False,
        "trunks_configured": True,
    }
    preview = (await client.get(f"/v1/campaigns/{campaign_id}/eligibility", headers=h)).json()
    assert preview["callable_now"] == 5

    await credit(admin_db, workspace_id, "1000", "invoice-platform-number")
    started = await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)
    assert started.status_code == 201, started.text
    dispatcher = RecordingDispatcher()
    dialler = Dialler(
        container.settings.model_copy(update={"dial_starts_per_tick": 50}),
        container.db,
        container.calls,
        container.agent_calls,
        dispatcher,
        Clock(NOW),
    )
    await dialler.tick()
    jobs = ours(dispatcher, workspace_id)
    assert len(jobs) == 5
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == jobs[0].attempt_id)
    assert attempt.caller_id_id is None  # no caller ID of the workspace's own

    context = (
        await client.get(
            f"/v1/agent/attempts/{jobs[0].attempt_id}/context",
            headers={"Authorization": f"Bearer {jobs[0].token}"},
        )
    ).json()
    assert context["caller_number"] == PLATFORM_CALLER
    assert context["connection_id"] == "conn_platform"
    assert jobs[0].context.caller_number == PLATFORM_CALLER  # what the dialler sends to Sarvam
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs/current/stop", headers=h)).status_code == 200


async def test_a_campaign_without_a_caller_id_cannot_publish_while_the_platform_has_none(
    client, admin_db, new_workspace
):
    # The shared test API has no platform calling number.
    _, key = await new_workspace(a2p_declaration_ref="A2P-2026-0043")
    h = auth(key)
    assert (await client.get("/v1/platform-caller-id", headers=h)).json() == {
        "number_e164": None,
        "series": None,
        "declared": False,
        "any_series": False,
        "trunks_configured": False,
    }
    campaign = (await client.post("/v1/campaigns", json={"name": "No number"}, headers=h)).json()
    refused = await client.post(f"/v1/campaigns/{campaign['id']}/versions/1/publish", headers=h)
    assert refused.status_code == 422
    codes = {f["code"] for f in refused.json()["error"]["details"]}
    assert "caller_id_missing" in codes


# --- WhatsApp --------------------------------------------------------------------------------


@pytest.fixture
def platform_whatsapp(app_container, settings, monkeypatch):
    monkeypatch.setattr(
        app_container,
        "settings",
        settings.model_copy(
            update={
                "whatsapp_app_secret": SecretStr("app-secret"),
                "whatsapp_verify_token": SecretStr("verify-me"),
                "whatsapp_phone_number_id": PLATFORM_NUMBER,
                "whatsapp_business_account_id": "2000001",
                "whatsapp_display_number": "+91 98100 00000",
            }
        ),
    )


OWN = {
    "phone_number_id": OWN_NUMBER,
    "waba_id": "2000002",
    "display_number": "+91 98470 00001",
    "access_token": OWN_TOKEN,
}


async def test_a_workspace_can_connect_its_own_whatsapp_number_or_use_the_platforms(
    client, admin_db, app_container, monkeypatch, new_workspace, platform_whatsapp
):
    workspace_id, key = await new_workspace(name="Own Number School")
    _, other_key = await new_workspace(name="Neighbour School")
    h = auth(key)

    # Until it connects one, a workspace sends from the platform's number.
    number = (await client.get("/v1/whatsapp-number", headers=h)).json()
    assert number == {
        "source": "platform",
        "display_number": "+91 98100 00000",
        "sending": False,
        "receiving_replies": True,
        "platform_display_number": "+91 98100 00000",
        "own_account": None,
    }
    assert (await client.delete("/v1/whatsapp-account", headers=h)).status_code == 404

    platform = await client.put(
        "/v1/whatsapp-account", json={**OWN, "phone_number_id": PLATFORM_NUMBER}, headers=h
    )
    assert platform.status_code == 409 and platform.json()["error"]["code"] == "whatsapp_number_is_platform"

    connected_number = await client.put("/v1/whatsapp-account", json=OWN, headers=h)
    assert connected_number.status_code == 200, connected_number.text
    body = connected_number.json()
    assert (body["source"], body["display_number"]) == ("own", "+91 98470 00001")
    assert body["own_account"]["phone_number_id"] == OWN_NUMBER and body["own_account"]["status"] == "active"
    assert OWN_TOKEN not in connected_number.text
    [account] = await rows(admin_db, workspace_id, WhatsAppAccount)
    assert account.access_token_ciphertext and OWN_TOKEN.encode() not in account.access_token_ciphertext

    taken = await client.put("/v1/whatsapp-account", json=OWN, headers=auth(other_key))
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "whatsapp_number_taken"

    # Template sync reads the workspace's own business account with its own token.
    asked: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"data": []})

    cloud = CloudApiWhatsAppSender(
        WhatsAppCredentials(PLATFORM_NUMBER, "EAAG-platform-token"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    monkeypatch.setattr(app_container, "whatsapp_cloud", cloud)
    assert (await client.post("/v1/whatsapp-templates/sync", headers=h)).status_code == 200
    [request] = asked
    assert request.url.path.endswith("/2000002/message_templates")
    assert request.headers["authorization"] == f"Bearer {OWN_TOKEN}"

    # A STOP sent to the workspace's own number reaches that workspace, with no send to route by.
    stop = {"id": "wamid.OWN-STOP", "from": "919810000077", "timestamp": "1765172200", "type": "text"}
    raw, headers = signed(delivery(OWN_NUMBER, messages=[{**stop, "text": {"body": "STOP"}}]))
    received = (await client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)).json()
    assert received == {"stored": 1, "duplicates": 0, "unknown_number": 0, "unrouted": 0}
    assert len(await rows(admin_db, workspace_id, OptOut)) == 1

    # Disconnecting goes back to the platform's number and erases the token; replies and STOP
    # sent to the old number still reach the workspace.
    back = await client.delete("/v1/whatsapp-account", headers=h)
    assert back.status_code == 200 and back.json()["source"] == "platform"
    [account] = await rows(admin_db, workspace_id, WhatsAppAccount)
    assert (account.status, account.access_token_ciphertext) == ("disconnected", None)
    later = {**stop, "id": "wamid.OWN-STOP-2", "from": "919810000078", "text": {"body": "STOP"}}
    raw, headers = signed(delivery(OWN_NUMBER, messages=[later]))
    assert (await client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)).json()["stored"] == 1
    assert len(await rows(admin_db, workspace_id, OptOut)) == 2

    # Connecting it again reuses the record.
    again = await client.put("/v1/whatsapp-account", json=OWN, headers=h)
    assert again.status_code == 200 and again.json()["source"] == "own"
    assert len(await rows(admin_db, workspace_id, WhatsAppAccount)) == 1
    actions = [
        e.action for e in await rows(admin_db, workspace_id, AuditEvent) if "whatsapp_account" in e.action
    ]
    assert actions.count("whatsapp_account.connected") == 2
    assert actions.count("whatsapp_account.disconnected") == 1


async def test_follow_ups_go_out_from_the_workspaces_own_number_when_it_connected_one(
    client, admin_db, app_container, settings, new_workspace, platform_whatsapp
):
    workspace_id, key, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    own = {**OWN, "phone_number_id": "2065550009", "display_number": "+91 98470 00009"}
    assert (await client.put("/v1/whatsapp-account", json=own, headers=auth(key))).status_code == 200

    clock = Clock(NOW + timedelta(minutes=3))
    gateway, _ = scripted_gateway(answer())
    sender = RecordingWhatsAppSender()
    runner = build_runner(settings, db=app_container.db, gateway=gateway, whatsapp=sender, clock=clock)
    ramesh = contacts["Ramesh Nair"]
    attempt_id = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    await report(app_container, workspace_id, attempt_id, connected(attempt_id), clock.now)
    await runner.run_until_idle()
    clock.now += timedelta(minutes=5)  # the confirmation waits five minutes after the call
    await runner.run_until_idle()

    [sent] = sender.sent
    assert sent.template == "visit_confirmation"
    assert sent.credentials == WhatsAppCredentials("2065550009", OWN_TOKEN)
    # Only sends from the shared platform number need routing records.
    assert await rows(admin_db, workspace_id, WhatsAppSend) == []

    # The journey worker takes due jobs from every workspace; leave none behind for other tests.
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == workspace_id, JourneyJob.status.in_(("scheduled", "running")))
            .values(status="skipped")
        )
