"""The MVP loop end to end: run approval, the dialler, the agent API and its tools, billing,
WhatsApp webhooks, knowledge sets and campaign results.

Runs against the test database as the restricted application role. Voice calls are not placed:
the dialler's dispatcher records jobs, the test plays the Sarvam-hosted agent's tools through the
agent API with the job's token, then delivers Sarvam's result webhook. The clock is
Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, update

from reachloop.agent.contract import CallResult, UsageReport
from reachloop.channels.whatsapp import WhatsAppCredentials
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender
from reachloop.db.models import (
    AuditEvent,
    CallAttempt,
    CallTranscript,
    Campaign,
    CampaignContact,
    CampaignRun,
    ConsentRecord,
    CreditEntry,
    JourneyJob,
    Message,
    OptOut,
    Task,
    ToolInvocation,
    UsageRecord,
    VisitSlot,
    WhatsAppTemplateRecord,
)
from reachloop.domain.calls.results import SystemOutcome
from reachloop.knowledge.fact_sheet import FactSheetExtractor
from reachloop.llm.types import ProviderError
from reachloop.prompts import prompt_registry
from reachloop.security.crypto import keyed_hash
from reachloop.services.billing import charge, top_up
from reachloop.services.calls import FAILURE_RETRY_DELAY
from reachloop.services.common import SYSTEM, ServiceError
from reachloop.services.dialler import Dialler, RecordingDispatcher
from reachloop.services.inbound import record_send
from tests.factories import NOW, ist, make_transcript, scripted_gateway
from tests.integration.conftest import auth
from tests.integration.test_post_call_loop import Clock, ready_campaign

pytestmark = pytest.mark.integration


@pytest.fixture
async def campaign(client, admin_db, new_workspace):
    ready = await ready_campaign(client, admin_db, new_workspace)
    yield ready
    # The journey worker takes due jobs from every workspace; leave none behind for other tests.
    async with admin_db.tenant(ready[0]) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == ready[0], JourneyJob.status.in_(("scheduled", "running")))
            .values(status="skipped")
        )


@pytest.fixture
def make_dialler(settings, app_container):
    def make(*, fail: bool = False, clock: Clock | None = None) -> tuple[Dialler, RecordingDispatcher]:
        dispatcher = RecordingDispatcher(fail=fail)
        dialler = Dialler(
            settings.model_copy(update={"dial_starts_per_tick": 50}),
            app_container.db,
            app_container.calls,
            app_container.agent_calls,
            dispatcher,
            clock or Clock(NOW),
        )
        return dialler, dispatcher

    return make


async def credit(admin_db, workspace_id: uuid.UUID, amount: str, ref: str) -> None:
    async with admin_db.tenant(workspace_id) as session:
        await top_up(session, SYSTEM, workspace_id, amount=Decimal(amount), ref=ref)


async def rows(admin_db, workspace_id, model, *where):
    # The admin role owns the tables, so row-level security does not confine it: filter explicitly.
    async with admin_db.tenant(workspace_id) as session:
        return list(await session.scalars(select(model).where(model.workspace_id == workspace_id, *where)))


def ours(dispatcher: RecordingDispatcher, workspace_id: uuid.UUID):
    return [job for job in dispatcher.jobs if job.workspace_id == workspace_id]


# --- Runs, the dialler and the agent API -------------------------------------------------------


async def test_a_run_is_approved_then_the_agent_books_a_visit_and_the_call_is_billed(
    campaign, client, admin_db, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)

    refused = await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "credits_low"
    await credit(admin_db, workspace_id, "1000", "invoice-1")
    started = await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)
    assert started.status_code == 201, started.text
    assert started.json()["started_by"].startswith("api_key:")
    again = await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)
    assert again.json()["error"]["code"] == "run_active"

    dialler, dispatcher = make_dialler()
    await dialler.tick()
    jobs = ours(dispatcher, workspace_id)
    assert len(jobs) == 5
    attempts = {a.id: a for a in await rows(admin_db, workspace_id, CallAttempt)}
    first_two = {attempts[job.attempt_id].contact_id for job in jobs[:2]}
    assert first_two == {contacts["Suresh Kumar"], contacts["Joseph Thomas"]}  # newest enquiries first
    await dialler.tick()
    assert len(ours(dispatcher, workspace_id)) == 5  # everyone is in a call

    ramesh_job = next(j for j in jobs if attempts[j.attempt_id].contact_id == contacts["Ramesh Nair"])
    other_job = next(j for j in jobs if j is not ramesh_job)
    agent = {"Authorization": f"Bearer {ramesh_job.token}"}
    base = f"/v1/agent/attempts/{ramesh_job.attempt_id}"

    assert (await client.get(f"{base}/context")).status_code == 401
    assert (
        await client.get(f"{base}/context", headers={"Authorization": "Bearer agt.x.y"})
    ).status_code == 401
    wrong = await client.get(f"{base}/context", headers={"Authorization": f"Bearer {other_job.token}"})
    assert wrong.status_code == 403
    context = (await client.get(f"{base}/context", headers=agent)).json()
    assert context["call_to"] == "+919810000001"
    assert "Greenfield Academy" in context["opening_text"] and "{" not in context["opening_text"]
    assert {"book_visit", "mark_do_not_call", "end_call", "record_whatsapp_opt_in"} <= {
        t["name"] for t in context["tools"]
    }
    assert context["caller_number"] == "+911401234567"

    slot = await client.post(
        "/v1/visit-slots",
        json={
            "starts_at": ist(2026, 12, 12, 10, 30).isoformat(),
            "ends_at": ist(2026, 12, 12, 11, 30).isoformat(),
            "capacity": 4,
        },
        headers=h,
    )
    assert slot.status_code == 201, slot.text
    slot_id = slot.json()["id"]

    async def tool(name: str, arguments: dict) -> dict:
        response = await client.post(f"{base}/tools/{name}", json={"arguments": arguments}, headers=agent)
        assert response.status_code == 200, response.text
        return response.json()

    early = await tool("book_visit", {"slot_id": slot_id, "visitors": 2})
    assert not early["ok"] and "list_visit_slots" in early["error"]
    listed = await tool("list_visit_slots", {"from_date": "2026-12-10", "to_date": "2026-12-13"})
    assert listed["ok"] and listed["result"]["slots"][0]["slot_id"] == slot_id
    assert "Saturday 12 December" in listed["result"]["slots"][0]["spoken"]
    booked = await tool("book_visit", {"slot_id": slot_id, "visitors": 2})
    assert booked["ok"] and booked["result"]["starts_at"].startswith("2026-12-12T10:30")
    assert (await tool("book_visit", {"slot_id": slot_id, "visitors": 2}))["ok"]  # the same booking again
    too_late = await tool("schedule_callback", {"date": "2026-12-08", "time": "22:00"})
    assert not too_late["ok"] and "09:00 to 21:00" in too_late["error"]
    unknown = await tool("transfer_call", {})
    assert not unknown["ok"] and "not available" in unknown["error"]
    malformed = await tool("book_visit", {"slot_id": slot_id})
    assert not malformed["ok"] and "Invalid arguments" in malformed["error"]
    lookup = await tool("lookup_knowledge", {"query": "hostel fees for grade 6"})
    assert lookup["ok"] and lookup["result"]["answer_found"] is False
    assert (await tool("record_whatsapp_opt_in", {}))["ok"]

    [stored_slot] = await rows(admin_db, workspace_id, VisitSlot)
    assert stored_slot.booked == 2
    [question] = await rows(admin_db, workspace_id, Task, Task.kind == "question")
    assert "hostel fees" in question.reason
    consents = await rows(
        admin_db, workspace_id, ConsentRecord, ConsentRecord.proof_ref.like("call_attempt:%")
    )
    assert [c.channel for c in consents] == ["whatsapp"]
    invocations = await rows(
        admin_db, workspace_id, ToolInvocation, ToolInvocation.call_attempt_id == ramesh_job.attempt_id
    )
    assert len(invocations) == 9 and sum(i.ok for i in invocations) == 5

    # Sarvam posts the call's result, echoing the metadata the dialler sent with the call.
    transcript = make_transcript(ramesh_job.attempt_id)
    sarvam = {
        "attempt_id": "sarvam-attempt-1",
        "status": "connected",
        "channel_info": {"channel_type": "v2v", "channel_provider": "vobiz"},
        "app_id": "reachloop-agent",
        "app_version": 3,
        "duration": 150,
        "interaction_id": "20261208/abc123",
        "failure_reason": None,
        "final_agent_variables": {},
        "webhook_config": {
            "url": "https://api.example/v1/webhooks/sarvam/calls",
            "metadata": {
                "reachloop_attempt_id": str(ramesh_job.attempt_id),
                "reachloop_token": ramesh_job.token,
            },
        },
        "interaction_transcript": [
            {"role": "user" if t.speaker.value == "caller" else "agent", "en_text": t.text}
            for t in transcript.turns
        ],
    }
    webhook = "/v1/webhooks/sarvam/calls"
    unsigned = {**sarvam, "webhook_config": None}
    assert (await client.post(webhook, json=unsigned)).status_code == 401
    forged = {
        **sarvam,
        "webhook_config": {
            "metadata": {
                "reachloop_attempt_id": str(ramesh_job.attempt_id),
                "reachloop_token": other_job.token,
            }
        },
    }
    assert (await client.post(webhook, json=forged)).status_code == 403
    for _ in range(2):  # a repeated delivery changes nothing
        reported = await client.post(webhook, json=sarvam)
        assert reported.status_code == 200, reported.text
        assert reported.json()["system_outcome"] == "connected"  # a visit was booked on the call
    [called] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == ramesh_job.attempt_id)
    assert called.duration_seconds == 150
    [stored] = await rows(admin_db, workspace_id, CallTranscript, CallTranscript.call_attempt_id == called.id)
    assert stored.turn_count == len(transcript.turns)
    [provider] = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.provider_result")
    assert provider.data["provider_attempt_id"] == "sarvam-attempt-1"
    assert provider.data["over_max_length"] is False  # 150 s is inside the 8-minute hard stop
    ledger = await rows(
        admin_db, workspace_id, CreditEntry, CreditEntry.ref == f"call:{ramesh_job.attempt_id}"
    )
    assert [entry.delta_inr for entry in ledger] == [Decimal("-12.50")]  # 150 s at ₹5 a minute
    usage = await rows(admin_db, workspace_id, UsageRecord, UsageRecord.source_id == ramesh_job.attempt_id)
    assert {u.kind for u in usage} == {"sarvam:voice_agent", "telephony:sarvam_line"}
    finished = await client.get(f"{base}/context", headers=agent)
    assert finished.status_code == 409 and finished.json()["error"]["code"] == "call_finished"

    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["contacts"]["total"] == 5 and funnel["visits"] == {
        "booked": 1,
        "visitors": 2,
        "attended": 0,
        "no_show": 0,
        "confirmed": 0,
        "unmarked": 0,
    }
    assert funnel["calls"]["system_outcomes"]["connected"] == 1 and funnel["spend_inr"]["calls"] == "12.50"
    assert funnel["spend_inr"]["per_visit_booked"] == "12.50"
    export = await client.get(f"/v1/campaigns/{campaign_id}/export.csv", headers=h)
    assert export.status_code == 200 and export.headers["content-type"].startswith("text/csv")
    lines = export.text.splitlines()
    assert lines[0].startswith("contact_name,phone,status") and len(lines) == 6
    assert "******0001" in export.text and "9810000001" not in export.text
    assert await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "campaign.exported")

    stopped = await client.post(f"/v1/campaigns/{campaign_id}/runs/current/stop", headers=h)
    assert stopped.json()["status"] == "stopped"


async def test_the_dialler_pauses_the_run_when_the_provider_refuses_the_account(
    campaign, client, admin_db, make_dialler
):
    workspace_id, key, campaign_id, _ = campaign
    h = auth(key)
    await credit(admin_db, workspace_id, "100", "invoice-4")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)).status_code == 201

    dialler, dispatcher = make_dialler(fail=True)
    dispatcher.account_refused = True
    report = await dialler.tick()
    assert "calling_service_unavailable" in report.paused

    [run] = await rows(admin_db, workspace_id, CampaignRun)
    assert (run.status, run.pause_reason) == ("paused", "calling_service_unavailable")
    # Every attempt opened in that tick is closed as our failure, and no contact loses one.
    attempts = await rows(admin_db, workspace_id, CallAttempt)
    assert attempts and {a.system_outcome for a in attempts} == {"platform_failure"}
    assert {link.attempts for link in await rows(admin_db, workspace_id, CampaignContact)} == {0}
    # Nothing more is tried until a person resumes the run.
    await dialler.tick()
    assert len(await rows(admin_db, workspace_id, CallAttempt)) == len(attempts)


async def test_the_dialler_recovers_lost_calls_and_pauses_when_credits_run_out(
    campaign, client, admin_db, app_container, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await credit(admin_db, workspace_id, "100", "invoice-2")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)).status_code == 201

    # An attempt opened an hour ago never reported: its agent died.
    async with app_container.db.tenant(workspace_id) as session:
        lost = await app_container.calls.open_attempt(
            session,
            workspace_id,
            campaign_id=uuid.UUID(campaign_id),
            contact_id=contacts["Leela Menon"],
            now=NOW - timedelta(hours=1),
        )
    dialler, dispatcher = make_dialler(fail=True)
    report = await dialler.tick()
    assert report.stale >= 1
    [swept] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == lost.id)
    assert swept.system_outcome == SystemOutcome.PLATFORM_FAILURE.value

    # Leela's lost call waits out the retry delay. Dispatch failed for the other four, so each
    # attempt is closed as our failure, without using one of their attempts.
    failed = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id != lost.id)
    assert len(failed) == 4 and {a.system_outcome for a in failed} == {"platform_failure"}
    links = await rows(admin_db, workspace_id, CampaignContact)
    assert {(link.status, link.attempts, link.next_eligible_at) for link in links} == {
        ("pending", 0, NOW + FAILURE_RETRY_DELAY)
    }
    assert ours(dispatcher, workspace_id) == []

    async with admin_db.tenant(workspace_id) as session:
        await charge(session, workspace_id, amount=Decimal("80"), reason="test", ref="test:drain")
    await dialler.tick()
    [run] = await rows(admin_db, workspace_id, CampaignRun)
    assert (run.status, run.pause_reason) == ("paused", "credits_exhausted")
    [stored] = await rows(admin_db, workspace_id, Campaign)
    assert stored.status == "paused"

    resumed = await client.post(f"/v1/campaigns/{campaign_id}/runs/current/resume", headers=h)
    assert resumed.json()["error"]["code"] == "credits_low"
    await credit(admin_db, workspace_id, "500", "invoice-3")
    resumed = await client.post(f"/v1/campaigns/{campaign_id}/runs/current/resume", headers=h)
    assert resumed.status_code == 200 and resumed.json()["status"] == "running"
    later_dialler, later = make_dialler(clock=Clock(NOW + timedelta(minutes=5)))
    await later_dialler.tick()
    assert len(ours(later, workspace_id)) == 5
    balance = (await client.get("/v1/credits", headers=h)).json()
    assert Decimal(balance["balance_inr"]) == Decimal("520")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs/current/stop", headers=h)).status_code == 200


async def test_a_result_arriving_after_the_sweep_is_kept(
    campaign, client, admin_db, app_container, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await credit(admin_db, workspace_id, "1000", "invoice-late")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)).status_code == 201

    # Two calls placed an hour ago whose results are late; the sweep gives up on both.
    async with app_container.db.tenant(workspace_id) as session:
        leela = await app_container.calls.open_attempt(
            session,
            workspace_id,
            campaign_id=uuid.UUID(campaign_id),
            contact_id=contacts["Leela Menon"],
            now=NOW - timedelta(hours=1),
        )
        ramesh = await app_container.calls.open_attempt(
            session,
            workspace_id,
            campaign_id=uuid.UUID(campaign_id),
            contact_id=contacts["Ramesh Nair"],
            now=NOW - timedelta(hours=1),
        )
    dialler, _ = make_dialler(fail=True)  # every new dial fails to dispatch
    await dialler.tick()
    swept = {
        a.id: a for a in await rows(admin_db, workspace_id, CallAttempt, CallAttempt.swept_at.is_not(None))
    }
    assert set(swept) == {leela.id, ramesh.id}
    assert {a.system_outcome for a in swept.values()} == {"platform_failure"}

    # Ramesh is dialled again before his first call's result arrives.
    async with app_container.db.tenant(workspace_id) as session:
        redial = await app_container.calls.open_attempt(
            session,
            workspace_id,
            campaign_id=uuid.UUID(campaign_id),
            contact_id=contacts["Ramesh Nair"],
            now=NOW + timedelta(minutes=3),
        )

    answered = NOW - timedelta(minutes=50)
    async with app_container.db.tenant(workspace_id) as session:
        await app_container.agent_calls.report(
            session,
            leela.id,
            CallResult(
                system_outcome=SystemOutcome.CONNECTED,
                answered_at=answered,
                ended_at=answered + timedelta(minutes=2),
                transcript=make_transcript(leela.id),
                usage=UsageReport(),
            ),
            now=NOW,
        )
        await app_container.agent_calls.report(
            session,
            ramesh.id,
            CallResult(
                system_outcome=SystemOutcome.DO_NOT_CALL,
                answered_at=answered,
                ended_at=answered + timedelta(minutes=1),
                usage=UsageReport(),
            ),
            now=NOW,
        )

    [late] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == leela.id)
    assert (late.system_outcome, late.duration_seconds) == ("connected", 120)
    assert await rows(admin_db, workspace_id, CallTranscript, CallTranscript.call_attempt_id == leela.id)
    assert await rows(admin_db, workspace_id, JourneyJob, JourneyJob.idempotency_key == f"analyse:{leela.id}")
    ledger = await rows(admin_db, workspace_id, CreditEntry, CreditEntry.ref == f"call:{leela.id}")
    assert [entry.delta_inr for entry in ledger] == [Decimal("-10.00")]
    assert await rows(admin_db, workspace_id, UsageRecord, UsageRecord.source_id == leela.id)
    links = {link.contact_id: link for link in await rows(admin_db, workspace_id, CampaignContact)}
    assert (links[contacts["Leela Menon"]].status, links[contacts["Leela Menon"]].attempts) == (
        "in_progress",
        1,
    )

    # Ramesh asked not to be called: honoured even though a later call to him exists.
    [blocked] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == ramesh.id)
    assert blocked.system_outcome == "do_not_call"
    assert await rows(admin_db, workspace_id, OptOut)
    audits = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.result_after_sweep")
    assert {(e.target_id, e.data["rescheduled"]) for e in audits} == {
        (str(leela.id), True),
        (str(ramesh.id), False),
    }
    assert redial.system_outcome is None

    # A dial that failed to dispatch is a real result, not a sweep: it cannot be replaced.
    [failed, *_] = await rows(
        admin_db,
        workspace_id,
        CallAttempt,
        CallAttempt.swept_at.is_(None),
        CallAttempt.system_outcome == "platform_failure",
    )
    async with app_container.db.tenant(workspace_id) as session:
        with pytest.raises(ServiceError) as refused:
            await app_container.agent_calls.report(
                session,
                failed.id,
                CallResult(system_outcome=SystemOutcome.CONNECTED, answered_at=answered, ended_at=NOW),
                now=NOW,
            )
    assert refused.value.code == "result_recorded"
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs/current/stop", headers=h)).status_code == 200


# --- WhatsApp ------------------------------------------------------------------------------------


def signed(body: dict, secret: bytes = b"app-secret") -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(body).encode()
    signature = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": signature, "content-type": "application/json"}


def delivery(phone_number_id: str, *, statuses=(), messages=()) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "2000001",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": phone_number_id},
                            "statuses": list(statuses),
                            "messages": list(messages),
                        },
                    }
                ],
            }
        ],
    }


async def test_empty_webhook_secrets_never_authenticate(client, app_container, settings, monkeypatch):
    monkeypatch.setattr(
        app_container,
        "settings",
        settings.model_copy(
            update={"whatsapp_app_secret": SecretStr(""), "whatsapp_verify_token": SecretStr("")}
        ),
    )
    body = b'{"object": "whatsapp_business_account", "entry": []}'
    forged = "sha256=" + hmac.new(b"", body, hashlib.sha256).hexdigest()
    posted = await client.post(
        "/v1/webhooks/whatsapp",
        content=body,
        headers={"content-type": "application/json", "X-Hub-Signature-256": forged},
    )
    assert posted.status_code == 503
    verified = await client.get(
        "/v1/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "42"},
    )
    assert verified.status_code == 403


PLATFORM_NUMBER = "1065550001"  # the platform's phone number id, for workspaces without their own


async def test_the_platform_number_routes_webhooks_to_the_workspace_that_sent_the_message(
    campaign, client, admin_db, app_container, settings, monkeypatch, new_workspace
):
    workspace_id, key, campaign_id, contacts = campaign
    # A second institution has enquiries from the same parents.
    other_id, _, _, _ = await ready_campaign(client, admin_db, new_workspace)
    h = auth(key)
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

    # Neither workspace connected a number of its own, so both send from the platform's.
    # (Connecting one is covered in test_own_or_platform_numbers.py.)
    number = await client.get("/v1/whatsapp-number", headers=h)
    assert number.json()["source"] == "platform"
    assert number.json()["display_number"] == "+91 98100 00000" and number.json()["receiving_replies"]

    challenge = await client.get(
        "/v1/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"},
    )
    assert (challenge.status_code, challenge.text) == (200, "42")
    refused = await client.get(
        "/v1/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"},
    )
    assert refused.status_code == 403

    # Both workspaces messaged parents from the platform number. Other tests in this session
    # message the same numbers, so these sends are dated later: they are each parent's latest.
    tag = uuid.uuid4().hex[:8]
    out = {name: f"wamid.{name}.{tag}" for name in ("A1", "A2", "A5", "B2", "B5")}
    later = NOW + timedelta(days=365)

    def hashed(e164: str) -> bytes:
        return keyed_hash(e164, settings.phone_hash_key_bytes)

    async with admin_db.tenant(workspace_id) as session:
        session.add(
            Message(
                workspace_id=workspace_id,
                contact_id=contacts["Ramesh Nair"],
                campaign_id=uuid.UUID(campaign_id),
                channel="whatsapp",
                template_name="visit_confirmation",
                provider_message_id=out["A1"],
                status="sent",
                idempotency_key=f"test:{tag}:a1",
                sent_at=NOW,
            )
        )
        for name, phone in (("A1", "+919810000001"), ("A2", "+919810000002"), ("A5", "+919810000005")):
            await record_send(session, workspace_id, out[name], hashed(phone), later)
    async with admin_db.tenant(other_id) as session:
        for name, phone in (("B2", "+919810000002"), ("B5", "+919810000005")):
            await record_send(session, other_id, out[name], hashed(phone), later + timedelta(minutes=5))

    payload = delivery(
        PLATFORM_NUMBER,
        statuses=[
            {"id": out["A1"], "status": "delivered", "timestamp": "1765172000"},
            {"id": out["A1"], "status": "read", "timestamp": "1765172100"},
        ],
        messages=[
            {  # STOP reaches every workspace that has messaged Leela
                "id": "wamid.IN1",
                "from": "919810000002",
                "timestamp": "1765172200",
                "type": "text",
                "text": {"body": "STOP"},
            },
            {
                "id": "wamid.IN2",
                "from": "919810000001",
                "timestamp": "1765172300",
                "type": "button",
                "button": {"text": "Call me back", "payload": "call_me_back"},
                "context": {"id": out["A1"]},
            },
            {  # quotes the first workspace's message, though the second wrote to Joseph since
                "id": "wamid.IN3",
                "from": "919810000005",
                "timestamp": "1765172400",
                "type": "text",
                "text": {"body": "Is there a bus to Vyttila?"},
                "context": {"id": out["A5"]},
            },
            {  # quotes nothing: the workspace that wrote to Joseph last
                "id": "wamid.IN4",
                "from": "919810000005",
                "timestamp": "1765172450",
                "type": "text",
                "text": {"body": "What are the hostel fees?"},
            },
            {  # no workspace has messaged this number
                "id": "wamid.IN5",
                "from": "919999999999",
                "timestamp": "1765172500",
                "type": "text",
                "text": {"body": "hello"},
            },
        ],
    )
    raw, headers = signed(payload)
    assert (
        await client.post("/v1/webhooks/whatsapp", content=raw, headers={"content-type": "application/json"})
    ).status_code == 401
    received = await client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)
    assert received.json() == {"stored": 7, "duplicates": 0, "unknown_number": 0, "unrouted": 1}
    again = await client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)
    assert again.json() == {"stored": 0, "duplicates": 7, "unknown_number": 0, "unrouted": 1}
    stranger, stranger_headers = signed(
        delivery("999", messages=[payload["entry"][0]["changes"][0]["value"]["messages"][0]])
    )
    assert (await client.post("/v1/webhooks/whatsapp", content=stranger, headers=stranger_headers)).json()[
        "unknown_number"
    ] == 1

    [message] = await rows(admin_db, workspace_id, Message)
    assert message.status == "replied" and message.read_at is not None and message.delivered_at is not None
    for workspace in (workspace_id, other_id):
        [opt_out] = await rows(admin_db, workspace, OptOut)
        assert opt_out.source == "whatsapp" and opt_out.phone_hash == hashed("+919810000002")
    [ramesh] = await rows(
        admin_db, workspace_id, CampaignContact, CampaignContact.contact_id == contacts["Ramesh Nair"]
    )
    assert ramesh.status == "pending" and ramesh.callback_at is not None and ramesh.callback_at >= NOW
    voice = await rows(
        admin_db, workspace_id, ConsentRecord, ConsentRecord.proof_ref == "whatsapp_message:wamid.IN2"
    )
    assert [(c.channel, c.basis) for c in voice] == [("voice", "explicit_consent")]
    replies = await rows(admin_db, workspace_id, Task, Task.kind == "reply")
    assert [("Vyttila" in t.reason) for t in replies] == [True]
    other_replies = await rows(admin_db, other_id, Task, Task.kind == "reply")
    assert [("hostel fees" in t.reason) for t in other_replies] == [True]
    # Each workspace answers in the chat: a callback confirmation here, a thank-you there.
    answers = await rows(admin_db, workspace_id, JourneyJob, JourneyJob.kind == "whatsapp_reply")
    assert sorted(j.step["label"] for j in answers) == ["call_me_back", "free_text"]
    [answer] = await rows(admin_db, other_id, JourneyJob, JourneyJob.kind == "whatsapp_reply")
    assert answer.step["label"] == "free_text" and answer.step["own_number"] is None
    async with admin_db.tenant(other_id) as session:  # the worker takes due jobs from every workspace
        await session.execute(
            update(JourneyJob).where(JourneyJob.workspace_id == other_id).values(status="skipped")
        )

    # Template sync reads the platform's business account; it needs the live adapter.
    unset = await client.post("/v1/whatsapp-templates/sync", headers=h)
    assert unset.status_code == 409 and unset.json()["error"]["code"] == "whatsapp_not_configured"
    templates = {
        "data": [
            {
                "name": "visit_confirmation",
                "language": "en",
                "status": "APPROVED",
                "category": "UTILITY",
                "id": "111",
                "components": [{"type": "BODY", "text": "Hi {{contact_name}}, see you on {{visit_time}}."}],
            },
            {"name": "otp_login", "language": "en", "status": "APPROVED", "category": "AUTHENTICATION"},
        ]
    }
    asked: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=templates)

    cloud = CloudApiWhatsAppSender(
        WhatsAppCredentials(PLATFORM_NUMBER, "EAAG-platform-token"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    monkeypatch.setattr(app_container, "whatsapp_cloud", cloud)
    synced = await client.post("/v1/whatsapp-templates/sync", headers=h)
    assert synced.json() == {"added": 0, "updated": 1, "skipped": 1}
    [request] = asked
    assert request.url.path.endswith("/2000001/message_templates")
    assert request.headers["authorization"] == "Bearer EAAG-platform-token"
    [record] = await rows(
        admin_db, workspace_id, WhatsAppTemplateRecord, WhatsAppTemplateRecord.name == "visit_confirmation"
    )
    assert record.body_parameters == ["contact_name", "visit_time"] and record.provider_template_id == "111"


# --- Knowledge -----------------------------------------------------------------------------------

FEES = b"""# Fees 2027-28
Grade 6 tuition is Rs 85,000 per year, payable in two instalments.

