"""The WhatsApp conversation end to end: a parent taps a template's button, and interactive
replies book, move and cancel a campus visit, share directions and the brochure, open the menu
and the Flows.

Webhooks go in over HTTP, signed as Meta signs them; the journey worker sends the replies through
the recording sender. Every workspace here uses the platform's number. The clock is Tue 8 Dec 2026,
11:00 IST.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import select, update

from reachloop.channels.whatsapp import (
    ButtonsReply,
    DocumentReply,
    FlowReply,
    ListReply,
    PlaceReply,
    RecordingWhatsAppSender,
    WhatsAppCredentials,
)
from reachloop.db.models import (
    CampaignContact,
    Contact,
    JourneyJob,
    Message,
    Task,
    VisitBooking,
    VisitSlot,
)
from reachloop.security.crypto import keyed_hash
from reachloop.services.common import SYSTEM
from reachloop.services.conversations import Conversation
from reachloop.services.inbound import record_send
from reachloop.services.journeys import _send_facts
from reachloop.services.opt_outs import block_phone_hash
from reachloop.worker import build_runner
from tests.factories import NOW, ist, scripted_gateway
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import PLATFORM_NUMBER, delivery, rows, signed
from tests.integration.test_post_call_loop import Clock, ready_campaign

pytestmark = pytest.mark.integration

PHONES = {"Ramesh Nair": "919810000001", "Leela Menon": "919810000002", "Joseph Thomas": "919810000005"}
WHEN = str(int(NOW.timestamp()))


def latest() -> datetime:
    """Other tests message the same parents at the same test time, and the database keeps their
    sends between runs. A send dated from the wall clock, years ahead, makes the workspace set up
    last the one the person's unquoted messages route to."""
    return datetime.now(UTC) + timedelta(days=1000)


class Chat:
    """Webhooks in, replies out: one workspace talking to its parents on the platform's number."""

    def __init__(self, client, admin_db, app_container, settings, workspace_id, contacts) -> None:
        self.client, self.admin_db, self.container = client, admin_db, app_container
        self.settings, self.workspace_id, self.contacts = settings, workspace_id, contacts
        self.sender = RecordingWhatsAppSender()
        self.clock = Clock(NOW + timedelta(seconds=5))
        self.runner = build_runner(
            settings,
            db=app_container.db,
            gateway=scripted_gateway()[0],
            whatsapp=self.sender,
            clock=self.clock,
        )
        self.last_out: dict[str, str] = {}
        self.last_in: dict[str, str] = {}  # the provider's id of each person's last message
        self._n = 0

    def hashed(self, name: str) -> bytes:
        return keyed_hash(f"+{PHONES[name]}", self.settings.phone_hash_key_bytes)

    async def template_sent(self, name: str, template: str) -> str:
        """The playbook sent `name` a template from the platform's number."""
        provider_id = f"wamid.T.{uuid.uuid4().hex}"
        async with self.admin_db.tenant(self.workspace_id) as session:
            campaign_id = await session.scalar(
                select(CampaignContact.campaign_id).where(CampaignContact.contact_id == self.contacts[name])
            )
            session.add(
                Message(
                    workspace_id=self.workspace_id,
                    contact_id=self.contacts[name],
                    campaign_id=campaign_id,
                    channel="whatsapp",
                    template_name=template,
                    provider_message_id=provider_id,
                    status="sent",
                    idempotency_key=f"test:{provider_id}",
                    sent_at=NOW,
                )
            )
            await record_send(session, self.workspace_id, provider_id, self.hashed(name), latest())
        self.last_out[name] = provider_id
        return provider_id

    async def says(self, name: str, *, quote: bool = True, **message) -> dict:
        """Post one inbound message, quoting the last thing we sent them, and run the worker."""
        self._n += 1
        body = {"id": f"wamid.in.{uuid.uuid4().hex}.{self._n}", "from": PHONES[name], "timestamp": WHEN}
        if quote and name in self.last_out:
            body["context"] = {"id": self.last_out[name]}
        self.last_in[name] = body["id"]
        raw, headers = signed(delivery(PLATFORM_NUMBER, messages=[{**body, **message}]))
        posted = await self.client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)
        assert posted.json()["stored"] == 1, posted.text
        before = len(self.sender.replies)
        await self.runner.run_until_idle()
        replies = self.sender.replies[before:]
        if replies:
            # The person's next tap quotes our last reply; replies route back through whatsapp_sends.
            async with self.admin_db.tenant(self.workspace_id) as session:
                last = await session.scalar(
                    select(Message.provider_message_id).where(
                        Message.workspace_id == self.workspace_id,
                        Message.idempotency_key == replies[-1].idempotency_key,
                    )
                )
            self.last_out[name] = last
        self.replies = [r.content for r in replies]
        return posted.json()

    async def taps(self, name: str, text: str, payload: str | None = None) -> list:
        await self.says(name, type="button", button={"text": text, "payload": payload or text})
        return self.replies

    async def picks(self, name: str, row_id: str, title: str = "choice") -> list:
        await self.says(
            name,
            type="interactive",
            interactive={"type": "button_reply", "button_reply": {"id": row_id, "title": title}},
        )
        return self.replies

    async def chooses(self, name: str, row_id: str, title: str = "choice") -> list:
        await self.says(
            name,
            type="interactive",
            interactive={"type": "list_reply", "list_reply": {"id": row_id, "title": title}},
        )
        return self.replies

    async def finishes(self, name: str, answers: dict) -> list:
        await self.says(
            name,
            type="interactive",
            interactive={
                "type": "nfm_reply",
                "nfm_reply": {"name": "flow", "body": "Sent", "response_json": json.dumps(answers)},
            },
        )
        return self.replies

    async def writes(self, name: str, text: str, *, quote: bool = False) -> list:
        await self.says(name, quote=quote, type="text", text={"body": text})
        return self.replies


