"""People and calls across campaigns: each contact's stage, one person's journey, every call."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete

from reachloop.db.models import AuditEvent, JourneyJob
from reachloop.domain.calls.results import SystemOutcome
from reachloop.services.calls import CallReport
from reachloop.services.contact_memory import record_turn
from reachloop.services.workspaces import issue_api_key
from tests.factories import NOW, answer
from tests.integration import test_post_call_loop
from tests.integration.conftest import auth
from tests.integration.test_post_call_loop import (
    Clock,
    connected,
    dial,
    ready_campaign,
    report,
    rows,
)

pytestmark = pytest.mark.integration

make_runner = test_post_call_loop.make_runner  # the post-call tests' runner fixture, shared


async def test_people_calls_and_a_journey_show_every_step(
    client,
    admin_db,
    app_container,
    new_workspace,
    make_runner,
):
    workspace_id, key, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    h = auth(key)
    ramesh, leela = contacts["Ramesh Nair"], contacts["Leela Menon"]
    clock = Clock(NOW + timedelta(minutes=3))
    runner, sender, _ = make_runner(answer(), clock=clock)

    # Ramesh is reached, analysed as a hot lead, sent a confirmation, and writes back.
    answered = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    await report(app_container, workspace_id, answered, connected(answered), clock.now)
    await runner.run_until_idle()  # the analysis and the counsellor's task
    clock.now += timedelta(minutes=10)
    await runner.run_until_idle()  # the WhatsApp follow-up
    async with admin_db.tenant(workspace_id) as session:
        # Later playbook steps (the reminder) are not part of this test.
        await session.execute(delete(JourneyJob).where(JourneyJob.workspace_id == workspace_id))
    async with app_container.db.tenant(workspace_id) as session:
        cipher = await app_container.keyring.cipher(session, workspace_id)
        await record_turn(
            session,
            cipher,
            workspace_id=workspace_id,
            contact_id=ramesh,
            campaign_id=None,
            channel="whatsapp",
            speaker="person",
            kind="text",
            text="Thank you, see you on Saturday",
            at=clock.now + timedelta(minutes=5),
            source_ref="wa-in:test-1",
        )
    # Leela is dialled but does not answer.
    missed = await dial(app_container, workspace_id, campaign_id, leela, NOW)
    await report(
        app_container,
        workspace_id,
        missed,
        CallReport(system_outcome=SystemOutcome.NO_ANSWER, ended_at=NOW + timedelta(seconds=40)),
        NOW + timedelta(seconds=40),
    )

    people = (await client.get("/v1/contacts", headers=h)).json()
    assert people["total"] == 5
    assert people["stage_counts"] == {
        "new": 3,
        "called": 1,
        "reached": 0,
        "messaged": 0,
        "replied": 1,
        "visit_booked": 0,
    }
    # (Calls here carry the test clock and the import the real one, so order is not checked.)
    [first] = [p for p in people["items"] if p["contact_id"] == str(ramesh)]
    assert (first["name"], first["stage"], first["calls"], first["reached"]) == (
        "Ramesh Nair",
        "replied",
        1,
        True,
    )
    assert (first["latest_outcome"], first["messages"], first["replied"]) == ("lead", 1, True)
    assert first["phone_masked"] == "******0001" and first["open_tasks"] == 1
    assert first["campaign_name"] == "2027-28 intake"

    # The stage filter narrows the list; the counts stay, so they can be the filter's choices.
    called = (await client.get("/v1/contacts", params={"stage": "called"}, headers=h)).json()
    assert [p["name"] for p in called["items"]] == ["Leela Menon"] and called["total"] == 1
    assert called["stage_counts"]["new"] == 3
    # A search matches a name or the number's last four digits, inside one campaign.
    for q in ("leela", "0002", "98100 00002"):
        found = (
            await client.get("/v1/contacts", params={"q": q, "campaign_id": campaign_id}, headers=h)
        ).json()
        assert [p["name"] for p in found["items"]] == ["Leela Menon"], q
    assert (await client.get("/v1/contacts", params={"q": "%"}, headers=h)).json()["total"] == 0
    paged = (await client.get("/v1/contacts", params={"limit": 2, "offset": 4}, headers=h)).json()
    assert len(paged["items"]) == 1 and paged["total"] == 5

    # One person's journey: the call and its outcome, the message and its delivery, the task.
    journey = (await client.get(f"/v1/contacts/{ramesh}", headers=h)).json()
    assert journey["contact"]["name"] == "Ramesh Nair" and journey["contact"]["phone_masked"] == "******0001"
    [call] = journey["calls"]
    assert (call["id"], call["system_outcome"], call["has_transcript"]) == (str(answered), "connected", True)
    assert call["outcome"]["label"] == "lead" and call["outcome"]["sub_label"] == "hot"
    [message] = journey["messages"]
    assert (message["template_name"], message["status"]) == ("visit_confirmation", "sent")
    [task] = journey["tasks"]
    assert task["status"] == "open"
    [link] = journey["journeys"]
    assert (link["stage"], link["campaign_id"]) == ("replied", campaign_id)
    reads = await rows(app_container, workspace_id, AuditEvent, AuditEvent.action == "contact.read")
    assert len(reads) == 1

    # The conversation ties each entry to the call it summarises and the message it records.
    conversation = (await client.get(f"/v1/contacts/{ramesh}/conversation", headers=h)).json()
    by_kind = {t["kind"]: t for t in conversation["turns"]}
    assert by_kind["call"]["call_attempt_id"] == str(answered)
    assert by_kind["template"]["message_id"] == message["id"]
    assert by_kind["template"]["message_status"] == "sent"
    assert by_kind["text"]["speaker"] == "person" and by_kind["text"]["call_attempt_id"] is None

    # Every call, newest first, filterable by result, transcript and person.
    calls = (await client.get("/v1/calls", headers=h)).json()
    assert calls["total"] == 2
    assert {c["contact_name"] for c in calls["items"]} == {"Ramesh Nair", "Leela Menon"}
    with_words = (await client.get("/v1/calls", params={"with_transcript": "true"}, headers=h)).json()
    assert [c["id"] for c in with_words["items"]] == [str(answered)]
    assert with_words["items"][0]["outcome_label"] == "lead"
    unanswered = (await client.get("/v1/calls", params={"result": "no_answer"}, headers=h)).json()
    assert [c["contact_name"] for c in unanswered["items"]] == ["Leela Menon"]
    mine = (await client.get("/v1/calls", params={"contact_id": str(leela)}, headers=h)).json()
    assert [c["id"] for c in mine["items"]] == [str(missed)]

    # A viewer sees totals elsewhere, but no names.
    async with admin_db.tenant(workspace_id) as session:
        viewer_key, _ = await issue_api_key(session, workspace_id, name="viewer", role="viewer")
    for path in ("/v1/contacts", f"/v1/contacts/{ramesh}", "/v1/calls"):
        assert (await client.get(path, headers=auth(viewer_key))).status_code == 403, path

    # Another workspace sees none of these people or calls.
    _, other_key = await new_workspace("Other School")
    assert (await client.get("/v1/contacts", headers=auth(other_key))).json()["total"] == 0
    assert (await client.get("/v1/calls", headers=auth(other_key))).json()["total"] == 0
    assert (await client.get(f"/v1/contacts/{ramesh}", headers=auth(other_key))).status_code == 404
