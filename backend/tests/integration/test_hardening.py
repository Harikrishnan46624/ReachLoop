"""Failures found by driving the running system: review of unanalysed calls, concurrent calls to
one person, and requests that must be refused rather than crash."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import update

from reachloop.api.app import create_app
from reachloop.db.models import CallAttempt, JourneyJob, KnowledgeSet, Outcome
from reachloop.db.session import Database
from tests.factories import NOW, answer
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import credit, make_dialler, ours, rows  # noqa: F401
from tests.integration.test_post_call_loop import (  # noqa: F401
    CSV,
    Clock,
    connected,
    dial,
    make_runner,
    ready_campaign,
    report,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def campaign(client, admin_db, new_workspace):
    ready = await ready_campaign(client, admin_db, new_workspace)
    yield ready
    async with admin_db.tenant(ready[0]) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == ready[0], JourneyJob.status.in_(("scheduled", "running")))
            .values(status="skipped")
        )


async def test_a_call_the_analyser_could_not_read_can_be_reviewed_without_writing_json(
    campaign,
    client,
    app_container,
    admin_db,
    make_runner,  # noqa: F811
):
    workspace_id, key, campaign_id, contacts = campaign
    clock = Clock(NOW + timedelta(minutes=3))
    bad = answer(outcome="not-a-label")
    runner, _, _ = make_runner(bad, bad, clock=clock)  # the answer and its repair
    attempt_id = await dial(app_container, workspace_id, campaign_id, contacts["Ramesh Nair"], NOW)
    await report(app_container, workspace_id, attempt_id, connected(attempt_id), clock.now)
    await runner.run_until_idle()
    [outcome] = await rows(admin_db, workspace_id, Outcome)
    assert (outcome.label, outcome.fields) == ("unanalysed", {})

    # What the console sends when the reviewer leaves the details alone.
    reviewed = await client.post(
        f"/v1/outcomes/{outcome.id}/review",
        json={"outcome": "lead", "sub_label": "warm", "next_action": "send_brochure", "fields": None},
        headers=auth(key),
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["review"]["fields"] == {
        "grade": None,
        "visit_slot": None,
        "visitors": None,
        "questions": [],
        "objection": None,
        "application_requested": False,
        "counsellor_requested": False,
        "objection_category": None,
        "competitor": None,
    }


async def second_campaign(client, admin_db, workspace_id, headers, first_campaign_id) -> str:
    """Another published campaign in the same workspace, with the same people in it."""
    first = (await client.get(f"/v1/campaigns/{first_campaign_id}", headers=headers)).json()
    campaign = (await client.post("/v1/campaigns", json={"name": "Second"}, headers=headers)).json()
    upload = await client.post(
        "/v1/contact-imports",
        data={"campaign_id": campaign["id"]},
        files={"file": ("again.csv", CSV.encode(), "text/csv")},
        headers=headers,
    )
    committed = await client.post(
        f"/v1/contact-imports/{upload.json()['id']}/commit",
        json={"mapping": upload.json()["suggested_mapping"]},
        headers=headers,
    )
    assert committed.status_code == 200, committed.text
    spec = first["draft_spec"]
    edited = await client.patch(
        f"/v1/campaigns/{campaign['id']}/draft",
        json={
            "revision": 1,
            "changes": {k: spec[k] for k in ("institution_name", "caller_id_ids", "knowledge")},
        },
        headers=headers,
    )
    assert edited.status_code == 200, edited.text
    published = await client.post(f"/v1/campaigns/{campaign['id']}/versions/1/publish", headers=headers)
    assert published.status_code == 201, published.text
    return campaign["id"]


async def test_a_person_in_two_running_campaigns_is_never_on_two_calls_at_once(
    campaign,
    client,
    admin_db,
    make_dialler,  # noqa: F811
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    other = await second_campaign(client, admin_db, workspace_id, h, campaign_id)
    await credit(admin_db, workspace_id, "1000", "invoice-1")
    for each in (campaign_id, other):
        assert (await client.post(f"/v1/campaigns/{each}/runs", headers=h)).status_code == 201

    dialler, dispatcher = make_dialler()
    for _ in range(3):
        await dialler.tick()

    attempts = await rows(admin_db, workspace_id, CallAttempt)
    open_contacts = [a.contact_id for a in attempts if a.system_outcome is None]
    assert len(open_contacts) == len(set(open_contacts)) == len(contacts)
    assert len(ours(dispatcher, workspace_id)) == len(contacts)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/v1/campaigns", {"name": "a\u0000b"}),
        ("POST", "/v1/knowledge-sets", {"name": "a\u0000b"}),
        ("PATCH", "/v1/workspace", {"a2p_declaration_ref": "a\u0000"}),
        ("POST", "/v1/caller-ids", {"number": "1401234999", "series": "140", "trunk_ref": "\u0000"}),
        ("PUT", f"/v1/whatsapp-templates/{'a' * 300}/en-IN", {"category": "utility", "status": "approved"}),
        ("GET", "/v1/visit-slots?starts_after=0001-01-01T00:00:00%2B14:00", None),
        (
            "POST",
            "/v1/visit-slots",
            {"starts_at": "9999-12-31T23:00:00-12:00", "ends_at": "9999-12-31T23:59:00-12:00"},
        ),
        ("GET", f"/v1/campaigns/{uuid.uuid4()}/versions/99999999999999999999", None),
    ],
)
async def test_values_the_database_cannot_hold_are_refused(client, new_workspace, method, path, body):
    _, key = await new_workspace()
    response = await client.request(method, path, json=body, headers=auth(key))
    assert 400 <= response.status_code < 500, response.text


async def test_a_visit_slot_for_a_campaign_that_is_not_yours_is_not_found(client, campaign, new_workspace):
    _, _, campaign_id, _ = campaign
    _, other_key = await new_workspace("Other College")
    start = NOW + timedelta(days=3)
    for foreign in (campaign_id, str(uuid.uuid4())):
        response = await client.post(
            "/v1/visit-slots",
            json={
                "campaign_id": foreign,
                "starts_at": start.isoformat(),
                "ends_at": (start + timedelta(hours=1)).isoformat(),
            },
            headers=auth(other_key),
        )
        assert response.status_code == 404, response.text


async def test_a_nul_in_a_knowledge_document_does_not_break_the_upload(client, new_workspace, admin_db):
    workspace_id, key = await new_workspace()
    async with admin_db.tenant(workspace_id) as session:
        knowledge = KnowledgeSet(workspace_id=workspace_id, name="Fees")
        session.add(knowledge)
    response = await client.post(
        f"/v1/knowledge-sets/{knowledge.id}/documents",
        files={"file": ("fe\u0000es.txt", b"Fees\x00 are 100", "text/plain")},
        headers=auth(key),
    )
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("path", ["/v1/campaigns", "/v1/knowledge-sets"])
async def test_a_name_of_only_spaces_is_refused(client, new_workspace, path):
    _, key = await new_workspace()
    assert (await client.post(path, json={"name": "   "}, headers=auth(key))).status_code == 422


async def test_readiness_checks_the_database(client, app_container):
    ready = await client.get("/readyz")
    assert ready.status_code == 200 and ready.json()["database"] == "ok"
    assert (await client.get("/healthz")).json()["status"] == "ok"

    # Nothing listens on port 1: the database is unreachable, so the instance is not ready, while
    # liveness still answers.
    down = dataclasses.replace(
        app_container, db=Database("postgresql+asyncpg://x:x@127.0.0.1:1/x", pool_size=1)
    )
    app = create_app(container=down)
    app.state.container = down
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        unready = await http.get("/readyz")
        assert unready.status_code == 503 and unready.json()["database"] == "unreachable"
        assert (await http.get("/healthz")).status_code == 200
    await down.db.dispose()