@pytest.fixture
async def chat(client, admin_db, app_container, settings, monkeypatch, new_workspace):
    workspace_id, key, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    monkeypatch.setattr(
        app_container,
        "settings",
        settings.model_copy(
            update={
                "whatsapp_app_secret": SecretStr("app-secret"),
                "whatsapp_verify_token": SecretStr("verify-me"),
                "whatsapp_phone_number_id": PLATFORM_NUMBER,
            }
        ),
    )
    talk = Chat(client, admin_db, app_container, settings, workspace_id, contacts)
    talk.key, talk.campaign_id = key, campaign_id
    yield talk
    # The journey worker takes due jobs from every workspace; leave none behind for other tests.
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == workspace_id, JourneyJob.status.in_(("scheduled", "running")))
            .values(status="skipped")
        )


async def open_slots(client, key: str) -> list[str]:
    made = []
    for day, places in ((11, 10), (12, 3), (14, 10)):
        slot = await client.post(
            "/v1/visit-slots",
            json={
                "label": "Campus tour",
                "starts_at": ist(2026, 12, day, 10, 0).isoformat(),
                "ends_at": ist(2026, 12, day, 11, 0).isoformat(),
                "capacity": places,
            },
            headers=auth(key),
        )
        assert slot.status_code == 201, slot.text
        made.append(slot.json()["id"])
    return made


