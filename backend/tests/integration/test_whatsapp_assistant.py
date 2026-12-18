"""The WhatsApp assistant end to end: typed messages answered by the model inside rules, one memory
across chats and calls, and the conversation carried on from it.

Webhooks go in over HTTP, signed as Meta signs them; the journey worker runs the assistant's turns
against a scripted model and sends through the recording sender. The clock is Tue 8 Dec 2026,
11:00 IST, inside the calling window.
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import select, update

from reachloop.channels.whatsapp import ButtonsReply, DocumentReply, ListReply, TextReply
from reachloop.db.models import (
    CampaignContact,
    ConsentRecord,
    ContactMemory,
    JourneyJob,
    OptOut,
    Task,
    UsageRecord,
)
from reachloop.services.assistant import _pending_messages
from reachloop.services.contact_memory import call_memory_text
from reachloop.worker import build_runner
from tests.factories import NOW, answer, ist, outage, scripted_gateway
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import PLATFORM_NUMBER, delivery, signed
from tests.integration.test_post_call_loop import connected, dial, ready_campaign, report
from tests.integration.test_whatsapp_conversations import PHONES, Chat, open_slots

pytestmark = pytest.mark.integration

RAMESH = "Ramesh Nair"


def memory(**changes) -> dict:
    return {
        "summary": "Ramesh, parent of Ananya (Grade 6). Asked about hostel fees; wants a call in the evening.",
        "facts": [
            {"name": "student", "value": "Ananya, Grade 6"},
            {"name": "best time to call", "value": "after 18:00"},
        ],
        "asked_about": ["hostel fees"],
        "open_items": [{"item": "Call after 18:00 about hostel fees", "owner": "call"}],
        "next_step": "Call this evening, then offer a campus visit.",
        **changes,
    }


def said(reply: str, action: str = "none", **changes) -> dict:
    """What the scripted model answers."""
    return {
        "reply": reply,
        "language": "en-IN",
        "action": action,
        "call_at": None,
        "handoff_reason": None,
        "memory": memory(),
        "confidence": 0.9,
        **changes,
    }


class Assisted(Chat):
    """A chat whose typed messages go to the assistant, answered by a scripted model. Messages are
    typed without quoting ours, as people mostly write."""

    def model(self, *replies):
        gateway, self.provider = scripted_gateway(*replies)
        self.runner = build_runner(
            self.settings.model_copy(update={"whatsapp_assistant": True, "assistant_debounce_seconds": 0}),
            db=self.container.db,
            gateway=gateway,
            whatsapp=self.sender,
            clock=self.clock,
        )
        return self.provider

    def prompt(self, index: int = -1) -> str:
        return "\n".join(m.content for m in self.provider.requests[index][1])

    async def post(self, name: str, text: str, *, everywhere: bool = False) -> str:
        """A typed message in, with no worker run: for bursts. STOP reaches `everywhere` the person
        has had messages from, other tests' workspaces included. Returns the message's id."""
        body = {
            "id": f"wamid.in.{uuid.uuid4().hex}",
            "from": PHONES[name],
            "timestamp": str(int(NOW.timestamp())),
            "type": "text",
            "text": {"body": text},
        }
        raw, headers = signed(delivery(PLATFORM_NUMBER, messages=[body]))
        posted = await self.client.post("/v1/webhooks/whatsapp", content=raw, headers=headers)
        stored = posted.json()["stored"]
        assert stored >= 1 if everywhere else stored == 1, posted.text
        return body["id"]

    async def conversation(self, name: str) -> dict:
        got = await self.client.get(
            f"/v1/contacts/{self.contacts[name]}/conversation", headers=auth(self.key)
        )
        assert got.status_code == 200, got.text
        return got.json()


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
    monkeypatch.setattr(app_container.inbox, "assistant", True)
    monkeypatch.setattr(app_container.inbox, "_assistant_delay", timedelta(0))
    talk = Assisted(client, admin_db, app_container, settings, workspace_id, contacts)
    talk.key, talk.campaign_id = key, campaign_id
    await talk.template_sent(RAMESH, "call_me_back")  # routes their replies to this workspace
    yield talk
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == workspace_id, JourneyJob.status.in_(("scheduled", "running")))
            .values(status="skipped")
        )


async def rows(chat: Chat, model, *where):
    # The admin role owns the tables, so row-level security does not confine it: filter explicitly.
    async with chat.admin_db.tenant(chat.workspace_id) as session:
        return list(
            await session.scalars(select(model).where(model.workspace_id == chat.workspace_id, *where))
        )


# --- Chatting --------------------------------------------------------------------------------


async def test_a_typed_question_gets_a_grounded_answer_and_an_action(chat, client):
    await open_slots(client, chat.key)
    chat.model(
        said(
            "Thanks for asking! Hostel fees are 95,000 a year. Would you like to see the campus?",
            "offer_visit_times",
        )
    )
    replies = await chat.writes(RAMESH, "Hi, what are the hostel fees? My daughter is in Grade 6")

    text, times = replies
    # 95,000 is in no source, so that sentence was replaced before it went out.
    assert isinstance(text, TextReply)
    assert text.body == (
        "Thanks for asking! A counsellor will confirm the exact figure for you. Would you like to see the campus?"
    )
    assert isinstance(times, ListReply) and times.header == "Book a campus visit"

    prompt = chat.prompt()
    assert "what are the hostel fees" in prompt and "9810000001" not in prompt
    assert "(nothing yet: this is the first conversation)" in prompt

    conversation = await chat.conversation(RAMESH)
    assert conversation["memory"]["summary"].startswith("Ramesh, parent of Ananya")
    assert conversation["whatsapp_window_open"] is True and conversation["memory_version"] == 1
    said_by = [(t["channel"], t["speaker"], t["kind"]) for t in conversation["turns"]]
    assert said_by[-2:] == [("whatsapp", "person", "text"), ("whatsapp", "assistant", "reply")]
    assert "[list:" in conversation["turns"][-1]["text"]

    # The assistant answered, so no counsellor task; its tokens are costed on the journey.
    assert await rows(chat, Task) == []
    [usage] = await rows(chat, UsageRecord, UsageRecord.kind == "llm:whatsapp_assistant")
    assert usage.contact_id == chat.contacts[RAMESH] and usage.journey_job_id is not None


async def test_an_unsourced_figure_is_rewritten_before_anything_is_replaced(chat):
    provider = chat.model(
        said("Hostel fees are 95,000 a year. Shall I send the brochure?"),
        said("A counsellor will confirm the hostel fee for you.", "handoff", handoff_reason="Hostel fee"),
    )
    [text] = await chat.writes(RAMESH, "What are the hostel fees?")
    # The model was told which figure had no source, and its rewrite went out as written.
    assert text.body == "A counsellor will confirm the hostel fee for you."
    assert len(provider.requests) == 2
    assert "states 95,000, which no source gives" in provider.requests[1][1][-1].content


async def test_call_me_after_six_books_the_call_and_the_next_turn_remembers(chat):
    chat.model(
        said(
            "Hostel details are with our counsellors; I can arrange a call.",
            "handoff",
            handoff_reason="Hostel fee question",
        ),
        said(
            "Sure, we will call you.",
            "schedule_call",
            call_at="2026-12-08 18:00",
        ),
    )
    await chat.writes(RAMESH, "What are the hostel fees?")
    [task] = await rows(chat, Task)
    assert task.reason.startswith("WhatsApp: Hostel fee question. Last message: What are the hostel fees?")

    replies = await chat.writes(RAMESH, "mujhe call karo after 6")
    assert [r.body for r in replies] == [
        "Sure, we will call you.",
        # Fixed text with the time actually booked; no run is calling, so a counsellor makes it.
        "Done! 📞 A counsellor from Greenfield Academy will call you on Tuesday 8 December, 6:00 PM.",
    ]
    # The second turn saw the first: the notes, and both messages in order.
    prompt = chat.prompt()
    assert "Summary: Ramesh, parent of Ananya" in prompt
    assert prompt.index("What are the hostel fees?") < prompt.index("mujhe call karo after 6")

    [link] = await rows(chat, CampaignContact, CampaignContact.contact_id == chat.contacts[RAMESH])
    assert (link.status, link.callback_at) == ("pending", ist(2026, 12, 8, 18, 0))
    [consent] = await rows(chat, ConsentRecord, ConsentRecord.proof_ref.startswith("whatsapp_message:"))
    assert (consent.contact_id, consent.channel, consent.source) == (
        chat.contacts[RAMESH],
        "voice",
        "Asked for a call on WhatsApp",
    )
    assert consent.expires_at == consent.captured_at + timedelta(days=7)
    tasks = sorted(t.reason for t in await rows(chat, Task))
    assert tasks[0].startswith("Asked on WhatsApp to be called on Tue 8 Dec, 6:00 PM; calling is not running")

    # The voice agent's context carries on from all of it.
    async with chat.admin_db.tenant(chat.workspace_id) as session:
        cipher = await chat.container.keyring.cipher(session, chat.workspace_id)
        block = await call_memory_text(
            session, cipher, chat.contacts[RAMESH], uuid.UUID(chat.campaign_id), now=NOW + timedelta(hours=6)
        )
    assert "Asked about: hostel fees" in block
    assert "A call to this person is scheduled for Tuesday 8 December, 6:00 PM." in block
    assert "WhatsApp, person: mujhe call karo after 6" in block


async def test_a_time_outside_calling_hours_moves_to_the_first_allowed_one(chat):
    chat.model(said("Of course.", "schedule_call", call_at="2026-12-08 20:30"))
    [_, confirmation] = await chat.writes(RAMESH, "call me at 8:30 tonight")
    assert confirmation.body == (
        "Done! 📞 A counsellor from Greenfield Academy will call you on Wednesday 9 December, 10:00 AM."
        "\n\nWe call Mon to Sat, 10:00 to 19:00, so that is the earliest time we can."
    )


async def test_a_burst_of_messages_gets_one_answer(chat):
    provider = chat.model(said("Happy to help with both!"))
    await chat.post(RAMESH, "Hello")
    await chat.post(RAMESH, "Is there a school bus?")
    await chat.post(RAMESH, "And hostel?")
    await chat.runner.run_until_idle()

    # "Hello" is a greeting: the rules answer it with the menu. The two questions get one answer.
    assert len(provider.requests) == 1
    [menu, answered] = [r.content.body for r in chat.sender.replies]
    assert menu.startswith("Hi Ramesh!") and answered == "Happy to help with both!"
    assert "Is there a school bus?" in chat.prompt() and "And hostel?" in chat.prompt()
    jobs = await rows(chat, JourneyJob, JourneyJob.kind == "assistant_turn")
    assert sorted(j.status for j in jobs) == ["done", "skipped"]


async def test_the_person_sees_typing_then_blue_ticks_on_their_newest_message(chat):
    chat.model(said("Yes, we have a hostel for girls."))
    await chat.post(RAMESH, "Is there a hostel?")
    newest = await chat.post(RAMESH, "For girls?")
    await chat.runner.run_until_idle()

    assert [r.content.body for r in chat.sender.replies] == ["Yes, we have a hostel for girls."]
    # "typing..." as the turn starts, then read as the answer goes out: both on the newest message,
    # which marks the earlier one read too. The superseded turn sends nothing.
    assert [(r.message_id, r.typing) for r in chat.sender.reads] == [(newest, True), (newest, False)]


# --- Rules around the model ------------------------------------------------------------------


async def test_stop_never_reaches_the_model(chat):
    provider = chat.model()
    await chat.post(RAMESH, "STOP", everywhere=True)
    await chat.runner.run_until_idle()
    assert provider.requests == []
    assert len(await rows(chat, OptOut)) == 1
    assert await rows(chat, JourneyJob, JourneyJob.kind == "assistant_turn") == []


async def test_a_request_to_stop_in_a_sentence_is_confirmed_by_the_person(chat):
    chat.model(said("I understand.", "confirm_stop"))
    [_, confirm] = await chat.writes(RAMESH, "please stop sending me these messages")
    assert isinstance(confirm, ButtonsReply)
    assert [b.id for b in confirm.buttons] == ["stop", "menu"]
    assert await rows(chat, OptOut) == []  # nothing stops until they tap "Yes, stop all"


async def test_a_model_outage_falls_back_to_a_counsellor(chat):
    provider = chat.model(*[outage()] * 8)
    replies = await chat.writes(RAMESH, "Do you have a hostel for girls?")
    assert replies == []  # first attempt failed; the turn waits and tries again
    chat.clock.now += timedelta(seconds=20)
    await chat.runner.run_until_idle()

    assert len(provider.requests) == 8
    [ack] = [r.content for r in chat.sender.replies]
    assert isinstance(ack, ButtonsReply) and ack.body.startswith("Thanks for your message!")
    [task] = await rows(chat, Task)
    assert task.reason == "WhatsApp reply from ******0001: Do you have a hostel for girls?"
    [job] = await rows(chat, JourneyJob, JourneyJob.kind == "assistant_turn")
    assert (job.status, job.result["answer"]) == ("done", "fallback")


async def test_an_answer_that_breaks_the_rules_is_sent_back_once(chat):
    provider = chat.model(
        said("Sure.", "schedule_call", call_at="2026-12-07 18:00"),
        said("Sure.", "schedule_call", call_at="2026-12-09 18:00"),
    )
    [_, confirmation] = await chat.writes(RAMESH, "call me tomorrow after 6")
    assert "Wednesday 9 December, 6:00 PM" in confirmation.body
    repair = provider.requests[1][1][-1].content
    assert "call_at: 2026-12-07 18:00 is in the past" in repair


async def test_a_counsellor_can_pause_the_assistant(chat, client):
    provider = chat.model(said("Welcome back!"))
    paused = await client.put(
        f"/v1/contacts/{chat.contacts[RAMESH]}/assistant", json={"paused": True}, headers=auth(chat.key)
    )
    assert paused.status_code == 200 and paused.json()["assistant_paused"] is True
    assert await chat.writes(RAMESH, "Is the counsellor there?") == []
    assert provider.requests == []
    [task] = await rows(chat, Task)
    assert task.reason.endswith("Is the counsellor there?")

    await client.put(
        f"/v1/contacts/{chat.contacts[RAMESH]}/assistant", json={"paused": False}, headers=auth(chat.key)
    )
    assert [r.body for r in await chat.writes(RAMESH, "Hello again, any news?")] == ["Welcome back!"]


async def test_the_conversation_is_only_for_staff_who_may_read_it(chat, client, new_workspace):
    _, other_key = await new_workspace(name="Another school")
    hidden = await client.get(f"/v1/contacts/{chat.contacts[RAMESH]}/conversation", headers=auth(other_key))
    assert hidden.status_code == 404


# --- Calls -----------------------------------------------------------------------------------


async def test_after_a_call_whatsapp_sends_what_was_promised(chat, client):
    profile = await client.put(
        "/v1/whatsapp-profile",
        json={"brochure_url": "https://greenfield.example.edu/brochure.pdf"},
        headers=auth(chat.key),
    )
    assert profile.status_code == 200, profile.text
    chat.model(
        said("Happy to help! We will call you shortly."),
        answer(),  # the call analyser: a hot lead with a booked visit
        said(
            "Thank you for the call! Here is the brochure we promised.",
            "send_brochure",
            memory=memory(open_items=[], next_step="Campus visit on Saturday at 10:30."),
        ),
    )
    await chat.writes(RAMESH, "Please call me, I have questions about fees")
    before = len(chat.sender.replies)

    attempt_id = await dial(chat.container, chat.workspace_id, chat.campaign_id, chat.contacts[RAMESH], NOW)
    await report(chat.container, chat.workspace_id, attempt_id, connected(attempt_id), chat.clock.now)
    await chat.runner.run_until_idle()

    contents = [r.content for r in chat.sender.replies[before:]]
    assert contents[0] == TextReply(body="Thank you for the call! Here is the brochure we promised.")
    assert isinstance(contents[1], DocumentReply)
    # The assistant answers at once; it was told the confirmation template is still to come.
    assert chat.sender.sent == []
    call_prompt = chat.prompt()
    assert "A phone call with the person just ended." in call_prompt
    assert "Outcome: lead (hot)" in call_prompt
    assert "Follow-up messages from the playbook: visit_confirmation (" in call_prompt
    assert "; visit_reminder (Reminder the day before the visit, planned)" in call_prompt

    # Five minutes after the call the confirmation goes out: free, as Ramesh's window is open.
    chat.clock.now += timedelta(minutes=10)
    sent_before = len(chat.sender.replies)
    await chat.runner.run_until_idle()
    assert chat.sender.sent == []
    [confirmation] = [r.content for r in chat.sender.replies[sent_before:]]
    assert confirmation.header == "Campus visit confirmed"

    conversation = await chat.conversation(RAMESH)
    kinds = [(t["channel"], t["kind"]) for t in conversation["turns"]]
    assert ("call", "call") in kinds and ("whatsapp", "template") in kinds
    call_turn = next(t for t in conversation["turns"] if t["channel"] == "call")
    assert call_turn["text"].startswith("Outcome: lead (hot). Father asked about grade 6 fees")
    assert conversation["memory"]["next_step"] == "Campus visit on Saturday at 10:30."


async def test_after_a_call_nothing_is_sent_outside_the_service_window(chat):
    chat.model(answer(), said("Here is the brochure.", "send_brochure"))
    # Ramesh never wrote to us: the window is closed, so only the notes change.
    attempt_id = await dial(chat.container, chat.workspace_id, chat.campaign_id, chat.contacts[RAMESH], NOW)
    await report(chat.container, chat.workspace_id, attempt_id, connected(attempt_id), chat.clock.now)
    await chat.runner.run_until_idle()

    assert chat.sender.replies == []
    [job] = await rows(chat, JourneyJob, JourneyJob.kind == "assistant_turn")
    assert (job.status, job.result["sent"]) == ("done", False)
    [row] = await rows(chat, ContactMemory)
    assert row.version == 1 and row.last_inbound_at is None
    assert "leave reply empty" in chat.prompt()
    assert json.loads(json.dumps(job.result))["answer"] == "send_brochure"


# --- A counsellor answers from the console ---------------------------------------------------

FEE_SHEET = {"name": "Fee structure 2027", "url": "https://greenfield.example.edu/fees-2027.pdf"}


async def test_a_counsellor_answers_what_the_assistant_could_not_and_both_agents_remember(chat, client):
    profile = await client.put(
        "/v1/whatsapp-profile",
        json={"brochure_url": "https://greenfield.example.edu/brochure.pdf", "documents": [FEE_SHEET]},
        headers=auth(chat.key),
    )
    assert profile.status_code == 200, profile.text
    chat.model(
        said("Let me ask a counsellor about that.", "handoff", handoff_reason="Sibling fee concession"),
        said("You're welcome! Anything else I can help with?"),
    )
    await chat.writes(RAMESH, "Is there a sibling discount on fees?")
    [task] = await rows(chat, Task)
    assert task.status == "open"

    ref = str(uuid.uuid4())
    sent = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={
            "text": "Yes: 10% off tuition for the second child. Details are in the fee sheet.",
            "document": f"doc:{FEE_SHEET['name']}",
            "client_ref": ref,
            "done_tasks": True,
        },
        headers=auth(chat.key),
    )
    assert sent.status_code == 200, sent.text
    before = len(chat.sender.replies)
    await chat.runner.run_until_idle()

    # One document, the short text as its caption, from the number Ramesh wrote to.
    [document] = [r.content for r in chat.sender.replies[before:]]
    assert isinstance(document, DocumentReply)
    assert (document.url, document.filename) == (FEE_SHEET["url"], "Fee structure 2027.pdf")
    assert document.caption.startswith("Yes: 10% off tuition")
    [task] = await rows(chat, Task)
    assert task.status == "done" and task.completed_by is not None

    conversation = await chat.conversation(RAMESH)
    [mine] = [t for t in conversation["turns"] if t["speaker"] == "counsellor"]
    assert (mine["kind"], mine["message_status"]) == ("document", "sent")
    assert [(d["name"], d["by"]) for d in conversation["documents_sent"]] == [
        ("Fee structure 2027.pdf", "counsellor")
    ]

    # Clicking Send twice sends it once.
    again = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={"text": "Yes: 10% off", "client_ref": ref},
        headers=auth(chat.key),
    )
    assert again.status_code == 200
    await chat.runner.run_until_idle()
    assert len(chat.sender.replies) == before + 1

    # The assistant's next turn sees what the counsellor said and sent.
    await chat.writes(RAMESH, "Thank you!")
    prompt = chat.prompt()
    assert "WhatsApp, counsellor: [document: Fee structure 2027.pdf] Yes: 10% off tuition" in prompt
    assert "Already sent to them on WhatsApp: Fee structure 2027.pdf (" in prompt
    assert ", by a counsellor). Send one again only if they ask for it." in prompt

    # And so does the voice agent's next call.
    async with chat.admin_db.tenant(chat.workspace_id) as session:
        cipher = await chat.container.keyring.cipher(session, chat.workspace_id)
        block = await call_memory_text(
            session, cipher, chat.contacts[RAMESH], uuid.UUID(chat.campaign_id), now=NOW + timedelta(hours=2)
        )
    assert "Already sent to them on WhatsApp: Fee structure 2027.pdf" in block


async def test_a_counsellor_message_answers_pending_messages_so_the_assistant_does_not(chat, client):
    provider = chat.model()
    await client.put(
        f"/v1/contacts/{chat.contacts[RAMESH]}/assistant", json={"paused": True}, headers=auth(chat.key)
    )
    await chat.writes(RAMESH, "Can I bring my son's report card to the visit?")
    assert chat.sender.reads == []  # paused: grey until a counsellor answers
    await client.put(
        f"/v1/contacts/{chat.contacts[RAMESH]}/assistant", json={"paused": False}, headers=auth(chat.key)
    )
    sent = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={"text": "Yes, please bring it along.", "client_ref": str(uuid.uuid4())},
        headers=auth(chat.key),
    )
    assert sent.status_code == 200, sent.text
    await chat.runner.run_until_idle()
    assert [r.content.body for r in chat.sender.replies] == ["Yes, please bring it along."]
    assert [(r.message_id, r.typing) for r in chat.sender.reads] == [(chat.last_in[RAMESH], False)]
    assert provider.requests == []
    async with chat.admin_db.tenant(chat.workspace_id) as session:
        assert await _pending_messages(session, chat.contacts[RAMESH], NOW + timedelta(minutes=1)) == []


async def test_a_counsellor_cannot_message_outside_the_window_or_send_an_unknown_document(
    chat, client, monkeypatch
):
    chat.model(said("Hello!"))
    await chat.writes(RAMESH, "Hi, is admission open?")
    unknown = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={"document": "doc:Hostel guide", "client_ref": str(uuid.uuid4())},
        headers=auth(chat.key),
    )
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "unknown_document", unknown.text
    empty = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={"text": "   ", "client_ref": str(uuid.uuid4())},
        headers=auth(chat.key),
    )
    assert empty.status_code == 422

    monkeypatch.setattr(chat.container, "clock", lambda: NOW + timedelta(hours=25))
    closed = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={"text": "Yes, it is.", "client_ref": str(uuid.uuid4())},
        headers=auth(chat.key),
    )
    assert closed.status_code == 409 and closed.json()["error"]["code"] == "window_closed", closed.text


async def test_only_staff_who_work_tasks_may_message(chat, client, new_workspace):
    _, other_key = await new_workspace(name="Another school")
    hidden = await client.post(
        f"/v1/contacts/{chat.contacts[RAMESH]}/whatsapp",
        json={"text": "Hello", "client_ref": str(uuid.uuid4())},
        headers=auth(other_key),
    )
    assert hidden.status_code == 404
