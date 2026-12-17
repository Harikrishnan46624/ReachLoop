"""Retry from the Calls page: one more call to a person whose last call nobody answered.

Voice calls are not placed: the dialler's dispatcher records jobs. The clock is Tue 8 Dec 2026,
11:00 IST, inside the campaign's calling hours.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from reachloop.db.models import AuditEvent, CallAttempt, CampaignContact, JourneyJob
from reachloop.domain.calls.results import SystemOutcome
from reachloop.services.calls import CallReport
from reachloop.services.workspaces import issue_api_key
from tests.factories import NOW
from tests.integration import test_mvp_loop
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import credit, ours, rows
from tests.integration.test_post_call_loop import connected, dial, report

pytestmark = pytest.mark.integration

campaign = test_mvp_loop.campaign
make_dialler = test_mvp_loop.make_dialler


async def _unanswered(container, workspace_id, campaign_id, contact_id) -> uuid.UUID:
    attempt_id = await dial(container, workspace_id, campaign_id, contact_id, NOW)
    missed = CallReport(system_outcome=SystemOutcome.NO_ANSWER, ended_at=NOW + timedelta(seconds=40))
    await report(container, workspace_id, attempt_id, missed, NOW + timedelta(seconds=40))
    return attempt_id


async def _link(admin_db, workspace_id, contact_id) -> CampaignContact:
    [link] = await rows(admin_db, workspace_id, CampaignContact, CampaignContact.contact_id == contact_id)
    return link


async def _unreached_jobs(admin_db, workspace_id, contact_id) -> list[JourneyJob]:
    return await rows(
        admin_db,
        workspace_id,
        JourneyJob,
        JourneyJob.contact_id == contact_id,
        JourneyJob.idempotency_key.like("playbook:unreached:%"),
    )


async def test_an_unanswered_call_is_retried_past_the_attempt_limit_once(
    campaign, client, admin_db, app_container, make_dialler, new_workspace
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    leela, ramesh = contacts["Leela Menon"], contacts["Ramesh Nair"]

    # Leela misses all three attempts: the campaign gives up and sends its unreached follow-up.
    missed = [await _unanswered(app_container, workspace_id, campaign_id, leela) for _ in range(3)]
    link = await _link(admin_db, workspace_id, leela)
    assert (link.status, link.final_outcome, link.attempts) == ("done", "unreached", 3)
    followups = await _unreached_jobs(admin_db, workspace_id, leela)
    assert followups

    # Ramesh answers.
    answered = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    await report(app_container, workspace_id, answered, connected(answered), NOW + timedelta(minutes=3))

    # Only Leela's latest call offers a retry.
    calls = (await client.get("/v1/calls", headers=h)).json()["items"]
    offered = {c["id"]: c["can_retry"] for c in calls}
    assert offered == {
        str(missed[0]): False,
        str(missed[1]): False,
        str(missed[2]): True,
        str(answered): False,
    }
    assert not any(c["retry_queued"] for c in calls)

    async def retry(call_id, headers=h):
        return await client.post(f"/v1/calls/{call_id}/retry", headers=headers)

    assert (await retry(answered)).json()["error"]["code"] == "call_answered"
    assert (await retry(missed[0])).json()["error"]["code"] == "not_latest_call"
    assert (await retry(uuid.uuid4())).status_code == 404
    async with admin_db.tenant(workspace_id) as session:
        reviewer, _ = await issue_api_key(session, workspace_id, name="reviewer", role="reviewer")
    assert (await retry(missed[2], auth(reviewer))).status_code == 403
    _, other_key = await new_workspace("Other School")
    assert (await retry(missed[2], auth(other_key))).status_code == 404

    # The retry: Leela is next in the queue; the campaign is not running yet.
    queued = await retry(missed[2])
    assert queued.status_code == 200, queued.text
    assert queued.json()["campaign_running"] is False
    link = await _link(admin_db, workspace_id, leela)
    assert (link.status, link.final_outcome, link.next_eligible_at) == ("pending", None, NOW)
    assert link.retry_requested_at == NOW and link.attempts == 3
    [asked] = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.retry_requested")
    assert asked.target_id == str(missed[2]) and asked.data["attempts_used"] == 3
    [latest] = [
        c for c in (await client.get("/v1/calls", headers=h)).json()["items"] if c["id"] == str(missed[2])
    ]
    assert (latest["can_retry"], latest["retry_queued"]) == (False, True)

    # Once calling starts, the dialler rings her though her three attempts are used.
    await credit(admin_db, workspace_id, "1000", f"invoice-{uuid.uuid4()}")
    assert (await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)).status_code == 201
    dialler, dispatcher = make_dialler()
    await dialler.tick()
    placed = {job.attempt_id for job in ours(dispatcher, workspace_id)}
    [again] = await rows(
        admin_db, workspace_id, CallAttempt, CallAttempt.contact_id == leela, CallAttempt.id.in_(placed)
    )

    # She misses it too: she is closed again, without a second "we could not reach you" message.
    missed_again = CallReport(system_outcome=SystemOutcome.NO_ANSWER, ended_at=NOW + timedelta(minutes=1))
    await report(app_container, workspace_id, again.id, missed_again, NOW + timedelta(minutes=1))
    link = await _link(admin_db, workspace_id, leela)
    assert (link.status, link.final_outcome, link.attempts) == ("done", "unreached", 4)
    assert link.retry_requested_at is None
    assert len(await _unreached_jobs(admin_db, workspace_id, leela)) == len(followups)

    # The new call is the one that may be retried now.
    calls = (await client.get("/v1/calls", params={"contact_id": str(leela)}, headers=h)).json()["items"]
    assert [c["can_retry"] for c in calls if c["id"] == str(again.id)] == [True]
    assert not any(c["can_retry"] for c in calls if c["id"] != str(again.id))
