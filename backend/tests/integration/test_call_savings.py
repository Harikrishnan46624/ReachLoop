"""Call minutes not spent: a WhatsApp first touch before calling, voicemail found from the
transcript and not charged, dead numbers dropped, a gap between campaigns, and A/B variants.

Voice calls are not placed: the dialler's dispatcher records jobs, and Sarvam's result webhook is
delivered by the test. The clock starts at Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from reachloop.db.models import (
    AuditEvent,
    CallAttempt,
    CampaignContact,
    Contact,
    CreditEntry,
    JourneyJob,
)
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.campaigns.spec import Experiment
from reachloop.domain.experiments import variant_for
from reachloop.services.calls import CallReport
from reachloop.services.contact_memory import record_turn
from tests.factories import NOW
from tests.integration import test_mvp_loop
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import credit, ours, rows
from tests.integration.test_post_call_loop import Clock, report

pytestmark = pytest.mark.integration

campaign = test_mvp_loop.campaign
make_dialler = test_mvp_loop.make_dialler


async def _republish(client, h, campaign_id: str, **changes) -> None:
    """Change the draft and publish it as the campaign's next version."""
    detail = (await client.get(f"/v1/campaigns/{campaign_id}", headers=h)).json()
    edited = await client.patch(
        f"/v1/campaigns/{campaign_id}/draft",
        json={"revision": detail["draft_revision"], "changes": changes},
        headers=h,
    )
    assert edited.status_code == 200, edited.text
    version = detail["current_version"] + 1
    published = await client.post(f"/v1/campaigns/{campaign_id}/versions/{version}/publish", headers=h)
    assert published.status_code == 201, published.text


async def _start(client, admin_db, workspace_id, h, campaign_id) -> None:
    await credit(admin_db, workspace_id, "1000", f"invoice-{uuid.uuid4()}")
    started = await client.post(f"/v1/campaigns/{campaign_id}/runs", headers=h)
    assert started.status_code == 201, started.text


def _result(job, status: str, *, duration: int = 0, said: tuple[str, ...] = (), failure: str | None = None):
    return {
        "attempt_id": f"sarvam-{job.attempt_id}",
        "status": status,
        "app_id": "reachloop-agent",
        "app_version": 3,
        "duration": duration,
        "interaction_id": f"i-{job.attempt_id}",
        "failure_reason": failure,
        "final_agent_variables": {},
        "webhook_config": {
            "metadata": {"reachloop_attempt_id": str(job.attempt_id), "reachloop_token": job.token}
        },
        "interaction_transcript": [{"role": "user", "en_text": text} for text in said],
    }


async def _stop_jobs(admin_db, workspace_id) -> None:
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == workspace_id, JourneyJob.status == "scheduled")
            .values(status="skipped")
        )


