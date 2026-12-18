"""Tool calls from Sarvam dashboard API tools: the token names the call, the URL names only the tool.

Sarvam's dashboard tools cannot fill a variable in a URL path. On the first live calls (December
2026) every tool call arrived as /v1/agent/attempts/{{reachloop_attempt_id}}/tools/... and was
refused, so nothing the agent promised was ever booked. The clock is Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import pytest

from reachloop.db.models import CallAttempt, ToolInvocation
from tests.factories import ist
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import campaign, credit, make_dialler, ours, rows  # noqa: F401  fixtures

pytestmark = pytest.mark.integration


@pytest.fixture
async def live_call(campaign, client, admin_db, make_dialler):  # noqa: F811  the fixture imported above
    workspace_id, key, campaign_id, _ = campaign
    h = auth(key)
    await credit(admin_db, workspace_id, "1000", "invoice-dashboard-tools")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)).status_code == 201
    dialler, dispatcher = make_dialler()
    await dialler.tick()
    jobs = ours(dispatcher, workspace_id)
    assert len(jobs) >= 2
    yield workspace_id, h, jobs[0], jobs[1]
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs/current/stop", headers=h)).status_code == 200


async def test_a_dashboard_tool_books_a_visit_with_the_token_in_a_header(client, admin_db, live_call):
    workspace_id, h, job, _ = live_call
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
    token = {"X-ReachLoop-Token": job.token}

    # The arguments at the top level of the body, as a dashboard tool sends them.
    listed = await client.post(
        "/v1/agent/tools/list_visit_slots",
        json={"from_date": "2026-12-10", "to_date": "2026-12-13"},
        headers=token,
    )
    assert listed.status_code == 200, listed.text
    answer = listed.json()
    assert answer["ok"] and answer["result"]["slots"][0]["slot_id"] == slot_id
    assert slot_id in answer["message"]  # what the model reads through the response template

    booked = await client.post(
        "/v1/agent/tools/book_visit", json={"slot_id": slot_id, "visitors": "2"}, headers=token
    )
    assert booked.json()["ok"], booked.text
    assert booked.json()["result"]["starts_at"].startswith("2026-12-12T10:30")

    # The same tool call in the code tools' shape, with a bearer token, is the same booking.
    again = await client.post(
        "/v1/agent/tools/book_visit",
        json={"arguments": {"slot_id": slot_id, "visitors": 2}},
        headers={"Authorization": f"Bearer {job.token}"},
    )
    assert again.json()["ok"]

    invocations = await rows(
        admin_db, workspace_id, ToolInvocation, ToolInvocation.call_attempt_id == job.attempt_id
    )
    assert [i.name for i in invocations if i.ok] == ["list_visit_slots", "book_visit", "book_visit"]


async def test_the_token_may_come_bare_or_in_the_body(client, live_call):
    _, _, job, _ = live_call
    bare = await client.post(
        "/v1/agent/tools/lookup_knowledge",
        json={"query": "hostel fees"},
        headers={"Authorization": job.token},
    )
    assert bare.status_code == 200 and bare.json()["ok"], bare.text
    in_body = await client.post("/v1/agent/tools/record_whatsapp_opt_in", json={"reachloop_token": job.token})
    assert in_body.status_code == 200 and in_body.json()["ok"], in_body.text


async def test_a_missing_or_unfilled_token_is_refused(client, live_call):
    _, _, job, _ = live_call
    assert (await client.post("/v1/agent/tools/lookup_knowledge", json={"query": "fees"})).status_code == 401
    for unfilled in ("@reachloop_token", "{{reachloop_token}}", "Bearer {{reachloop_token}}"):
        refused = await client.post(
            "/v1/agent/tools/lookup_knowledge",
            json={"query": "fees"},
            headers={"X-ReachLoop-Token": unfilled},
        )
        assert refused.status_code == 401, unfilled


async def test_an_unfilled_attempt_id_in_the_url_still_reaches_the_call_its_token_names(
    client, admin_db, live_call
):
    workspace_id, _, job, other = live_call
    agent = {"Authorization": f"Bearer {job.token}"}
    placeholder = await client.post(
        "/v1/agent/attempts/{{reachloop_attempt_id}}/tools/lookup_knowledge",
        json={"arguments": {"query": "hostel fees"}},
        headers=agent,
    )
    assert placeholder.status_code == 200 and placeholder.json()["ok"], placeholder.text
    # A real attempt id must still be the token's own.
    wrong = await client.post(
        f"/v1/agent/attempts/{other.attempt_id}/tools/lookup_knowledge",
        json={"arguments": {"query": "hostel fees"}},
        headers=agent,
    )
    assert wrong.status_code == 403
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == job.attempt_id)
    invocations = await rows(
        admin_db, workspace_id, ToolInvocation, ToolInvocation.call_attempt_id == attempt.id
    )
    assert [i.name for i in invocations] == ["lookup_knowledge"]


async def test_a_tool_the_code_does_not_have_or_a_body_that_is_not_json_is_refused_and_recorded(
    client, admin_db, live_call
):
    workspace_id, _, job, _ = live_call
    token = {"X-ReachLoop-Token": job.token}
    unknown = await client.post("/v1/agent/tools/verify_identity", json={"name": "Arathi"}, headers=token)
    assert unknown.status_code == 200
    assert not unknown.json()["ok"] and "not available" in unknown.json()["error"]
    assert "not available" in unknown.json()["message"]
    garbled = await client.post(
        "/v1/agent/tools/book_visit", content=b"slot=1", headers={**token, "content-type": "text/plain"}
    )
    assert garbled.status_code == 200 and not garbled.json()["ok"]
    assert "JSON object" in garbled.json()["error"]
    invocations = await rows(
        admin_db, workspace_id, ToolInvocation, ToolInvocation.call_attempt_id == job.attempt_id
    )
    assert [(i.name, i.ok) for i in invocations] == [("verify_identity", False)]