async def test_a_parent_books_moves_and_cancels_a_visit_in_a_few_taps(chat, client, admin_db):
    h = auth(chat.key)
    friday, saturday, monday = await open_slots(client, chat.key)
    profile = await client.put(
        "/v1/whatsapp-profile",
        json={
            "website_url": "https://greenfield.example.edu",
            "brochure_url": "https://greenfield.example.edu/brochure.pdf",
            "campus": {
                "name": "Main campus",
                "address": "Kakkanad, Kochi",
                "latitude": 10.0159,
                "longitude": 76.3419,
            },
        },
        headers=h,
    )
    assert profile.status_code == 200, profile.text
    assert (await client.get("/v1/whatsapp-profile", headers=h)).json()["campus"]["name"] == "Main campus"
    bad = await client.put("/v1/whatsapp-profile", json={"brochure_url": "http://x.example"}, headers=h)
    assert bad.status_code == 422

    # The library shows each template as the parent will read it, with this workspace's status.
    library = (await client.get("/v1/whatsapp-library", headers=h)).json()
    by_name = {t["name"]: t for t in library["templates"]}
    assert by_name["call_me_back"]["status"] == "approved" and by_name["admissions_open"]["status"] is None
    assert "Greenfield Academy" in by_name["call_me_back"]["preview"]
    assert [b["action"] for b in by_name["call_me_back"]["buttons"]] == [
        "call_me_back",
        "book_visit",
        "not_interested",
    ]
    assert {f["name"] for f in library["flows"]} == {"visit_booking", "course_enquiry"}
    assert library["flows_enabled"] is False

    # The parent taps "Book a campus visit" on the call-me-back template.
    await chat.template_sent("Ramesh Nair", "call_me_back")
    [times] = await chat.taps("Ramesh Nair", "Book a campus visit")
    assert isinstance(times, ListReply) and times.button == "See times"
    assert [r.id for r in times.rows] == [f"visit_slot:{s}" for s in (friday, saturday, monday)]
    [sent] = await rows(admin_db, chat.workspace_id, Message, Message.kind == "session")
    assert (sent.status, sent.cost_inr, sent.template_name) == ("sent", 0, "reply:book_visit")

    # Saturday has three places: the people buttons offer up to three.
    [people] = await chat.chooses("Ramesh Nair", f"visit_slot:{saturday}")
    assert isinstance(people, ButtonsReply)
    assert [b.title for b in people.buttons] == ["1 person", "2 people", "3 people"]
    [confirmed] = await chat.picks("Ramesh Nair", f"visit_people:{saturday}:2")
    assert (
        "You're booked!" in confirmed.body and "2 people" in confirmed.body and "reminder" in confirmed.body
    )

    [booking] = await rows(admin_db, chat.workspace_id, VisitBooking)
    assert (str(booking.slot_id), booking.visitors, booking.call_attempt_id) == (saturday, 2, None)
    [slot] = await rows(admin_db, chat.workspace_id, VisitSlot, VisitSlot.id == uuid.UUID(saturday))
    assert slot.booked == 2
    [link] = await rows(
        admin_db,
        chat.workspace_id,
        CampaignContact,
        CampaignContact.contact_id == chat.contacts["Ramesh Nair"],
    )
    assert link.status == "done"  # a booked visit ends the calls
    tasks = await rows(admin_db, chat.workspace_id, Task, Task.contact_id == chat.contacts["Ramesh Nair"])
    assert ["Booked a campus visit on WhatsApp" in t.reason for t in tasks] == [True]
    planned = await rows(
        admin_db, chat.workspace_id, JourneyJob, JourneyJob.step["trigger"].astext == "whatsapp_booking"
    )
    # The reminder the day before, and a check on the morning of the visit.
    assert sorted((j.step["template"], j.run_at) for j in planned) == [
        ("visit_reminder", ist(2026, 12, 11, 10, 0)),
        ("visit_today", ist(2026, 12, 12, 7, 0)),
    ]

    # A repeated tap on the same choice changes nothing.
    await chat.picks("Ramesh Nair", f"visit_people:{saturday}:2")
    assert len(await rows(admin_db, chat.workspace_id, VisitBooking)) == 1

    # "Change the time" moves the booking, frees the old places and replans the reminder.
    [moving] = await chat.taps("Ramesh Nair", "Change the time")
    assert isinstance(moving, ListReply) and moving.header == "Change your visit"
    await chat.chooses("Ramesh Nair", f"visit_slot:{monday}")
    [moved] = await chat.picks("Ramesh Nair", f"visit_people:{monday}:1")
    assert "moved" in moved.body
    bookings = {str(b.slot_id): b.status for b in await rows(admin_db, chat.workspace_id, VisitBooking)}
    assert bookings == {saturday: "cancelled", monday: "booked"}
    [slot] = await rows(admin_db, chat.workspace_id, VisitSlot, VisitSlot.id == uuid.UUID(saturday))
    assert slot.booked == 0
    reminders = await rows(
        admin_db,
        chat.workspace_id,
        JourneyJob,
        JourneyJob.step["trigger"].astext == "whatsapp_booking",
        JourneyJob.step["template"].astext == "visit_reminder",
    )
    assert sorted((r.run_at, r.status) for r in reminders) == [
        (ist(2026, 12, 11, 10, 0), "skipped"),
        (ist(2026, 12, 13, 10, 0), "scheduled"),
    ]

    # Directions come as a map pin from the workspace's details.
    [pin] = await chat.taps("Ramesh Nair", "Get directions")
    assert isinstance(pin, PlaceReply) and (pin.latitude, pin.name) == (10.0159, "Main campus")

    # The day before, the reminder goes out with the new time.
    chat.clock.now = ist(2026, 12, 13, 10, 0)
    await chat.runner.run_until_idle()
    [template] = [m for m in chat.sender.sent if m.template == "visit_reminder"]
    assert template.parameters == {
        "contact_name": "Ramesh Nair",
        "institution_name": "Greenfield Academy",
        "visit_time": "Mon 14 Dec, 10:00 AM",
    }
    chat.clock.now = NOW + timedelta(seconds=5)

    # "Cancel the visit" frees the place and offers another time.
    [cancelled] = await chat.taps("Ramesh Nair", "Cancel the visit")
    assert "cancelled" in cancelled.body and [b.id for b in cancelled.buttons] == [
        "book_visit",
        "call_me_back",
    ]
    [slot] = await rows(admin_db, chat.workspace_id, VisitSlot, VisitSlot.id == uuid.UUID(monday))
    assert slot.booked == 0
    [again] = await chat.taps("Ramesh Nair", "Cancel the visit")
    assert "could not find an upcoming visit" in again.body

    # A greeting opens the menu; the brochure comes as a PDF.
    [menu] = await chat.writes("Ramesh Nair", "Hello")
    assert isinstance(menu, ListReply) and menu.body.startswith("Hi Ramesh!")
    document, nudge = await chat.chooses("Ramesh Nair", "brochure")
    assert isinstance(document, DocumentReply) and document.url.endswith("brochure.pdf")
    assert isinstance(nudge, ButtonsReply)

    # A question becomes a counsellor task; the parent is thanked once, not on every message.
    [thanks] = await chat.writes("Ramesh Nair", "What are the hostel fees?")
    assert "A counsellor from Greenfield Academy will reply soon" in thanks.body
    assert await chat.writes("Ramesh Nair", "And the bus routes?") == []
    questions = await rows(admin_db, chat.workspace_id, Task, Task.kind == "reply")
    assert len(questions) == 2

    # Free replies never count towards the three follow-ups a day.
    async with admin_db.tenant(chat.workspace_id) as session:
        contact = await session.get(Contact, chat.contacts["Ramesh Nair"])
        facts = await _send_facts(
            session, contact, "visit_reminder", "en-IN", "test:none", NOW + timedelta(minutes=5)
        )
    ramesh = Message.contact_id == chat.contacts["Ramesh Nair"]
    sessions = await rows(admin_db, chat.workspace_id, Message, ramesh, Message.kind == "session")
    templates = await rows(admin_db, chat.workspace_id, Message, ramesh, Message.kind == "template")
    assert len(sessions) >= 10 and len(templates) == 2  # the call-me-back template and the reminder
    assert facts.messages_last_24h == len(templates)


