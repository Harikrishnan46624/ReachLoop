"""The WhatsApp message library, interactive replies and the conversation's reply rules."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import httpx
import pytest
from pydantic import ValidationError

from reachloop.channels.library import VARIABLES, Library, message_library
from reachloop.channels.whatsapp import (
    ButtonsReply,
    DocumentReply,
    FlowReply,
    LinkReply,
    ListReply,
    ListRow,
    PlaceReply,
    ReplyButton,
    SessionMessage,
    TextReply,
    WhatsAppCredentials,
    clip,
    fit,
)
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender, parse_webhook, session_body
from reachloop.db.models import VisitSlot
from reachloop.domain.replies import Ask, Intent, ReplyAction, parse_form, read_reply
from reachloop.services.conversations import (
    WHAT_HAPPENS,
    WhatsAppProfile,
    booked,
    brochure,
    directions,
    how_many,
    menu,
    short_time,
    times_list,
    visit_form,
)
from tests.factories import NOW

SLOT_ID = uuid.UUID("6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b")


# --- The message library -----------------------------------------------------------------------


def test_the_library_loads_and_every_template_fits_whatsapps_limits():
    library = message_library()
    names = {t.name for t in library.templates}
    # The admissions playbook's templates are all in the library.
    assert {"visit_confirmation", "visit_reminder", "brochure_and_fees", "thank_you", "call_me_back"} <= names
    for template in library.templates:
        assert set(template.variables) <= set(VARIABLES)
        assert 1 <= len(template.buttons) <= 10
        assert all(b.payload in WHAT_HAPPENS for b in template.buttons), template.name
        if template.category.value == "marketing":
            # Every promotional message offers a way out.
            assert "stop" in {b.payload for b in template.buttons} or "STOP" in (template.footer or "")


def test_a_template_is_submitted_with_named_variables_and_quick_replies():
    library = message_library()
    payload = library.template("visit_reminder").creation_payload(library.samples)
    assert payload["name"] == "visit_reminder" and payload["language"] == "en"
    assert payload["category"] == "UTILITY" and payload["parameter_format"] == "NAMED"
    header, body, footer, buttons = payload["components"]
    assert header == {"type": "HEADER", "format": "TEXT", "text": "Your visit is tomorrow"}
    assert [p["param_name"] for p in body["example"]["body_text_named_params"]] == [
        "contact_name",
        "institution_name",
        "visit_time",
    ]
    assert footer["type"] == "FOOTER"
    assert [b["text"] for b in buttons["buttons"]] == ["I'll be there", "Change the time", "Cancel the visit"]
    assert {b["type"] for b in buttons["buttons"]} == {"QUICK_REPLY"}


def _library(**template) -> dict:
    base = {
        "name": "sample",
        "category": "utility",
        "language": "en-IN",
        "purpose": "test",
        "body": "Hi {{contact_name}}, see you soon.",
    }
    return {
        "samples": message_library().samples,
        "templates": [{**base, **template}],
    }


@pytest.mark.parametrize(
    ("template", "problem"),
    [
        ({"body": "Hi {{parent_phone}}, hello."}, "unknown variables"),
        ({"body": "{{contact_name}}, welcome to the campus."}, "start or end"),
        ({"header": "Hello {{contact_name}}"}, "one line with no variables"),
        ({"buttons": [{"text": "Go", "payload": "launch_rocket"}]}, "unknown id"),
        ({"buttons": [{"text": "Go", "payload": "menu"}, {"text": "Go", "payload": "menu"}]}, "repeats"),
        ({"buttons": [{"text": "A button text far too long", "payload": "menu"}]}, "25"),
    ],
)
def test_a_template_whatsapp_would_refuse_fails_to_load(template, problem):
    with pytest.raises(ValidationError, match=problem):
        Library.model_validate(_library(**template))


def test_a_button_text_means_one_thing_across_the_library():
    data = _library(buttons=[{"text": "Book now", "payload": "book_visit"}])
    data["templates"].append(
        {**data["templates"][0], "name": "other", "buttons": [{"text": "Book now", "payload": "brochure"}]}
    )
    with pytest.raises(ValidationError, match="two different things"):
        Library.model_validate(data)


def test_each_flow_sends_back_what_the_conversation_reads():
    library = message_library()
    visit = library.flow("visit_booking").completion()
    answers = {"slot_id": str(SLOT_ID), "visitors": "2", "student_name": "Ananya"}
    assert set(visit) == {"flow", *answers}
    assert parse_form({**answers, "flow": visit["flow"]}) == Ask(
        Intent.VISIT_FORM, slot_id=SLOT_ID, visitors=2, answers={"student_name": "Ananya"}
    )
    enquiry = library.flow("course_enquiry")
    assert set(enquiry.completion()) == {"flow", "course", "qualification", "call_time", "question"}
    assert enquiry.label("call_time", "evening") == "Evening" and enquiry.label("course", "BCom") == "BCom"
    assert library.flow("visit_booking").definition["screens"][0]["id"] == "BOOK_VISIT"


# --- Reply rules -----------------------------------------------------------------------------

BUTTONS = message_library().button_payloads


@pytest.mark.parametrize(
    ("kind", "text", "payload", "action", "intent"),
    [
        # A template's quick reply comes back with its text as the payload, or none.
        ("button", "Book a campus visit", "Book a campus visit", ReplyAction.ASK, Intent.BOOK_VISIT),
        ("button", "I'll be there", None, ReplyAction.ASK, Intent.CONFIRM_VISIT),
        ("button", "Talk to a counsellor", None, ReplyAction.CALL_ME_BACK, None),
        ("button", "Stop messages", "Stop messages", ReplyAction.OPT_OUT, None),
        ("button", "Not interested", None, ReplyAction.ASK, Intent.NOT_INTERESTED),
        # Our interactive replies carry their own ids.
        ("interactive", "Sat 12 Dec, 10:00 AM", f"visit_slot:{SLOT_ID}", ReplyAction.ASK, Intent.PICK_SLOT),
        ("interactive", "2 people", f"visit_people:{SLOT_ID}:2", ReplyAction.ASK, Intent.PICK_PEOPLE),
        ("interactive", "Stop messages", "stop", ReplyAction.OPT_OUT, None),
        # Ids are checked, never trusted.
        ("interactive", "2 people", f"visit_people:{SLOT_ID}:99", ReplyAction.FREE_TEXT, None),
        ("interactive", "Pick", "visit_slot:not-a-uuid", ReplyAction.FREE_TEXT, None),
        ("interactive", "Main menu", "menu:extra", ReplyAction.FREE_TEXT, None),
        # A greeting opens the menu; a question still goes to a counsellor.
        ("text", "Hi!", None, ReplyAction.ASK, Intent.MENU),
        ("text", "नमस्ते", None, ReplyAction.ASK, Intent.MENU),
        ("text", "Hi, what are the fees?", None, ReplyAction.FREE_TEXT, None),
        ("text", "Book a campus visit", None, ReplyAction.FREE_TEXT, None),
    ],
)
def test_taps_choices_and_greetings_become_requests(kind, text, payload, action, intent):
    reply = read_reply(kind, text, payload, button_payloads=BUTTONS)
    assert reply.action is action
    assert (reply.ask.intent if reply.ask else None) == intent
    if intent is Intent.PICK_PEOPLE:
        assert (reply.ask.slot_id, reply.ask.visitors) == (SLOT_ID, 2)


def test_a_finished_flow_is_a_request_and_a_broken_one_is_ignored():
    form = {"flow": "course_enquiry", "course": " B.Com   honours ", "call_time": "evening"}
    reply = read_reply("flow", "Sent", None, form=form)
    assert reply.action is ReplyAction.ASK and reply.ask.intent is Intent.ENQUIRY_FORM
    assert reply.ask.answers["course"] == "B.Com honours" and reply.ask.answers["question"] == ""
    broken = {"flow": "visit_booking", "slot_id": "nope", "visitors": "2"}
    assert read_reply("flow", "Sent", None, form=broken).action is ReplyAction.IGNORE
    assert read_reply("flow", "Sent", None, form={"flow": "unknown"}).action is ReplyAction.IGNORE


# --- Session messages ------------------------------------------------------------------------


def test_session_content_keeps_to_whatsapps_limits():
    with pytest.raises(ValidationError):
        ButtonsReply(body="x", buttons=tuple(ReplyButton(id=str(i), title=str(i)) for i in range(4)))
    with pytest.raises(ValidationError):
        ReplyButton(id="a", title="A title that is too long")
    with pytest.raises(ValidationError):
        LinkReply(body="x", button="Open", url="http://insecure.example.com")
    with pytest.raises(ValidationError):
        ListReply(body="x", button="Go", rows=(ListRow(id="a", title="A"), ListRow(id="a", title="B")))
    assert fit("  Greenfield\n  Academy of Arts ", 12) == "Greenfield…"
    assert clip("Line one\n\nLine two", 100) == "Line one\n\nLine two"


def test_each_session_reply_has_its_cloud_api_form():
    buttons = session_body(
        ButtonsReply(
            header="Hi", body="Pick", footer="f", buttons=(ReplyButton(id="menu", title="Main menu"),)
        )
    )
    assert buttons == {
        "type": "interactive",
        "interactive": {
            "type": "button",
            "header": {"type": "text", "text": "Hi"},
            "body": {"text": "Pick"},
            "footer": {"text": "f"},
            "action": {"buttons": [{"type": "reply", "reply": {"id": "menu", "title": "Main menu"}}]},
        },
    }
    listed = session_body(ListReply(body="b", button="See times", rows=(ListRow(id="x", title="Sat"),)))
    assert listed["interactive"]["action"] == {
        "button": "See times",
        "sections": [{"rows": [{"id": "x", "title": "Sat"}]}],
    }
    link = session_body(LinkReply(body="b", button="Open", url="https://example.edu"))
    assert link["interactive"]["action"] == {
        "name": "cta_url",
        "parameters": {"display_text": "Open", "url": "https://example.edu"},
    }
    flow = session_body(
        FlowReply(body="b", button="Start", flow="course_enquiry", screen="ENQUIRY", data={"a": 1}, token="t")
    )
    parameters = flow["interactive"]["action"]["parameters"]
    assert parameters["flow_name"] == "course_enquiry" and parameters["flow_action"] == "navigate"
    assert parameters["flow_action_payload"] == {"screen": "ENQUIRY", "data": {"a": 1}}
    pin = session_body(PlaceReply(latitude=10.0, longitude=76.3, name="Campus"))
    assert pin == {"type": "location", "location": {"latitude": 10.0, "longitude": 76.3, "name": "Campus"}}
    document = session_body(DocumentReply(url="https://example.edu/b.pdf", filename="b.pdf"))
    assert document == {
        "type": "document",
        "document": {"link": "https://example.edu/b.pdf", "filename": "b.pdf"},
    }
    assert session_body(TextReply(body="hello")) == {
        "type": "text",
        "text": {"body": "hello", "preview_url": False},
    }


async def test_a_session_reply_goes_from_the_number_it_is_given_and_is_free():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(request.url), json.loads(request.content)
        return httpx.Response(200, json={"messages": [{"id": "wamid.R1"}]})

    sender = CloudApiWhatsAppSender(
        WhatsAppCredentials("1065550001", "EAAG-platform"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    reply = SessionMessage("+919810000001", TextReply(body="Hi"), "wa-reply:wamid.IN:0")
    receipt = await sender.send_session(reply)
    assert (receipt.provider_message_id, receipt.cost_inr) == ("wamid.R1", 0)
    assert seen["url"].endswith("/1065550001/messages")
    assert seen["body"]["to"] == "919810000001" and seen["body"]["text"] == {
        "body": "Hi",
        "preview_url": False,
    }
    own = WhatsAppCredentials("2065550002", "EAAG-own")
    await sender.send_session(SessionMessage("+919810000001", TextReply(body="Hi"), "k", credentials=own))
    assert seen["url"].endswith("/2065550002/messages")


async def test_templates_and_flows_are_submitted_and_refusals_reported():
    asked: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path.endswith("/flows"):
            return httpx.Response(200, json={"id": "771", "success": True, "validation_errors": []})
        if json.loads(request.content)["name"] == "thank_you":
            return httpx.Response(400, json={"error": {"message": "x", "error_user_msg": "Name taken"}})
        return httpx.Response(200, json={"id": "881", "status": "PENDING", "category": "UTILITY"})

    sender = CloudApiWhatsAppSender(
        WhatsAppCredentials("1065550001", "EAAG-platform"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    library = message_library()
    ok = await sender.create_template(
        "2000001", library.template("visit_reminder").creation_payload(library.samples)
    )
    assert (ok.ok, ok.provider_id, ok.status) == (True, "881", "PENDING")
    refused = await sender.create_template(
        "2000001", library.template("thank_you").creation_payload(library.samples)
    )
    assert (refused.ok, refused.error) == (False, "Name taken")
    flow = library.flow("visit_booking")
    published = await sender.create_flow("2000001", flow.name, [flow.category], flow.definition)
    assert (published.ok, published.provider_id) == (True, "771")
    sent = json.loads(asked[-1].content)
    assert sent["publish"] is True and json.loads(sent["flow_json"])["version"] == "7.1"
    assert asked[0].url.path == "/v23.0/2000001/message_templates"


def test_list_choices_and_finished_flows_are_parsed_from_webhooks():
    def message(**fields):
        return {"id": "wamid.X", "from": "919810000001", "timestamp": "1765170000", **fields}

    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "1065550001"},
                            "messages": [
                                message(
                                    type="interactive",
                                    interactive={
                                        "type": "list_reply",
                                        "list_reply": {"id": f"visit_slot:{SLOT_ID}", "title": "Sat 12 Dec"},
                                    },
                                    context={"id": "wamid.LIST"},
                                ),
                                message(
                                    type="interactive",
                                    interactive={
                                        "type": "nfm_reply",
                                        "nfm_reply": {
                                            "name": "flow",
                                            "body": "Sent",
                                            "response_json": json.dumps(
                                                {"flow_token": "t", "flow": "visit_booking", "visitors": "3"}
                                            ),
                                        },
                                    },
                                ),
                                message(
                                    type="interactive",
                                    interactive={
                                        "type": "nfm_reply",
                                        "nfm_reply": {"response_json": "{broken"},
                                    },
                                ),
                            ],
                        },
                    }
                ]
            }
        ]
    }
    listed, form, broken = parse_webhook(payload)
    assert (listed.kind, listed.payload, listed.context_message_id) == (
        "interactive",
        f"visit_slot:{SLOT_ID}",
        "wamid.LIST",
    )
    assert form.kind == "flow" and form.form["visitors"] == "3" and form.text == "Sent"
    assert broken.kind == "flow" and broken.form == {}


# --- What the conversation says ----------------------------------------------------------------


def _slot(**changes) -> VisitSlot:
    values = {
        "id": SLOT_ID,
        "label": "Campus tour",
        "starts_at": NOW + timedelta(days=4),
        "ends_at": NOW + timedelta(days=4, hours=1),
        "capacity": 10,
        "booked": 8,
        **changes,
    }
    return VisitSlot(**values)


def test_the_people_choice_offers_only_what_fits():
    assert [b.title for b in how_many(_slot(booked=8)).buttons] == ["1 person", "2 people"]
    assert [b.id for b in how_many(_slot(booked=0)).buttons][-1] == f"visit_people:{SLOT_ID}:3"


def test_menus_lists_and_confirmations_read_well():
    with_visit = menu("Ramesh Nair", "Greenfield Academy", has_visit=True)
    assert with_visit.body.startswith("Hi Ramesh!") and with_visit.header == "Greenfield Academy"
    assert "my_visit" in {r.id for r in with_visit.rows}
    assert "my_visit" not in {r.id for r in menu(None, "Greenfield", has_visit=False).rows}

    times = times_list("Greenfield Academy", [_slot()], current=None)
    [row] = times.rows
    assert row.id == f"visit_slot:{SLOT_ID}" and row.title == short_time(_slot().starts_at)
    assert row.description == "Campus tour · 2 places left" and len(row.title) <= 24
    moving = times_list("Greenfield Academy", [_slot()], current=NOW + timedelta(days=1))
    assert moving.header == "Change your visit" and "Pick a new time" in moving.body

    done = booked("Greenfield Academy", _slot(), 2, moved=False, reminder=True)
    assert "You're booked!" in done.body and "👥 2 people" in done.body and "reminder" in done.body
    assert [b.id for b in done.buttons] == ["directions", "visit_reschedule", "visit_cancel"]

    form = visit_form("Greenfield Academy", [_slot()], "visit:wamid.IN")
    assert form.data["slots"] == [
        {
            "id": str(SLOT_ID),
            "title": short_time(_slot().starts_at),
            "description": "Campus tour · 2 places left",
        }
    ]


def test_directions_and_the_brochure_use_the_workspaces_details_when_set():
    nothing = WhatsAppProfile()
    assert directions("Greenfield", nothing) == [] and brochure("Greenfield", nothing) == []
    profile = WhatsAppProfile.model_validate(
        {
            "website_url": "https://greenfield.example.edu",
            "brochure_url": "https://greenfield.example.edu/brochure.pdf",
            "campus": {
                "name": "Main campus",
                "address": "Kakkanad, Kochi",
                "latitude": 10.0159,
                "longitude": 76.3419,
            },
        }
    )
    [pin] = directions("Greenfield", profile)
    assert isinstance(pin, PlaceReply) and pin.name == "Main campus"
    document, follow_up = brochure("Greenfield", profile)
    assert isinstance(document, DocumentReply) and document.filename == "Greenfield brochure.pdf"
    assert isinstance(follow_up, ButtonsReply)
    website_only = WhatsAppProfile(website_url="https://greenfield.example.edu")
    [link] = brochure("Greenfield", website_only)
    assert isinstance(link, LinkReply)
    address_only = WhatsAppProfile.model_validate({"campus": {"address": "Kakkanad, Kochi"}})
    [text] = directions("Greenfield", address_only)
    assert isinstance(text, TextReply) and "Kakkanad" in text.body
    with pytest.raises(ValidationError):
        WhatsAppProfile(brochure_url="ftp://greenfield.example.edu/b.pdf")
