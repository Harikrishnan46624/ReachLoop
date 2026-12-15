"""Incoming calls: people call the platform's landline and a campaign's agent answers.

A landline cannot call people for a campaign, but anyone may call it. A workspace switches on
the inbound line from a campaign; Sarvam's inbound deployment then asks the on-start API for each
call's agent variables and posts the result when the call ends. The test calls from the console
ride on the same container.

Runs against the test database as the restricted application role. The clock is
Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import update

from reachloop.db.models import (
    AuditEvent,
    CallAttempt,
    CallTranscript,
    Campaign,
    CampaignVersion,
    Contact,
    InboundLine,
    JourneyJob,
)
from reachloop.domain.calls.results import SystemOutcome
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.campaigns import CampaignService
from reachloop.services.dial_facts import platform_number
from reachloop.services.dialler import DialJob, DispatchError
from reachloop.services.inbound_calls import CLOSED_OPENING, InboundCallService
from reachloop.services.test_calls import TestCallService
from tests.factories import NOW
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import credit, rows
from tests.integration.test_post_call_loop import ready_campaign

pytestmark = pytest.mark.integration

INBOUND_KEY = "inbound-secret-7"
PARENT = "+919810000071"
START = "/v1/webhooks/sarvam/inbound/start"
RESULT = "/v1/webhooks/sarvam/inbound"


async def ready(client, admin_db, new_workspace):
    """A ready campaign (tests.integration.test_post_call_loop) in a workspace with credit."""
    made = await ready_campaign(client, admin_db, new_workspace)
    await credit(admin_db, made[0], "1000", f"seed-{uuid.uuid4()}")
    return made


def landline() -> str:
    """A fresh 080 number: a number answers for one workspace, and the database outlives a test."""
    return f"+9180{random.randint(10_000_000, 99_999_999)}"


@dataclass
class FakeDispatcher:
    jobs: list[DialJob] = field(default_factory=list)
    fail: bool = False

    async def dispatch(self, job: DialJob) -> None:
        if self.fail:
            raise DispatchError("Sarvam refused the call: HTTP 422")
        self.jobs.append(job)


@pytest.fixture
def phone(app_container, settings, monkeypatch):
    """Point the app's container at a configured Sarvam account on a fresh landline."""

    def configure(**changes):
        configured = settings.model_copy(
            update={
                "env": "dev",
                "platform_caller_number": landline(),
                "platform_caller_declaration_ref": None,
                "sarvam_agents_api_key": SecretStr("sarvam-agents-key"),
                "sarvam_org_id": "org1",
                "sarvam_workspace_id": "ws1",
                "sarvam_app_id": "reachloop-agent",
                "sarvam_app_version": 3,
                "sarvam_connection_id": "conn_platform",
                "sarvam_inbound_key": SecretStr(INBOUND_KEY),
                "test_call_numbers": "+919810000099, 98100 00098",
                **changes,
            }
        )
        c = app_container
        agent_calls = AgentCallService(configured, c.keyring, c.calls, c.knowledge, c.templates)
        campaigns = CampaignService(c.templates, platform_number=platform_number(configured))
        dispatcher = FakeDispatcher()
        monkeypatch.setattr(c, "settings", configured)
        monkeypatch.setattr(c, "agent_calls", agent_calls)
        monkeypatch.setattr(
            c,
            "inbound_calls",
            InboundCallService(configured, c.db, c.keyring, c.calls, agent_calls, campaigns),
        )
        monkeypatch.setattr(
            c,
            "test_calls",
            TestCallService(configured, c.db, c.keyring, c.calls, agent_calls, campaigns, dispatcher),
        )
        return configured, dispatcher

    return configure


async def start(client, caller: str, dialled: str, key: str = INBOUND_KEY):
    return await client.post(
        START,
        json={"user_phone_number": caller, "agent_phone_number": dialled},
        headers={"x-reachloop-key": key},
    )


def result(variables: dict, duration: float = 42.0, transcript: list | None = None) -> dict:
    return {
        "app_id": "reachloop-agent",
        "app_version": 3,
        "deployment_id": "dep-1",
        "interaction_id": f"20261208/{uuid.uuid4()}",
        "user_phone_number": PARENT,
        "agent_phone_number": "+918000000000",
        "duration": duration,
        "final_agent_variables": variables,
        "interaction_transcript": transcript
        if transcript is not None
        else [
            {"role": "agent", "en_text": "Thank you for calling."},
            {"role": "user", "en_text": "What are the hostel fees?"},
        ],
    }