async def test_flows_book_a_visit_and_send_an_enquiry_to_a_counsellor(
    chat, client, admin_db, app_container, monkeypatch
):
    friday, _, _ = await open_slots(client, chat.key)
    monkeypatch.setattr(app_container.inbox, "_conversation", Conversation(flows=True))
    await chat.template_sent("Leela Menon", "brochure_and_fees")

    [form] = await chat.taps("Leela Menon", "Book a campus visit")
    assert isinstance(form, FlowReply) and (form.flow, form.screen) == ("visit_booking", "BOOK_VISIT")
    assert form.data["institution_name"] == "Greenfield Academy" and len(form.data["slots"]) == 3
    [done] = await chat.finishes(
        "Leela Menon",
        {
            "flow_token": form.token,
            "flow": "visit_booking",
            "slot_id": friday,
            "visitors": "3",
            "student_name": "Arjun",
        },
    )
    assert "You're booked!" in done.body and "3 people" in done.body
    [booking] = await rows(admin_db, chat.workspace_id, VisitBooking)
    assert (str(booking.slot_id), booking.visitors) == (friday, 3)
    [task] = await rows(admin_db, chat.workspace_id, Task, Task.contact_id == chat.contacts["Leela Menon"])
    assert task.reason.endswith("(student: Arjun)")

    [enquiry] = await chat.taps("Leela Menon", "Explore courses")
    assert isinstance(enquiry, FlowReply) and enquiry.flow == "course_enquiry"
    [thanks] = await chat.finishes(
        "Leela Menon",
        {
            "flow": "course_enquiry",
            "course": "Grade 3",
            "qualification": "other",
            "call_time": "evening",
            "question": "Is there a bus?",
        },
    )
    assert "will call you in the evening" in thanks.body
    [question] = await rows(admin_db, chat.workspace_id, Task, Task.kind == "reply")
    assert (
        question.reason
        == "Course enquiry on WhatsApp: Grade 3; now in Other; call in the evening; asks: Is there a bus?"
    )


