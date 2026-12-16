"""A counsellor's WhatsApp message: what goes out, and what the agents are told was sent."""

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from reachloop.channels.whatsapp import DocumentReply, TextReply
from reachloop.domain.compliance.rules import IST
from reachloop.domain.memory import OnRecord, SentDocument, render_on_record
from reachloop.services.contact_memory import _DOCUMENT_LINE, contents_kind
from reachloop.services.conversations import SharedDocument, WhatsAppProfile
from reachloop.services.counsellor_messages import library, message_contents

FEES = ("Fee structure.pdf", "https://school.example.edu/fees.pdf")


def test_a_short_text_rides_as_the_documents_caption():
    assert message_contents("Here are the fees.", FEES) == [
        DocumentReply(url=FEES[1], filename=FEES[0], caption="Here are the fees.")
    ]


def test_a_long_text_goes_first_and_the_document_after_it():
    text = "x" * 1500
    first, second = message_contents(text, FEES)
    assert first == TextReply(body=text) and second == DocumentReply(url=FEES[1], filename=FEES[0])


def test_text_alone_and_nothing_at_all():
    assert message_contents("  Hello  ", None) == [TextReply(body="Hello")]
    assert message_contents("   ", None) == []
    assert message_contents(None, FEES) == [DocumentReply(url=FEES[1], filename=FEES[0])]


def test_the_library_holds_the_brochure_and_the_named_documents():
    profile = WhatsAppProfile(
        brochure_url="https://school.example.edu/brochure.pdf",
        documents=(SharedDocument(name="Hostel guide", url="https://school.example.edu/hostel.pdf"),),
    )
    assert library(profile, "Greenfield Academy") == {
        "brochure": ("Greenfield Academy brochure.pdf", "https://school.example.edu/brochure.pdf"),
        "doc:Hostel guide": ("Hostel guide.pdf", "https://school.example.edu/hostel.pdf"),
    }
    assert library(WhatsAppProfile(), "Greenfield Academy") == {}


def test_document_names_are_distinct_and_links_are_https():
    doc = {"name": "Fees", "url": "https://school.example.edu/a.pdf"}
    with pytest.raises(ValidationError):
        WhatsAppProfile.model_validate({"documents": [doc, {**doc, "name": "fees"}]})
    with pytest.raises(ValidationError):
        WhatsAppProfile.model_validate(
            {"documents": [{"name": "Fees", "url": "http://school.example.edu/a.pdf"}]}
        )
    assert SharedDocument(name="Form.PDF", url=doc["url"]).filename == "Form.PDF"


def test_a_reply_with_a_document_is_kept_on_record():
    assert contents_kind([TextReply(body="Hi"), DocumentReply(url=FEES[1], filename=FEES[0])]) == "document"
    assert contents_kind([TextReply(body="Hi")]) == "reply"
    text = "Sure!\n[document: Fee structure.pdf] Here you go\n[document: Hostel guide.pdf]"
    assert [m["name"] for m in _DOCUMENT_LINE.finditer(text)] == ["Fee structure.pdf", "Hostel guide.pdf"]


def test_documents_sent_are_named_on_record():
    at = datetime(2026, 12, 16, 14, 5, tzinfo=IST)
    record = OnRecord(
        documents_sent=(
            SentDocument(at=at, name="Greenfield Academy brochure.pdf", by="assistant"),
            SentDocument(at=at, name="Fee structure.pdf", by="counsellor"),
        )
    )
    assert (
        "- Already sent to them on WhatsApp: Greenfield Academy brochure.pdf (Wed 16 Dec 14:05, by us); "
        "Fee structure.pdf (Wed 16 Dec 14:05, by a counsellor). Send one again only if they ask for it."
    ) in render_on_record(record)
    assert "Already sent" not in render_on_record(OnRecord())