async def test_a_caller_reaches_the_campaigns_agent_and_the_call_is_recorded(
    phone, client, admin_db, new_workspace
):
    configured, _ = phone()
    number = configured.platform_caller_number
    workspace_id, key, campaign_id, _ = await ready(client, admin_db, new_workspace)
    h = auth(key)

    off = await client.get("/v1/inbound-line", headers=h)
    assert off.json() == {
        **off.json(),
        "number_e164": number,
        "enabled": False,
        "held_elsewhere": False,
        "calling_configured": True,
    }

    on = await client.put("/v1/inbound-line", json={"campaign_id": campaign_id}, headers=h)
    assert on.status_code == 200, on.text
    line = on.json()
    assert line["enabled"] and line["source_campaign_id"] == campaign_id and line["version"] == 1
    assert line["source_campaign_name"] == "2027-28 intake"
    [copy] = await rows(
        admin_db, workspace_id, Campaign, Campaign.id == uuid.UUID(line["answer_campaign_id"])
    )
    assert (copy.name, copy.status) == ("[inbound] 2027-28 intake", "archived")
    [version] = await rows(admin_db, workspace_id, CampaignVersion, CampaignVersion.campaign_id == copy.id)
    assert version.spec["caller_id_ids"] == []  # an incoming call dials out from nothing

    # Sarvam's on-start API, before the agent speaks.
    started = await start(client, "98100 00071", number)
    assert started.status_code == 200, started.text
    variables = started.json()
    assert "answering phone calls to" in variables["call_instructions"]
    assert variables["opening_line"].startswith("Thanks for calling")
    assert "AI assistant" in variables["opening_line"] and "recorded" in variables["opening_line"]
    assert variables["opening_language"] == "English"
    assert variables["reachloop_token"] and variables["reachloop_api_url"]

    attempt_id = uuid.UUID(variables["reachloop_attempt_id"])
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == attempt_id)
    assert (attempt.direction, attempt.campaign_id, attempt.caller_id_id) == ("inbound", copy.id, None)
    [caller] = await rows(admin_db, workspace_id, Contact, Contact.id == attempt.contact_id)
    assert caller.phone_last4 == "0071"
    # The real campaign gained no attempt.
    assert (
        await rows(admin_db, workspace_id, CallAttempt, CallAttempt.campaign_id == uuid.UUID(campaign_id))
        == []
    )

    # The agent's tools work with the call's token.
    tool = await client.post(
        f"/v1/agent/attempts/{attempt_id}/tools/end_call",
        json={"arguments": {"reason": "completed"}},
        headers={"authorization": f"Bearer {variables['reachloop_token']}"},
    )
    assert tool.status_code == 200 and tool.json()["ok"], tool.text

    # The result, after the call ends; a repeat changes nothing.
    payload = result(variables)
    done = await client.post(RESULT, json=payload)
    assert done.status_code == 200, done.text
    assert done.json() == {"attempt_id": str(attempt_id), "system_outcome": SystemOutcome.CONNECTED.value}
    again = await client.post(RESULT, json=payload)
    assert again.json()["system_outcome"] == SystemOutcome.CONNECTED.value
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == attempt_id)
    assert attempt.duration_seconds is not None
    [stored] = await rows(
        admin_db, workspace_id, CallTranscript, CallTranscript.call_attempt_id == attempt_id
    )
    assert stored.turn_count > 0  # one row, however often the result is reported

    # The same person can call again.
    second = await start(client, PARENT, number)
    assert second.json()["reachloop_attempt_id"] not in ("", str(attempt_id))
    callers = await rows(admin_db, workspace_id, Contact, Contact.phone_last4 == "0071")
    assert len(callers) == 1

    audits = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.inbound_started")
    assert len(audits) == 2 and "98100" not in str([a.data for a in audits])

    # Switched off: the next caller hears the closed line and nothing is recorded.
    off = await client.delete("/v1/inbound-line", headers=h)
    assert off.json()["enabled"] is False
    closed = (await start(client, PARENT, number)).json()
    assert (closed["opening_line"], closed["reachloop_attempt_id"]) == (CLOSED_OPENING, "")
    ignored = await client.post(RESULT, json=result(closed))
    assert ignored.json() == {"ignored": True, "reason": "no_attempt"}

    # The answered call is analysed like any other. Settled here: the journey tests run every due
    # job in the database.
    jobs = await rows(admin_db, workspace_id, JourneyJob, JourneyJob.status == "scheduled")
    assert [j.kind for j in jobs] == ["analyse_call"]

    # The second call ran ten minutes, past the campaign's 8-minute hard stop: only the Sarvam
    # app's max call length can end a call, so the result is flagged for someone to check it.
    long_call = await client.post(RESULT, json=result(second.json(), duration=600))
    assert long_call.status_code == 200, long_call.text
    reported = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.provider_result")
    assert sorted(a.data["over_max_length"] for a in reported) == [False, True]
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            update(JourneyJob).where(JourneyJob.workspace_id == workspace_id).values(status="skipped")
        )