async def test_voicemail_is_found_from_the_transcript_and_a_dead_number_is_dropped(
    campaign, client, admin_db, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await _start(client, admin_db, workspace_id, h, campaign_id)
    dialler, dispatcher = make_dialler()
    await dialler.tick()
    jobs = ours(dispatcher, workspace_id)
    attempts = {a.id: a for a in await rows(admin_db, workspace_id, CallAttempt)}
    by_contact = {attempts[j.attempt_id].contact_id: j for j in jobs}

    # A network message answered Ramesh's phone: recorded as voicemail, retried, not charged.
    ramesh = by_contact[contacts["Ramesh Nair"]]
    machine = _result(
        ramesh,
        "connected",
        duration=18,
        said=("The number you have dialled is currently switched off. Please try after some time.",),
    )
    reported = await client.post("/v1/webhooks/sarvam/calls", json=machine)
    assert reported.status_code == 200, reported.text
    assert reported.json()["system_outcome"] == "voicemail"
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == ramesh.attempt_id)
    assert (attempt.amd_result, attempt.cost_inr or 0) == ("transcript", 0)
    assert (
        await rows(admin_db, workspace_id, CreditEntry, CreditEntry.ref == f"call:{ramesh.attempt_id}") == []
    )
    [link] = await rows(
        admin_db, workspace_id, CampaignContact, CampaignContact.contact_id == contacts["Ramesh Nair"]
    )
    assert link.status == "pending" and link.next_eligible_at is not None

    # Leela's number does not exist: she is marked, and never dialled again.
    leela = by_contact[contacts["Leela Menon"]]
    dead = _result(leela, "failed", failure="SIP 404 Not Found: number does not exist")
    assert (await client.post("/v1/webhooks/sarvam/calls", json=dead)).status_code == 200
    [contact] = await rows(admin_db, workspace_id, Contact, Contact.id == contacts["Leela Menon"])
    assert contact.invalid_reason == "number_not_in_service"
    [link] = await rows(
        admin_db, workspace_id, CampaignContact, CampaignContact.contact_id == contacts["Leela Menon"]
    )
    assert (link.status, link.final_outcome) == ("done", "invalid_number")
    marked = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "contact.number_invalid")
    assert len(marked) == 1

    # Suresh picked up and said nothing: unanswered, retried, not analysed and not charged.
    suresh = by_contact[contacts["Suresh Kumar"]]
    silent = _result(suresh, "connected", duration=19)
    silent["interaction_transcript"] = [
        {"role": "agent", "en_text": "Hello, I'm Asha from Greenfield Academy. Is now a good time?"},
        {"role": "agent", "en_text": "Hello? Can you hear me?"},
    ]
    reported = await client.post("/v1/webhooks/sarvam/calls", json=silent)
    assert reported.status_code == 200, reported.text
    assert reported.json()["system_outcome"] == "no_answer"
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == suresh.attempt_id)
    assert (attempt.amd_result, attempt.cost_inr or 0) == ("silent", 0)
    [link] = await rows(
        admin_db, workspace_id, CampaignContact, CampaignContact.contact_id == contacts["Suresh Kumar"]
    )
    assert link.status == "pending" and link.final_outcome is None
    analyses = await rows(
        admin_db,
        workspace_id,
        JourneyJob,
        JourneyJob.kind == "analyse_call",
        JourneyJob.call_attempt_id == suresh.attempt_id,
    )
    assert analyses == []

    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["savings"]["voicemail_calls_not_charged"] == 1
    assert funnel["savings"]["dead_numbers_stopped"] == 1
    await _stop_jobs(admin_db, workspace_id)