# Transport
School buses run from Kakkanad, Aluva and Vyttila.
"""


async def test_a_knowledge_set_is_built_checked_approved_and_searched(
    client, app_container, new_workspace, monkeypatch
):
    _, key = await new_workspace(name="Knowledge School")
    h = auth(key)
    created = (await client.post("/v1/knowledge-sets", json={"name": "Admissions 2027"}, headers=h)).json()
    base = f"/v1/knowledge-sets/{created['id']}"
    upload = await client.post(
        f"{base}/documents", files={"file": ("fees.md", FEES, "text/markdown")}, headers=h
    )
    assert upload.status_code == 201, upload.text
    assert upload.json()["chunk_count"] >= 1
    duplicate = await client.post(
        f"{base}/documents", files={"file": ("copy.md", FEES, "text/markdown")}, headers=h
    )
    assert duplicate.json()["error"]["code"] == "document_exists"

    facts = {
        "facts": [
            {
                "category": "fees",
                "topic": "Grade 6 tuition",
                "statement": "Rs 85,000 per year in two instalments",
                "source": 1,
            },
            {"category": "transport", "topic": "Bus fee", "statement": "Rs 2,000 per month", "source": 1},
        ]
    }
    rejected = ProviderError("invalid_api_key_error", "HTTP 403", retryable=False, status=403)
    broken, _ = scripted_gateway(rejected)
    monkeypatch.setattr(
        app_container.knowledge,
        "_extractor",
        FactSheetExtractor(broken, prompt_registry().get("fact_sheet", "1.0.0")),
    )
    failed = await client.post(
        f"{base}/fact-sheet/generate", json={"institution_name": "Knowledge School"}, headers=h
    )
    assert failed.status_code == 503, failed.text
    assert failed.json()["error"]["code"] == "model_unavailable"

    gateway, _ = scripted_gateway(facts)
    extractor = FactSheetExtractor(gateway, prompt_registry().get("fact_sheet", "1.0.0"))
    monkeypatch.setattr(app_container.knowledge, "_extractor", extractor)
    generated = await client.post(
        f"{base}/fact-sheet/generate", json={"institution_name": "Knowledge School"}, headers=h
    )
    assert generated.status_code == 200, generated.text
    sheet = generated.json()["fact_sheet"]
    assert [f["topic"] for f in sheet["facts"]] == ["Grade 6 tuition"]  # the invented bus fee was dropped
    assert sheet["generated"]["dropped"][0]["topic"] == "Bus fee"

    edited = sheet["facts"] + [
        {
            "category": "transport",
            "topic": "Bus routes",
            "statement": "Buses run from Kakkanad, Aluva and Vyttila",
        }
    ]
    assert (await client.put(f"{base}/fact-sheet", json={"facts": edited}, headers=h)).status_code == 200
    passages = (
        await client.post(f"{base}/search", json={"query": "What is the tuition for grade 6?"}, headers=h)
    ).json()
    assert passages and "85,000" in passages[0]["content"]

    approved = (await client.post(f"{base}/approve", headers=h)).json()
    assert approved["status"] == "approved" and approved["approved_by"].startswith("api_key:")
    locked = await client.post(
        f"{base}/documents", files={"file": ("more.md", b"# More\nText", "text/markdown")}, headers=h
    )
    assert locked.json()["error"]["code"] == "knowledge_set_not_draft"
    revised = await client.post(f"{base}/revise", headers=h)
    assert (
        revised.status_code == 201 and revised.json()["version"] == 2 and revised.json()["status"] == "draft"
    )
    detail = (await client.get(f"/v1/knowledge-sets/{revised.json()['id']}", headers=h)).json()
    assert [d["filename"] for d in detail["documents"]] == ["fees.md"]
    assert len(detail["fact_sheet"]["facts"]) == 2


async def test_audit_and_counts_stay_inside_the_workspace(client, new_workspace):
    _, first = await new_workspace(name="First")
    _, second = await new_workspace(name="Second")
    created = (await client.post("/v1/knowledge-sets", json={"name": "Private"}, headers=auth(first))).json()
    other = await client.get(f"/v1/knowledge-sets/{created['id']}", headers=auth(second))
    assert other.status_code == 404
    assert (await client.get("/v1/credits", headers=auth(second))).json()["balance_inr"] == "0.00"
    count = await client.get("/v1/visit-slots", headers=auth(second))
    assert count.json() == []


async def test_figures_the_agent_had_no_source_for_are_flagged_for_a_counsellor(
    campaign, admin_db, app_container
):
    workspace_id, _, campaign_id, contacts = campaign

    async def call(contact: str, transcript_turns: list[dict] | None) -> uuid.UUID:
        async with app_container.db.tenant(workspace_id) as session:
            attempt = await app_container.calls.open_attempt(
                session,
                workspace_id,
                campaign_id=uuid.UUID(campaign_id),
                contact_id=contacts[contact],
                now=NOW,
            )
            changes = {"turns": transcript_turns} if transcript_turns is not None else {}
            await app_container.agent_calls.report(
                session,
                attempt.id,
                CallResult(
                    system_outcome=SystemOutcome.CONNECTED,
                    answered_at=NOW,
                    ended_at=NOW + timedelta(minutes=2),
                    transcript=make_transcript(attempt.id, **changes),
                    usage=UsageReport(),
                ),
                now=NOW + timedelta(minutes=2),
            )
            return attempt.id

    # The default transcript quotes "85,000 rupees", which the campaign's knowledge does not give.
    flagged = await call("Ramesh Nair", None)
    [task] = await rows(admin_db, workspace_id, Task, Task.kind == "review")
    assert task.contact_id == contacts["Ramesh Nair"] and "85,000" in task.reason
    assert "10" not in task.reason.split("(")[1]  # 10:30 came from the visit-slot tool result
    [event] = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.unsourced_figures")
    assert event.target_id == str(flagged) and event.data == {"sentences": 1, "figures": 1}

    # Figures from the person's own words and the tool results are not flagged.
    await call(
        "Leela Menon",
        [
            {"speaker": "caller", "text": "We are 3 people, can we come at 10:30?"},
            {"speaker": "agent", "text": "Saturday at 10:30 is open for 3 visitors. Shall I book it?"},
        ],
    )
    assert len(await rows(admin_db, workspace_id, Task, Task.kind == "review")) == 1
