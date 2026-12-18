"""The post-call loop end to end: call result -> analysis -> outcome -> playbook -> messages and tasks.

Runs against the test database as the restricted application role, with a scripted language
model and the recording WhatsApp sender. The clock starts at Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from reachloop.channels.whatsapp import ButtonsReply, RecordingWhatsAppSender
from reachloop.db.models import (
    AuditEvent,
    CampaignContact,
    ConsentRecord,
    Contact,
    ContactMemory,
    JourneyJob,
    KnowledgeSet,
    Message,
    OptOut,
    Outcome,
    Task,
    UsageRecord,
    WhatsAppSend,
)
from reachloop.domain.calls.results import SystemOutcome
from reachloop.services.calls import FAILURE_RETRY_DELAY, CallReport
from reachloop.services.common import SYSTEM
from reachloop.services.journeys import ANALYSIS_ATTEMPTS
from reachloop.worker import build_runner
from tests.factories import NOW, VISIT, answer, ist, make_transcript, outage, scripted_gateway, turn
from tests.integration.conftest import auth

pytestmark = pytest.mark.integration

CSV = """Parent or guardian name,Mobile number,Student name,Grade or course of interest,Enquiry source,Enquiry date,Preferred language,Area,Notes
Ramesh Nair,9810000001,Ananya,Grade 6,Website form,06/12/2026,English,Kakkanad,
Leela Menon,9810000002,Arjun,Grade 2,Education fair,06/12/2026,English,Edappally,
Suresh Kumar,9810000003,Diya,LKG,Website form,07/12/2026,Hindi,Aluva,
Fathima Rahim,9810000004,Ayaan,Grade 9,Facebook ad,05/12/2026,,Kaloor,
Joseph Thomas,9810000005,Maria,Grade 4,Website form,07/12/2026,English,Vyttila,
"""
TEMPLATES = (
    "visit_confirmation",
    "visit_reminder",
    "brochure_and_fees",
    "thank_you",
    "call_me_back",
    "visit_today",
    "visit_missed",
)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


async def ready_campaign(
    client, admin_db, new_workspace, *, own_caller_id: bool = True
) -> tuple[uuid.UUID, str, str, dict[str, uuid.UUID]]:
    """A published Admissions campaign with five contacts, each opted in to WhatsApp.

    It calls from the workspace's own caller ID, or with `own_caller_id=False` attaches none and
    calls from the platform's number.
    """
    workspace_id, key = await new_workspace(a2p_declaration_ref="A2P-2026-0042")
    h = auth(key)
    caller_ids = []
    if own_caller_id:
        caller = await client.post(
            "/v1/caller-ids",
            json={"number": "140 123 4567", "series": "140", "declaration_ref": "DECL-7"},
            headers=h,
        )
        caller_ids.append(caller.json()["id"])
    for template in TEMPLATES:
        category = "utility" if template.startswith("visit") else "marketing"
        await client.put(
            f"/v1/whatsapp-templates/{template}/en-IN",
            json={"category": category, "status": "approved"},
            headers=h,
        )
    async with admin_db.tenant(workspace_id) as session:
        knowledge = KnowledgeSet(workspace_id=workspace_id, name="Fees 2027-28", status="approved")
        session.add(knowledge)
    campaign = (await client.post("/v1/campaigns", json={"name": "2027-28 intake"}, headers=h)).json()
    upload = (
        await client.post(
            "/v1/contact-imports",
            data={"campaign_id": campaign["id"]},
            files={"file": ("enquiries.csv", CSV.encode(), "text/csv")},
            headers=h,
        )
    ).json()
    commit = await client.post(
        f"/v1/contact-imports/{upload['id']}/commit", json={"mapping": upload["suggested_mapping"]}, headers=h
    )
    assert commit.json()["report"]["added_to_campaign"] == 5, commit.text
    edited = await client.patch(
        f"/v1/campaigns/{campaign['id']}/draft",
        json={
            "revision": 1,
            "changes": {
                "institution_name": "Greenfield Academy",
                "caller_id_ids": caller_ids,
                "knowledge": {"knowledge_set_id": str(knowledge.id)},
            },
        },
        headers=h,
    )
    assert edited.status_code == 200, edited.text
    published = await client.post(f"/v1/campaigns/{campaign['id']}/versions/1/publish", headers=h)
    assert published.status_code == 201, published.text

    async with admin_db.tenant(workspace_id) as session:
        contacts = {
            c.name: c.id
            for c in await session.scalars(select(Contact).where(Contact.workspace_id == workspace_id))
        }
        for contact_id in contacts.values():
            session.add(
                ConsentRecord(
                    workspace_id=workspace_id,
                    contact_id=contact_id,
                    channel="whatsapp",
                    basis="explicit_consent",
                    source="Enquiry form WhatsApp checkbox",
                    captured_at=NOW - timedelta(days=2),
                    proof_ref="test:whatsapp-opt-in",
                )
            )
    return workspace_id, key, campaign["id"], contacts


@pytest.fixture
async def campaign(client, admin_db, new_workspace):
    return await ready_campaign(client, admin_db, new_workspace)


@pytest.fixture
def make_runner(settings, app_container):
    def make(*replies, clock: Clock):
        gateway, provider = scripted_gateway(*replies)
        sender = RecordingWhatsAppSender()
        runner = build_runner(settings, db=app_container.db, gateway=gateway, whatsapp=sender, clock=clock)
        return runner, sender, provider

    return make


async def dial(container, workspace_id, campaign_id, contact_id, at: datetime) -> uuid.UUID:
    async with container.db.tenant(workspace_id) as session:
        attempt = await container.calls.open_attempt(
            session, workspace_id, campaign_id=uuid.UUID(campaign_id), contact_id=contact_id, now=at
        )
    return attempt.id


async def report(container, workspace_id, attempt_id, call: CallReport, at: datetime) -> None:
    async with container.db.tenant(workspace_id) as session:
        await container.calls.record_result(session, SYSTEM, workspace_id, attempt_id, call, now=at)


def connected(attempt_id: uuid.UUID, **changes) -> CallReport:
    return CallReport(
        system_outcome=SystemOutcome.CONNECTED,
        answered_at=NOW,
        ended_at=NOW + timedelta(minutes=2, seconds=30),
        amd_result="human",
        transcript=make_transcript(attempt_id, **changes),
    )


async def rows(container, workspace_id, model, *where, order=None):
    async with container.db.tenant(workspace_id) as session:
        query = select(model).where(*where)
        if order is not None:
            query = query.order_by(order)
        return list(await session.scalars(query))


async def link_of(container, workspace_id, contact_id) -> CampaignContact:
    return (await rows(container, workspace_id, CampaignContact, CampaignContact.contact_id == contact_id))[0]


# --- Journeys --------------------------------------------------------------------------------


async def test_a_hot_lead_gets_a_confirmation_a_counsellor_task_and_a_reminder(
    campaign, client, app_container, make_runner, new_workspace
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    ramesh = contacts["Ramesh Nair"]
    clock = Clock(NOW + timedelta(minutes=3))
    runner, sender, provider = make_runner(answer(), clock=clock)

    attempt_id = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    await report(app_container, workspace_id, attempt_id, connected(attempt_id), clock.now)
    await report(
        app_container, workspace_id, attempt_id, connected(attempt_id), clock.now
    )  # repeat is harmless
    assert await runner.run_until_idle() == 2  # analysis, then the counsellor task

    recorded_at = clock.now
    [outcome] = await rows(app_container, workspace_id, Outcome)
    assert (outcome.label, outcome.sub_label, outcome.validation_status) == ("lead", "hot", "valid")
    assert outcome.prompt_version == "call_analyser@1.2.0" and outcome.actioned_at == recorded_at
    # The model saw only the fields the script uses, never the phone number.
    prompt = "".join(m.content for m in provider.requests[0][1])
    assert "Ananya" in prompt and "9810000001" not in prompt and "Website form" not in prompt
    [task] = await rows(app_container, workspace_id, Task)
    assert (task.kind, task.due_at, task.outcome_id) == (
        "follow_up",
        recorded_at + timedelta(minutes=15),
        outcome.id,
    )

    # The confirmation waits ten minutes after the call.
    assert sender.sent == []
    clock.now = recorded_at + timedelta(minutes=10)
    assert await runner.run_until_idle() == 1
    [sent] = sender.sent
    assert (sent.to_e164, sent.template, sent.language) == ("+919810000001", "visit_confirmation", "en-IN")
    assert sent.parameters["visit_time"] == "Sat 12 Dec, 10:30 AM"
    assert task.reason == "Lead (hot): follow up with the contact"
    link = await link_of(app_container, workspace_id, ramesh)
    assert (link.status, link.final_outcome, link.attempts, link.tried_bands) == (
        "done",
        "lead",
        1,
        ["morning"],
    )

    # The parent booked a visit, so the brochure meant for an application-only lead is skipped.
    steps = sorted(
        await rows(app_container, workspace_id, JourneyJob, JourneyJob.kind == "playbook_step"),
        key=lambda j: j.step["index"],
    )
    assert [(j.step["template"], j.status) for j in steps] == [
        ("visit_confirmation", "done"),
        ("brochure_and_fees", "skipped"),
        (None, "done"),
        ("visit_reminder", "scheduled"),
        ("visit_today", "scheduled"),
    ]
    assert steps[1].result == {"skipped": "condition_not_met"}
    assert steps[3].run_at == datetime.fromisoformat(VISIT) - timedelta(days=1)
    assert steps[4].run_at == datetime.fromisoformat(VISIT) - timedelta(hours=3)
    usage = await rows(app_container, workspace_id, UsageRecord, order=UsageRecord.kind)
    assert [u.kind for u in usage] == ["llm:call_analysis", "whatsapp:utility"]

    # The reminder goes out the day before the visit.
    clock.now = ist(2026, 12, 11, 10, 31)
    assert await runner.run_until_idle() == 1
    assert [m.template for m in sender.sent] == ["visit_confirmation", "visit_reminder"]
    messages = await rows(app_container, workspace_id, Message)
    assert {m.status for m in messages} == {"sent"} and len(messages) == 2
    # Each send is recorded so the platform number's webhooks find their way back here.
    [contact] = await rows(app_container, workspace_id, Contact, Contact.id == ramesh)
    routes = await rows(app_container, workspace_id, WhatsAppSend)
    assert {(r.provider_message_id, r.phone_hash) for r in routes} == {
        (m.provider_message_id, contact.phone_hash) for m in messages
    }

    # The API shows the call, its outcome and its transcript; reading a transcript is audited.
    call = (await client.get(f"/v1/calls/{attempt_id}", headers=h)).json()
    assert call["outcome"]["label"] == "lead" and call["has_transcript"] and call["band"] == "morning"
    transcript = (await client.get(f"/v1/calls/{attempt_id}/transcript", headers=h)).json()
    assert transcript["tool_calls"][1]["name"] == "book_visit"
    reads = await rows(app_container, workspace_id, AuditEvent, AuditEvent.action == "transcript.read")
    assert len(reads) == 1

    # The counsellor works the task.
    [open_task] = (await client.get("/v1/tasks", headers=h)).json()
    # The task names the person it is about, with the phone masked.
    assert open_task["contact_name"] and open_task["contact_phone_masked"].startswith("******")
    acked = await client.post(f"/v1/tasks/{open_task['id']}/acknowledge", headers=h)
    assert acked.status_code == 200 and acked.json()["status"] == "acknowledged"
    assert (await client.post(f"/v1/tasks/{open_task['id']}/acknowledge", headers=h)).status_code == 409
    done = await client.post(f"/v1/tasks/{open_task['id']}/complete", headers=h)
    assert done.json()["status"] == "done"
    assert (await client.get("/v1/tasks", headers=h)).json() == []

    # Another workspace sees none of these jobs.
    other_id, _ = await new_workspace("Other School")
    async with app_container.db.tenant(other_id) as session:
        assert await session.scalar(select(func.count()).select_from(JourneyJob)) == 0


async def test_a_low_confidence_call_waits_for_a_reviewer_before_any_follow_up(
    campaign, client, app_container, make_runner
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    leela = contacts["Leela Menon"]
    clock = Clock(NOW + timedelta(minutes=3))
    unsure = answer(
        sub_label="warm",
        next_action="send_brochure",
        confidence=0.55,
        fields={"visit_slot": None, "visitors": None},
    )
    runner, sender, _ = make_runner(unsure, clock=clock)

    attempt_id = await dial(app_container, workspace_id, campaign_id, leela, NOW)
    await report(app_container, workspace_id, attempt_id, connected(attempt_id, tool_calls=[]), clock.now)
    assert await runner.run_until_idle() == 1

    [outcome] = await rows(app_container, workspace_id, Outcome)
    assert (outcome.validation_status, float(outcome.confidence), outcome.actioned_at) == (
        "needs_review",
        0.55,
        None,
    )
    assert sender.sent == []
    # A reviewer is asked within the hour; the agent promised nothing, so it is not urgent.
    [review] = await rows(app_container, workspace_id, Task)
    assert (review.kind, review.due_at, review.outcome_id) == (
        "review",
        clock.now + timedelta(hours=1),
        outcome.id,
    )
    queue = (await client.get("/v1/review-queue", headers=h)).json()
    assert [item["outcome"]["id"] for item in queue] == [str(outcome.id)]
    assert (await link_of(app_container, workspace_id, leela)).status == "in_progress"

    bad = await client.post(
        f"/v1/outcomes/{outcome.id}/review",
        json={"outcome": "not_interested", "sub_label": "hot", "next_action": "thank_and_close"},
        headers=h,
    )
    assert bad.status_code == 422
    reviewed = await client.post(
        f"/v1/outcomes/{outcome.id}/review",
        json={
            "outcome": "lead",
            "sub_label": "warm",
            "next_action": "send_brochure",
            "note": "She wants the brochure before deciding.",
        },
        headers=h,
    )
    assert reviewed.status_code == 200, reviewed.text
    body = reviewed.json()
    assert (body["validation_status"], body["review_label"], body["label"]) == ("reviewed", "lead", "lead")
    assert body["review"]["note"] == "She wants the brochure before deciding."
    assert (
        await client.post(f"/v1/outcomes/{outcome.id}/review", json=body["review"], headers=h)
    ).status_code == 409
    assert (await client.get("/v1/review-queue", headers=h)).json() == []
    # Reviewing the call closes its review task.
    [review] = await rows(app_container, workspace_id, Task)
    assert (review.status, review.completed_at) == ("done", NOW)

    # The brochure goes 30 minutes after the review, which came through the API (the API clock, NOW).
    assert await runner.run_until_idle() == 0
    clock.now = NOW + timedelta(minutes=30)
    assert await runner.run_until_idle() == 1
    assert [m.template for m in sender.sent] == ["brochure_and_fees"]
    recall = (await rows(app_container, workspace_id, JourneyJob, JourneyJob.status == "scheduled"))[0]
    assert recall.step["action"] == "recall" and recall.run_at == NOW + timedelta(days=3)

    # Three days later the recall puts Leela back in the dialling queue.
    clock.now = ist(2026, 12, 11, 11, 10)
    assert await runner.run_until_idle() == 1
    link = await link_of(app_container, workspace_id, leela)
    assert (link.status, link.next_eligible_at) == ("pending", clock.now)


async def test_a_counsellor_request_and_an_unrecorded_promise_each_get_a_task(
    campaign, app_container, make_runner
):
    """Seen live (17 December 2026): a parent asked for a counsellor "right now" and was told a
    visit was booked, though no tool booked it. Both reach a person whatever the playbook does."""
    workspace_id, _, campaign_id, contacts = campaign
    fathima = contacts["Fathima Rahim"]
    clock = Clock(NOW + timedelta(minutes=3))
    wants_a_person = answer(
        sub_label="warm",
        next_action="counsellor_callback",
        fields={"visit_slot": None, "visitors": None, "counsellor_requested": True},
    )
    runner, _, _ = make_runner(wants_a_person, clock=clock)

    attempt_id = await dial(app_container, workspace_id, campaign_id, fathima, NOW)
    said = [
        turn("agent", "Hello, I'm Asha from Greenfield Academy. Is now a good time?"),
        turn("caller", "Can a counsellor call me right now? And book a visit for Monday."),
        turn("agent", "Your visit has been booked for Monday at 10 AM. A counsellor will call you shortly."),
    ]
    await report(
        app_container, workspace_id, attempt_id, connected(attempt_id, turns=said, tool_calls=[]), clock.now
    )
    await runner.run_until_idle()

    [outcome] = await rows(app_container, workspace_id, Outcome)
    assert (outcome.validation_status, outcome.next_action) == ("valid", "counsellor_callback")
    tasks = sorted(await rows(app_container, workspace_id, Task), key=lambda t: t.due_at)
    assert [(t.kind, t.due_at, t.outcome_id) for t in tasks] == [
        ("follow_up", clock.now, outcome.id),
        ("follow_up", clock.now + timedelta(minutes=15), outcome.id),
    ]
    assert tasks[0].reason == (
        "Call the family back: they asked to speak to a counsellor. "
        "The agent told them a counsellor would call."
    )
    assert tasks[1].reason.startswith("Confirm with the family: the agent promised a booked visit")


async def test_a_doubtful_call_with_an_unrecorded_promise_is_reviewed_within_minutes(
    campaign, app_container, make_runner
):
    workspace_id, _, campaign_id, contacts = campaign
    joseph = contacts["Joseph Thomas"]
    clock = Clock(NOW + timedelta(minutes=3))
    unsure = answer(sub_label="warm", next_action="send_brochure", confidence=0.5)
    runner, sender, _ = make_runner(unsure, clock=clock)

    attempt_id = await dial(app_container, workspace_id, campaign_id, joseph, NOW)
    said = [
        turn("agent", "Hello, I'm Asha from Greenfield Academy. Is now a good time?"),
        turn("caller", "Yes. Saturday is fine."),
        turn("agent", "I've booked it for Saturday at 10:30."),
    ]
    await report(
        app_container, workspace_id, attempt_id, connected(attempt_id, turns=said, tool_calls=[]), clock.now
    )
    assert await runner.run_until_idle() == 1

    [review] = await rows(app_container, workspace_id, Task)
    assert (review.kind, review.due_at) == ("review", clock.now + timedelta(minutes=15))
    assert review.reason == (
        "Review the call: no follow-up starts until it is reviewed. "
        "The agent promised a booked visit, but nothing was recorded."
    )
    assert sender.sent == []


async def test_an_unreached_contact_is_retried_in_new_bands_then_messaged(
    campaign, app_container, make_runner
):
    workspace_id, _, campaign_id, contacts = campaign
    suresh = contacts["Suresh Kumar"]
    runner, sender, _ = make_runner(clock=(clock := Clock(NOW)))

    # A trunk failure is ours: it does not use an attempt and is retried after a short wait.
    first = await dial(app_container, workspace_id, campaign_id, suresh, NOW)
    await report(
        app_container, workspace_id, first, CallReport(SystemOutcome.TRUNK_FAILURE, NOW, sip_status=503), NOW
    )
    link = await link_of(app_container, workspace_id, suresh)
    assert (link.attempts, link.status, link.next_eligible_at) == (0, "pending", NOW + FAILURE_RETRY_DELAY)

    for at, outcome, next_try in [
        (ist(2026, 12, 8, 11, 1), SystemOutcome.NO_ANSWER, ist(2026, 12, 8, 13, 0)),
        (ist(2026, 12, 8, 13, 30), SystemOutcome.NO_ANSWER, ist(2026, 12, 8, 16, 0)),
    ]:
        attempt_id = await dial(app_container, workspace_id, campaign_id, suresh, at)
        await report(app_container, workspace_id, attempt_id, CallReport(outcome, at, sip_status=480), at)
        link = await link_of(app_container, workspace_id, suresh)
        assert (link.status, link.next_eligible_at) == ("pending", next_try)

    last_at = ist(2026, 12, 8, 16, 30)
    attempt_id = await dial(app_container, workspace_id, campaign_id, suresh, last_at)
    await report(
        app_container,
        workspace_id,
        attempt_id,
        CallReport(SystemOutcome.BUSY, last_at, sip_status=486),
        last_at,
    )
    link = await link_of(app_container, workspace_id, suresh)
    assert (link.attempts, link.tried_bands) == (3, ["morning", "afternoon", "evening"])
    assert (link.status, link.final_outcome) == ("done", "unreached")

    # The call-me-back message waits 30 minutes after the last attempt.
    clock.now = last_at + timedelta(minutes=1)
    assert await runner.run_until_idle() == 0
    clock.now = last_at + timedelta(minutes=30)
    assert await runner.run_until_idle() == 1
    [sent] = sender.sent
    assert sent.template == "call_me_back" and sent.to_e164 == "+919810000003"


async def test_a_follow_up_inside_the_service_window_goes_out_free(
    campaign, admin_db, app_container, make_runner
):
    workspace_id, _, campaign_id, contacts = campaign
    suresh = contacts["Suresh Kumar"]
    runner, sender, _ = make_runner(clock=(clock := Clock(NOW)))

    attempts = [ist(2026, 12, 8, 11, 1), ist(2026, 12, 8, 13, 30), ist(2026, 12, 8, 16, 30)]
    for at in attempts:
        attempt_id = await dial(app_container, workspace_id, campaign_id, suresh, at)
        await report(app_container, workspace_id, attempt_id, CallReport(SystemOutcome.NO_ANSWER, at), at)
    # Suresh never picked up, but wrote to the platform's number on WhatsApp that afternoon.
    async with admin_db.tenant(workspace_id) as session:
        session.add(
            ContactMemory(
                workspace_id=workspace_id, contact_id=suresh, last_inbound_at=ist(2026, 12, 8, 15, 0)
            )
        )

    clock.now = attempts[-1] + timedelta(minutes=30)
    assert await runner.run_until_idle() == 1
    # The same words and buttons, as a free session message instead of the paid template.
    assert sender.sent == []
    [reply] = sender.replies
    assert reply.to_e164 == "+919810000003" and reply.credentials is None
    assert isinstance(reply.content, ButtonsReply)
    assert [(b.id, b.title) for b in reply.content.buttons] == [
        ("call_me_back", "Call me back"),
        ("book_visit", "Book a campus visit"),
        ("not_interested", "Not interested"),
    ]
    assert "we tried to call you from Greenfield Academy" in reply.content.body
    [message] = await rows(app_container, workspace_id, Message)
    assert (message.kind, message.template_name, message.status, message.cost_inr) == (
        "session",
        "call_me_back",
        "sent",
        0,
    )
    [step] = await rows(app_container, workspace_id, JourneyJob, JourneyJob.kind == "playbook_step")
    assert step.result == {"message_id": str(message.id), "sent_as": "session"}
    # Nothing to pay, so no vendor line.
    assert await rows(app_container, workspace_id, UsageRecord) == []


async def test_do_not_call_blocks_every_channel(campaign, app_container, make_runner):
    workspace_id, _, campaign_id, contacts = campaign
    fathima = contacts["Fathima Rahim"]
    runner, _, _ = make_runner(clock=Clock(NOW))

    attempt_id = await dial(app_container, workspace_id, campaign_id, fathima, NOW)
    await report(
        app_container,
        workspace_id,
        attempt_id,
        CallReport(SystemOutcome.DO_NOT_CALL, NOW, answered_at=NOW),
        NOW,
    )
    [opt_out] = await rows(app_container, workspace_id, OptOut)
    assert opt_out.source == "call"
    link = await link_of(app_container, workspace_id, fathima)
    assert (link.status, link.final_outcome) == ("stopped", "do_not_call")
    assert (await rows(app_container, workspace_id, Contact, Contact.id == fathima))[
        0
    ].opted_out_at is not None

    assert await runner.run_until_idle() == 1
    [job] = await rows(app_container, workspace_id, JourneyJob)
    assert (job.status, job.result) == ("done", {"opt_out_created": False})


async def test_a_model_outage_is_retried_then_the_call_waits_for_a_person(
    campaign, client, app_container, make_runner
):
    workspace_id, key, campaign_id, contacts = campaign
    clock = Clock(NOW + timedelta(minutes=3))
    runner, sender, _ = make_runner(*[outage()] * 100, clock=clock)

    attempt_id = await dial(app_container, workspace_id, campaign_id, contacts["Joseph Thomas"], NOW)
    await report(app_container, workspace_id, attempt_id, connected(attempt_id), clock.now)
    for _ in range(ANALYSIS_ATTEMPTS + 1):
        await runner.run_due()
        clock.now += timedelta(hours=2)

    [outcome] = await rows(app_container, workspace_id, Outcome)
    assert (outcome.label, outcome.validation_status, outcome.next_action) == (
        "unanalysed",
        "needs_review",
        "human_review",
    )
    assert outcome.analysis["failure"]
    [job] = await rows(app_container, workspace_id, JourneyJob)
    assert (job.status, job.attempts) == ("done", ANALYSIS_ATTEMPTS)
    assert sender.sent == []
    queue = (await client.get("/v1/review-queue", headers=auth(key))).json()
    assert [item["outcome"]["label"] for item in queue] == ["unanalysed"]