async def test_a_whatsapp_first_touch_saves_the_call_for_people_who_reply(
    campaign, client, admin_db, app_container, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await client.put(
        "/v1/whatsapp-templates/enquiry_thanks/en-IN",
        json={"category": "utility", "status": "approved"},
        headers=h,
    )
    await _republish(
        client,
        h,
        campaign_id,
        first_touch={"template": "enquiry_thanks", "mode": "call_if_no_reply", "wait_minutes": 120},
    )
    await _start(client, admin_db, workspace_id, h, campaign_id)
    clock = Clock(NOW)
    dialler, dispatcher = make_dialler(clock=clock)

    # The first tick writes to everyone instead of calling.
    await dialler.tick()
    assert ours(dispatcher, workspace_id) == []
    touches = await rows(
        admin_db, workspace_id, JourneyJob, JourneyJob.idempotency_key.like("playbook:first_touch:%")
    )
    assert len(touches) == 5 and {j.step["template"] for j in touches} == {"enquiry_thanks"}
    links = await rows(admin_db, workspace_id, CampaignContact)
    assert {link.first_touch_at for link in links} == {NOW}
    assert {link.next_eligible_at for link in links} == {NOW + timedelta(minutes=120)}
    await dialler.tick()  # nothing is due yet, and nobody is written to twice
    assert ours(dispatcher, workspace_id) == []
    assert (
        len(
            await rows(
                admin_db, workspace_id, JourneyJob, JourneyJob.idempotency_key.like("playbook:first_touch:%")
            )
        )
        == 5
    )

    # Ramesh replies on WhatsApp; two hours on, everyone else is called, and he is not.
    async with app_container.db.tenant(workspace_id) as session:
        cipher = await app_container.keyring.cipher(session, workspace_id)
        await record_turn(
            session,
            cipher,
            workspace_id=workspace_id,
            contact_id=contacts["Ramesh Nair"],
            campaign_id=uuid.UUID(campaign_id),
            channel="whatsapp",
            speaker="person",
            kind="text",
            text="Yes please send the fees",
            at=NOW + timedelta(minutes=20),
            source_ref="wa-in:first-touch-reply",
        )
    clock.now = NOW + timedelta(minutes=121)
    await dialler.tick()
    called = {
        a.contact_id
        for a in await rows(admin_db, workspace_id, CallAttempt)
        if a.id in {j.attempt_id for j in ours(dispatcher, workspace_id)}
    }
    assert contacts["Ramesh Nair"] not in called and len(called) == 4
    [ramesh] = await rows(
        admin_db, workspace_id, CampaignContact, CampaignContact.contact_id == contacts["Ramesh Nair"]
    )
    assert (ramesh.status, ramesh.final_outcome) == ("done", "replied_on_whatsapp")
    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["savings"]["replied_on_whatsapp_no_call"] == 1
    await _stop_jobs(admin_db, workspace_id)


async def test_call_only_if_asked_writes_and_never_dials(campaign, client, admin_db, make_dialler):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await client.put(
        "/v1/whatsapp-templates/enquiry_thanks/en-IN",
        json={"category": "utility", "status": "approved"},
        headers=h,
    )
    await _republish(
        client, h, campaign_id, first_touch={"template": "enquiry_thanks", "mode": "call_only_if_asked"}
    )
    await _start(client, admin_db, workspace_id, h, campaign_id)
    dialler, dispatcher = make_dialler(clock=Clock(NOW))
    await dialler.tick()
    await dialler.tick()
    assert ours(dispatcher, workspace_id) == []
    links = await rows(admin_db, workspace_id, CampaignContact)
    assert {(link.status, link.final_outcome) for link in links} == {("done", "whatsapp_first_touch")}
    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["savings"]["whatsapp_only_no_call"] == 5
    await _stop_jobs(admin_db, workspace_id)


async def test_each_contact_hears_one_variant_and_results_are_split_by_it(
    campaign, client, admin_db, app_container, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    experiment_spec = {
        "name": "Scholarship mention",
        "variants": [
            {"key": "control", "label": "As approved"},
            {
                "key": "scholarship",
                "label": "Mentions the scholarship",
                "script_note": "Mention the merit scholarship early in the call.",
            },
        ],
    }
    await _republish(client, h, campaign_id, experiment=experiment_spec)
    await _start(client, admin_db, workspace_id, h, campaign_id)
    dialler, dispatcher = make_dialler()
    await dialler.tick()

    # Each contact's variant is the one their id picks, so a retry hears the same opening.
    experiment = Experiment.model_validate(experiment_spec)
    links = {link.contact_id: link for link in await rows(admin_db, workspace_id, CampaignContact)}
    for contact_id, link in links.items():
        assert link.variant == variant_for(experiment, uuid.UUID(campaign_id), contact_id)

    # The variant reaches the agent: the scholarship arm's script carries its note, the control's not.
    attempts = {a.id: a.contact_id for a in await rows(admin_db, workspace_id, CallAttempt)}
    for job in ours(dispatcher, workspace_id):
        context = await client.get(
            f"/v1/agent/attempts/{job.attempt_id}/context", headers={"Authorization": f"Bearer {job.token}"}
        )
        assert context.status_code == 200, context.text
        variant = links[attempts[job.attempt_id]].variant
        assert ("merit scholarship" in context.text) is (variant == "scholarship"), variant

    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    result = funnel["experiment"]
    assert result["name"] == "Scholarship mention"
    assert [v["key"] for v in result["variants"]] == ["control", "scholarship"]
    assert sum(v["contacts"] for v in result["variants"]) == 5
    assert result["significant"] is False and result["enough_data"] is False
    await _stop_jobs(admin_db, workspace_id)


async def test_a_reactivation_campaign_writes_to_past_enquiries_and_calls_only_on_request(
    campaign, client, admin_db, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await client.put(
        "/v1/whatsapp-templates/admissions_open/en-IN",
        json={"category": "marketing", "status": "approved"},
        headers=h,
    )
    first = (await client.get(f"/v1/campaigns/{campaign_id}", headers=h)).json()["draft_spec"]
    created = await client.post(
        "/v1/campaigns", json={"name": "Win back 2026", "template_key": "reactivation"}, headers=h
    )
    assert created.status_code == 201, created.text
    winback = created.json()
    assert winback["draft_spec"]["first_touch"]["mode"] == "call_only_if_asked"
    added = await client.post(
        f"/v1/campaigns/{winback['id']}/people", json={"from_campaign_id": campaign_id}, headers=h
    )
    assert added.json()["added"] == 5
    await _republish_first(client, h, winback["id"], first)
    await _start(client, admin_db, workspace_id, h, winback["id"])
    dialler, dispatcher = make_dialler(clock=Clock(NOW))
    await dialler.tick()
    assert ours(dispatcher, workspace_id) == []
    touches = await rows(
        admin_db, workspace_id, JourneyJob, JourneyJob.idempotency_key.like("playbook:first_touch:%")
    )
    assert {j.step["template"] for j in touches} == {"admissions_open"} and len(touches) == 5
    await _stop_jobs(admin_db, workspace_id)


async def _republish_first(client, h, campaign_id: str, source: dict) -> None:
    """Publish a new campaign's first version with the caller ID and knowledge of another."""
    detail = (await client.get(f"/v1/campaigns/{campaign_id}", headers=h)).json()
    edited = await client.patch(
        f"/v1/campaigns/{campaign_id}/draft",
        json={
            "revision": detail["draft_revision"],
            "changes": {
                "institution_name": source["institution_name"],
                "caller_id_ids": source["caller_id_ids"],
                "knowledge": source["knowledge"],
            },
        },
        headers=h,
    )
    assert edited.status_code == 200, edited.text
    published = await client.post(f"/v1/campaigns/{campaign_id}/versions/1/publish", headers=h)
    assert published.status_code == 201, published.text


async def test_a_family_called_by_one_campaign_is_not_called_by_another_the_same_day(
    campaign, client, admin_db, app_container, make_dialler
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    source = (await client.get(f"/v1/campaigns/{campaign_id}", headers=h)).json()["draft_spec"]
    second = (await client.post("/v1/campaigns", json={"name": "Scholarship week"}, headers=h)).json()
    await client.post(
        f"/v1/campaigns/{second['id']}/people", json={"from_campaign_id": campaign_id}, headers=h
    )
    await _republish_first(client, h, second["id"], source)

    # The first campaign calls everyone at 11:00; nobody answers.
    await _start(client, admin_db, workspace_id, h, campaign_id)
    clock = Clock(NOW)
    dialler, dispatcher = make_dialler(clock=clock)
    await dialler.tick()
    first_jobs = ours(dispatcher, workspace_id)
    assert len(first_jobs) == 5
    for job in first_jobs:
        await report(
            app_container,
            workspace_id,
            job.attempt_id,
            CallReport(system_outcome=SystemOutcome.NO_ANSWER, ended_at=NOW + timedelta(seconds=40)),
            NOW + timedelta(seconds=40),
        )

    # An hour later the second campaign starts: nobody is dialled, the gap is 24 hours.
    clock.now = NOW + timedelta(hours=1)
    started = await client.post(f"/v1/campaigns/{second['id']}/runs", headers=h)
    assert started.status_code == 201, started.text
    await dialler.tick()
    attempts = await rows(admin_db, workspace_id, CallAttempt)
    assert {str(a.campaign_id) for a in attempts} == {campaign_id} and len(attempts) == 5
    await _stop_jobs(admin_db, workspace_id)
