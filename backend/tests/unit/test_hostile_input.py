"""Input from outside (webhooks, tokens, uploads, models) must never crash the service."""

from __future__ import annotations

import hashlib
import hmac
import io
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from reachloop.agent.contract import CallResult, ToolRequest
from reachloop.channels.sarvam_voice import SarvamCallResult, inbound_numbers
from reachloop.channels.whatsapp_cloud import parse_webhook, valid_signature
from reachloop.domain.imports.reader import ImportFileError, read_sheet
from reachloop.knowledge.parsing import parse_document
from reachloop.llm.types import ChatMessage, JsonSchemaFormat
from reachloop.security.agent_tokens import InvalidAgentToken, verify_agent_token
from tests.factories import scripted_gateway


def delivery(**value) -> dict:
    return {"entry": [{"changes": [{"field": "messages", "value": value}]}]}


def message(**changes) -> dict:
    return {"id": "m1", "from": "919810000001", "timestamp": "1796707200", "type": "text", **changes}


@pytest.mark.parametrize(
    "payload",
    [
        {"entry": {"a": 1}},
        {"entry": [1, "x", None]},
        {"entry": [{"changes": "x"}]},
        {"entry": [{"changes": [7]}]},
        delivery(messages=["x", 3], statuses=["y"]),
        delivery(metadata="x", messages=5),
        {"entry": [{"changes": [{"field": "messages", "value": "x"}]}]},
    ],
)
def test_a_wrongly_shaped_webhook_yields_nothing(payload):
    assert list(parse_webhook(payload)) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"timestamp": "99999999999999999"},
        {"timestamp": "-99999999999999999"},
        {"text": "plain"},
        {"context": "abc"},
        {"type": "button", "button": "x"},
        {"type": "interactive", "interactive": "x"},
        {"type": "interactive", "interactive": {"type": "nfm_reply", "nfm_reply": "x"}},
        {"type": "interactive", "interactive": {"button_reply": "x"}},
    ],
)
def test_a_wrongly_typed_message_is_still_read(changes):
    [event] = parse_webhook(delivery(messages=[message(**changes)]))
    assert event.message_id == "m1"


def test_a_status_with_wrongly_typed_errors_is_still_read():
    [event] = parse_webhook(delivery(statuses=[{"id": "s1", "status": "failed", "errors": ["x"]}]))
    assert event.error_code is None


def test_nul_characters_are_removed_from_webhooks():
    [event] = parse_webhook(delivery(messages=[message(text={"body": "a\u0000b"})]))
    assert event.text == "ab" and event.raw["text"]["body"] == "ab"
    [form] = parse_webhook(
        delivery(
            messages=[
                message(
                    type="interactive",
                    interactive={"type": "nfm_reply", "nfm_reply": {"response_json": '{"a": "x\\u0000y"}'}},
                )
            ]
        )
    )
    assert form.form == {"a": "xy"}


def test_nul_characters_are_removed_from_voice_results_and_tool_arguments():
    result = SarvamCallResult.model_validate(
        {
            "attempt_id": "x",
            "status": "failed\u0000",
            "failure_reason": "bad\u0000",
            "interaction_transcript": [{"role": "user", "en_text": "a\u0000b"}],
        }
    )
    assert (result.status, result.failure_reason) == ("failed", "bad")
    assert result.interaction_transcript[0].en_text == "ab"
    assert ToolRequest(arguments={"que\u0000ry": ["a\u0000b"]}).arguments == {"query": ["ab"]}
    assert inbound_numbers({"from": "98\u000010", "to": "1\u0000"}, {}) == ("9810", "1")


async def test_nul_characters_are_removed_from_model_answers():
    gateway, _ = scripted_gateway({"reply": "a\u0000b"})
    result = await gateway.structured(
        "call_analysis",
        [ChatMessage("user", "hi")],
        JsonSchemaFormat("x", {"type": "object"}),
        _attribution(),
    )
    assert result.data == {"reply": "ab"}


def _attribution():
    from reachloop.llm.types import Attribution

    return Attribution(uuid.uuid4(), "call_attempt", uuid.uuid4())


def test_a_call_result_needs_times_with_an_offset():
    with pytest.raises(ValidationError):
        CallResult(system_outcome="no_answer", ended_at=datetime(2026, 12, 8, 10, 0))


@pytest.mark.parametrize("token", ["agt.é.é", "agt.abc.é", "agt.é.abc"])
def test_a_non_ascii_agent_token_is_refused_not_a_crash(token):
    with pytest.raises(InvalidAgentToken):
        verify_agent_token(b"k" * 32, token, now=datetime.now(UTC) + timedelta())


def test_a_non_ascii_webhook_signature_is_refused_not_a_crash():
    assert valid_signature(b"secret", b"{}", "sha256=é") is False
    good = "sha256=" + hmac.new(b"secret", b"{}", hashlib.sha256).hexdigest()
    assert valid_signature(b"secret", b"{}", good) is True


# --- Uploads -----------------------------------------------------------------------------------


def workbook_with(part: str, content: bytes) -> bytes:
    """A well-formed .xlsx container in which one XML part has been replaced."""
    good = io.BytesIO()
    book = Workbook()
    book.active.append(["Mobile number", "Student name"])
    book.active.append(["9810000001", "A"])
    book.save(good)
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good.getvalue())) as source, zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            target.writestr(item.filename, content if item.filename == part else source.read(item))
    return out.getvalue()


@pytest.mark.parametrize(
    ("part", "content"),
    [
        ("xl/worksheets/sheet1.xml", b"<worksheet><sheetData><row>"),
        ("xl/workbook.xml", b"<nope"),
        (
            "xl/worksheets/sheet1.xml",
            b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            b'<row r="1"><c r="A1" t="s"><v>999</v></c></row></sheetData></worksheet>',
        ),
    ],
)
def test_a_damaged_spreadsheet_is_reported_as_unreadable(part, content):
    with pytest.raises(ImportFileError) as caught:
        read_sheet(workbook_with(part, content), "list.xlsx", max_rows=10)
    assert caught.value.code == "unreadable"


def test_a_spreadsheet_over_the_row_limit_is_not_read_to_the_end():
    rows = "".join(f'<row r="{i}"><c r="A{i}"><v>1</v></c></row>' for i in range(1, 20_000))
    # Broken at the very end: reading that far would fail, so the limit must stop the reader first.
    sheet = f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><dimension ref="A1:A19999"/><sheetData>{rows}<row'
    with pytest.raises(ImportFileError) as caught:
        read_sheet(workbook_with("xl/worksheets/sheet1.xml", sheet.encode()), "list.xlsx", max_rows=10)
    assert caught.value.code == "too_many_rows"


def test_nul_characters_are_removed_from_uploads():
    sheet = read_sheet(b"Mobile\x00 number,Name\n9810000001,a\x00b\n", "list.csv", max_rows=10)
    assert sheet.headers == ["Mobile number", "Name"] and sheet.rows[0]["Name"] == "ab"
    [section] = parse_document("fees.txt", b"Fees\x00 are 100")
    assert section.text == "Fees are 100"