async def test_replies_respect_the_service_window_opt_outs_and_not_interested(chat, admin_db):
    await chat.template_sent("Joseph Thomas", "call_me_back")
    [thanks] = await chat.taps("Joseph Thomas", "Not interested")
    assert "We won't call you about admissions again" in thanks.body
    [link] = await rows(
        admin_db,
        chat.workspace_id,
        CampaignContact,
        CampaignContact.contact_id == chat.contacts["Joseph Thomas"],
    )
    assert link.status == "done"

    # A reply the worker reaches only after the 24-hour window has closed is not sent.
    chat.clock.now = NOW + timedelta(hours=25)
    assert await chat.taps("Joseph Thomas", "Book a campus visit") == []
    [late] = await rows(
        admin_db, chat.workspace_id, JourneyJob, JourneyJob.step["label"].astext == "book_visit"
    )
    assert (late.status, late.result["skipped"]) == ("skipped", "service_window_closed")
    chat.clock.now = NOW + timedelta(seconds=5)

    # Nor once the number has opted out, even if the reply was already queued.
    await chat.template_sent("Leela Menon", "thank_you")
    # As the application role: row-level security keeps other workspaces' opt-outs out of sight.
    async with chat.container.db.tenant(chat.workspace_id) as session:
        _, created = await block_phone_hash(
            session,
            SYSTEM,
            chat.workspace_id,
            phone_hash=chat.hashed("Leela Menon"),
            masked="******0002",
            source="whatsapp",
            reason="test",
            now=NOW,
        )
    assert created
    assert await chat.taps("Leela Menon", "Explore courses") == []
    [blocked] = await rows(
        admin_db, chat.workspace_id, JourneyJob, JourneyJob.step["label"].astext == "courses"
    )
    assert blocked.result["skipped"] == "opted_out"


async def test_answering_a_message_shows_the_person_blue_ticks(chat):
    await chat.template_sent("Ramesh Nair", "call_me_back")
    menu = await chat.taps("Ramesh Nair", "Menu", "menu")
    assert menu, "the rules answer the tap"
    # Read from the number they wrote to (the platform's), just before the answer went out.
    assert [(r.message_id, r.typing, r.credentials) for r in chat.sender.reads] == [
        (chat.last_in["Ramesh Nair"], False, None)
    ]

    # Turned off, the answer still goes out and their message stays grey.
    chat.runner = build_runner(
        chat.settings.model_copy(update={"whatsapp_read_receipts": False}),
        db=chat.container.db,
        gateway=scripted_gateway()[0],
        whatsapp=chat.sender,
        clock=chat.clock,
    )
    assert await chat.taps("Ramesh Nair", "Menu", "menu")
    assert len(chat.sender.reads) == 1


async def test_a_message_to_the_workspaces_own_number_is_read_from_that_number(chat, client):
    # Numbers are unique across workspaces and the test database keeps them between runs.
    number = f"30{uuid.uuid4().int % 10**10:010d}"
    token = "EAAG-own-" + "r" * 32
    account = {"phone_number_id": number, "waba_id": "2000003", "display_number": "+91 98470 00003"}
    connected = await client.put(
        "/v1/whatsapp-account", json={**account, "access_token": token}, headers=auth(chat.key)
    )
    assert connected.status_code == 200, connected.text

    message_id = f"wamid.in.{uuid.uuid4().hex}"
    body = {"id": message_id, "from": PHONES["Ramesh Nair"], "timestamp": WHEN, "type": "text"}
    raw, headers = signed(delivery(number, messages=[{**body, "text": {"body": "Hi"}}]))
    posted = await client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)
    assert posted.json()["stored"] == 1, posted.text
    await chat.runner.run_until_idle()

    [reply] = chat.sender.replies
    [read] = chat.sender.reads
    assert reply.credentials == read.credentials == WhatsAppCredentials(number, token)
    assert (read.message_id, read.typing) == (message_id, False)