async def test_the_on_start_api_and_result_are_authenticated(phone, client, admin_db, new_workspace):
    configured, _ = phone()
    number = configured.platform_caller_number
    _, key, campaign_id, _ = await ready(client, admin_db, new_workspace)
    await client.put("/v1/inbound-line", json={"campaign_id": campaign_id}, headers=auth(key))

    assert (await start(client, PARENT, number, key="wrong")).status_code == 401
    assert (await client.post(START, json={"user_phone_number": PARENT})).status_code == 401
    # The key may come in the query string instead, for consoles that cannot set headers.
    by_query = await client.post(f"{START}?key={INBOUND_KEY}", json={"user_phone_number": PARENT})
    assert by_query.status_code == 200 and by_query.json()["reachloop_attempt_id"]

    variables = by_query.json()
    forged = {**variables, "reachloop_token": variables["reachloop_token"][:-4] + "AAAA"}
    assert (await client.post(RESULT, json=result(forged))).status_code == 401
    other = {**variables, "reachloop_attempt_id": str(uuid.uuid4())}
    assert (await client.post(RESULT, json=result(other))).status_code == 403

    phone(sarvam_inbound_key=None, platform_caller_number=number)
    assert (await start(client, PARENT, number)).status_code == 404  # not set up: refuses every call


async def test_a_number_answers_for_one_workspace_and_only_ready_campaigns(
    phone, client, admin_db, new_workspace
):
    configured, _ = phone()
    _, key, campaign_id, _ = await ready(client, admin_db, new_workspace)
    assert (
        await client.put("/v1/inbound-line", json={"campaign_id": campaign_id}, headers=auth(key))
    ).status_code == 200

    _, other_key, other_campaign, _ = await ready(client, admin_db, new_workspace)
    taken = await client.put(
        "/v1/inbound-line", json={"campaign_id": other_campaign}, headers=auth(other_key)
    )
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "number_taken"
    seen = (await client.get("/v1/inbound-line", headers=auth(other_key))).json()
    assert (seen["enabled"], seen["held_elsewhere"]) == (False, True)

    # A draft that fails a check other than the calling number does not answer calls.
    bare = (await client.post("/v1/campaigns", json={"name": "No knowledge"}, headers=auth(other_key))).json()
    phone()  # a fresh number, so only readiness is in the way
    unready = await client.put("/v1/inbound-line", json={"campaign_id": bare["id"]}, headers=auth(other_key))
    assert unready.status_code == 422 and unready.json()["error"]["code"] == "campaign_not_ready"


async def test_a_caller_is_turned_away_politely_when_credit_runs_out(phone, client, admin_db, new_workspace):
    configured, _ = phone(min_credit_balance_inr="1000000")
    workspace_id, key, campaign_id, _ = await ready(client, admin_db, new_workspace)
    await client.put("/v1/inbound-line", json={"campaign_id": campaign_id}, headers=auth(key))
    variables = (await start(client, PARENT, configured.platform_caller_number)).json()
    assert variables["opening_line"] == CLOSED_OPENING and variables["reachloop_attempt_id"] == ""
    assert await rows(admin_db, workspace_id, CallAttempt, CallAttempt.contact_id.is_not(None)) == []
    lines = await rows(admin_db, workspace_id, InboundLine)
    assert len(lines) == 1


async def test_an_open_call_whose_result_never_came_is_closed_by_the_next_caller(
    phone, client, admin_db, new_workspace, app_container, monkeypatch
):
    configured, _ = phone()
    number = configured.platform_caller_number
    workspace_id, key, campaign_id, _ = await ready(client, admin_db, new_workspace)
    await client.put("/v1/inbound-line", json={"campaign_id": campaign_id}, headers=auth(key))
    first = (await start(client, PARENT, number)).json()

    monkeypatch.setattr(app_container, "clock", lambda: NOW + timedelta(hours=2))
    await start(client, "+919810000072", number)

    [stale] = await rows(
        admin_db, workspace_id, CallAttempt, CallAttempt.id == uuid.UUID(first["reachloop_attempt_id"])
    )
    assert stale.system_outcome == SystemOutcome.PLATFORM_FAILURE.value


async def test_the_console_places_a_test_call_to_a_listed_team_phone(phone, client, admin_db, new_workspace):
    _, dispatcher = phone()
    _, key, campaign_id, _ = await ready(client, admin_db, new_workspace)
    h = auth(key)

    setup = (await client.get("/v1/test-calls", headers=h)).json()
    assert setup["available"] and setup["reason"] is None
    assert [p["index"] for p in setup["phones"]] == [0, 1]
    assert all("98100" not in p["masked"] for p in setup["phones"])  # shown masked

    placed = await client.post(
        f"/v1/campaigns/{campaign_id}/test-calls", json={"phone_index": 1, "name": "Tester"}, headers=h
    )
    assert placed.status_code == 201, placed.text
    [job] = dispatcher.jobs
    assert job.context.call_to == "+919810000099"  # sorted: ...098 is 0, ...099 is 1
    assert placed.json()["to_masked"].endswith("99")

    beyond = await client.post(f"/v1/campaigns/{campaign_id}/test-calls", json={"phone_index": 5}, headers=h)
    assert beyond.status_code == 409 and beyond.json()["error"]["code"] == "number_not_allowed"

    phone(test_call_numbers=None)
    assert (await client.get("/v1/test-calls", headers=h)).json()["available"] is False
