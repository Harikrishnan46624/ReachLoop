"""Knowledge ingestion, the fact sheet, grounding of spoken figures and the agent's call logic."""

from __future__ import annotations

import io
import uuid
from datetime import date, datetime
from decimal import Decimal

import docx
import openpyxl
import pytest

from reachloop.agent.behaviour import (
    StreamingGrounder,
    TranscriptRecorder,
    call_context,
    conversation_outcome,
    opening_language,
    render_opening,
    voices_for,
)
from reachloop.agent.tools import ToolArgumentError, parse_arguments, tool_specs
from reachloop.domain.calls.results import SystemOutcome
from reachloop.domain.calls.transcript import Speaker
from reachloop.domain.campaigns.spec import ToolName
from reachloop.domain.grounding import COUNSELLOR_WILL_CONFIRM, allowed_figures, figures, ground
from reachloop.domain.languages import Language
from reachloop.knowledge import fact_sheet as fact_sheet_module
from reachloop.knowledge.chunking import MAX_TOKENS, chunk_sections
from reachloop.knowledge.embeddings import HashingEmbedder
from reachloop.knowledge.fact_sheet import (
    Fact,
    FactSheet,
    FactSheetExtractor,
    SourcePassage,
    check_fact,
    render_pack,
)
from reachloop.knowledge.parsing import DocumentError, Section, parse_document
from reachloop.knowledge.search import tsquery_terms
from reachloop.llm.types import Attribution, ModelUnavailable, ProviderError
from reachloop.prompts import prompt_registry
from tests.factories import NOW, admissions_spec, ist, scripted_gateway

# --- Figures and grounding -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Tuition is 85,000 rupees a year.", {Decimal(85000)}),
        ("Fees are ₹1,25,000 for grade 11.", {Decimal(125000), Decimal(11)}),
        ("The bus costs 2.5 lakh in total", {Decimal(250000)}),
        ("Two lakh rupees", {Decimal(200000)}),
        ("about 18k per term", {Decimal(18000)}),
        ("seventy five thousand rupees", {Decimal(75000)}),
        ("No numbers here.", set()),
    ],
)
def test_figures_reads_digits_indian_grouping_and_words(text, expected):
    assert figures(text) == expected


def test_ground_replaces_only_sentences_with_unsupported_figures():
    allowed = allowed_figures(["Grade 6 tuition: 85,000 rupees a year."])
    result = ground(
        "Grade 6 tuition is 85,000 rupees. The bus is 12,000 extra. Shall I book a visit?",
        allowed,
        Language.ENGLISH,
    )
    assert result.replaced == ("The bus is 12,000 extra.",)
    assert COUNSELLOR_WILL_CONFIRM[Language.ENGLISH] in result.text
    assert result.text.startswith("Grade 6 tuition is 85,000 rupees.")


def test_streaming_grounder_checks_whole_sentences_and_learns_from_tool_results():
    grounder = StreamingGrounder(allowed_figures(["Tuition 85,000"]), Language.ENGLISH)
    out = grounder.feed("Tuition is 85,0")
    assert out == []  # held until the sentence ends
    out += grounder.feed("00 a year. Transport is 9,500 a month. ")
    assert out[0] == "Tuition is 85,000 a year."
    assert out[1].strip() == COUNSELLOR_WILL_CONFIRM[Language.ENGLISH]
    grounder.extend(["Transport: 9,500 per month"])
    assert "".join(grounder.feed("Transport is 9,500 a month.\n")).strip() == "Transport is 9,500 a month."
    assert grounder.flush() == []
    assert grounder.replaced == ["Transport is 9,500 a month."]


# --- Parsing and chunking --------------------------------------------------------------------


def test_markdown_sections_follow_headings():
    sections = parse_document("fees.md", b"# Fees\nGrade 6: 85,000\n\n## Transport\nBus: 9,500 a month\n")
    assert [(s.title, s.text) for s in sections] == [
        ("Fees", "Grade 6: 85,000"),
        ("Transport", "Bus: 9,500 a month"),
    ]


def test_spreadsheet_rows_keep_their_headers():
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Fees"
    sheet.append(["Grade", "Tuition"])
    sheet.append(["Grade 6", 85000])
    data = io.BytesIO()
    book.save(data)
    [section] = parse_document("fees.xlsx", data.getvalue())
    assert section.title == "Fees"
    assert "Grade: Grade 6; Tuition: 85000" in section.text


def test_word_documents_keep_headings_and_tables():
    document = docx.Document()
    document.add_heading("Admissions", level=1)
    document.add_paragraph("Applications close on 31 January.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Grade", "Seats"
    table.cell(1, 0).text, table.cell(1, 1).text = "LKG", "60"
    data = io.BytesIO()
    document.save(data)
    sections = parse_document("admissions.docx", data.getvalue())
    text = " ".join(s.text for s in sections)
    assert any(s.title == "Admissions" for s in sections)
    assert "31 January" in text and "Seats: 60" in text


def test_unsupported_and_empty_files_are_refused():
    with pytest.raises(DocumentError):
        parse_document("brochure.pptx", b"PK\x03\x04")
    with pytest.raises(DocumentError):
        parse_document("empty.txt", b"   \n")


def test_chunks_stay_within_the_token_limit_and_carry_their_section():
    long_text = " ".join(f"Sentence number {n} about the campus and its facilities." for n in range(400))
    chunks = chunk_sections([Section("Campus", long_text), Section("Fees", "Grade 6: 85,000.")])
    assert len(chunks) > 2
    assert all(c.token_count <= MAX_TOKENS for c in chunks)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert chunks[-1].section == "Fees"
    assert chunks[-1].embedding_text().startswith("Fees")


async def test_hashing_embedder_is_deterministic_and_normalised():
    embedder = HashingEmbedder()
    [a, b] = await embedder.embed(["school fees for grade 6", "school fees for grade 6"])
    assert a == b and len(a) == embedder.dimensions
    assert abs(sum(x * x for x in a) - 1) < 1e-6


def test_full_text_query_drops_question_words():
    assert tsquery_terms("What are the fees for grade 6?") == "fees | grade | 6"
    assert tsquery_terms("what is the") is None


# --- Fact sheet ------------------------------------------------------------------------------

PASSAGES = [
    SourcePassage(uuid.uuid4(), "fees.pdf", "Page 1", "Grade 6 tuition is Rs 85,000 per year."),
    SourcePassage(uuid.uuid4(), "transport.pdf", "Page 1", "School buses cover Kakkanad and Aluva."),
]


def test_a_fact_with_a_figure_missing_from_its_source_is_dropped():
    good = {"category": "fees", "topic": "Grade 6 tuition", "statement": "85,000 rupees a year", "source": 1}
    invented = {"category": "fees", "topic": "Bus fee", "statement": "9,500 a month", "source": 2}
    fact, reason = check_fact(good, PASSAGES)
    assert fact is not None and reason is None and fact.source == "fees.pdf, Page 1"
    fact, reason = check_fact(invented, PASSAGES)
    assert fact is None and "9500" in reason
    assert check_fact({**good, "source": 9}, PASSAGES) == (None, "source 9 does not exist")


async def test_extractor_repairs_a_bad_answer_once_and_keeps_only_grounded_facts():
    facts = [
        {"category": "fees", "topic": "Grade 6 tuition", "statement": "Rs 85,000 per year", "source": 1},
        {"category": "transport", "topic": "Bus fee", "statement": "Rs 9,500 per month", "source": 2},
    ]
    gateway, provider = scripted_gateway({"facts": [{"category": "fees"}]}, {"facts": facts})
    extractor = FactSheetExtractor(gateway, prompt_registry().get("fact_sheet", "1.0.0"))
    extraction = await extractor.extract(
        "Greenfield Academy", PASSAGES, Attribution(uuid.uuid4(), "knowledge_set", None)
    )
    assert [f.topic for f in extraction.sheet.facts] == ["Grade 6 tuition"]
    assert extraction.dropped[0]["topic"] == "Bus fee"
    assert len(provider.requests) == 2  # the first answer failed the schema and was repaired


async def test_a_failed_generation_carries_every_model_call_for_billing(monkeypatch):
    monkeypatch.setattr(fact_sheet_module, "batches", lambda passages: [[p] for p in passages])
    first = {
        "facts": [{"category": "fees", "topic": "Grade 6 tuition", "statement": "Rs 85,000", "source": 1}]
    }
    rejected = ProviderError("invalid_api_key_error", "HTTP 403", retryable=False, status=403)
    gateway, _ = scripted_gateway(first, rejected)
    extractor = FactSheetExtractor(gateway, prompt_registry().get("fact_sheet", "1.0.0"))
    with pytest.raises(ModelUnavailable) as caught:
        await extractor.extract(
            "Greenfield Academy", PASSAGES, Attribution(uuid.uuid4(), "knowledge_set", None)
        )
    assert caught.value.calls[0].usage.input_tokens == 1000  # the first batch's call, which succeeded
    assert len(caught.value.calls) >= 2


def test_knowledge_pack_groups_by_category_within_its_budget():
    sheet = FactSheet(
        facts=[
            Fact(category="fees", topic="Grade 6 tuition", statement="Rs 85,000 per year"),
            Fact(category="admissions", topic="Deadline", statement="Applications close on 31 January"),
        ]
    )
    pack = render_pack(sheet, max_tokens=500)
    assert pack.index("Fees:") < pack.index("Admissions:")  # in the order of CATEGORIES
    assert render_pack(sheet, max_tokens=8).count("- ") <= 1


# --- The agent's call logic ------------------------------------------------------------------


def test_opening_line_names_the_institution_and_the_student():
    spec = admissions_spec(institution_name="Greenfield Academy")
    line = render_opening(spec, Language.ENGLISH, "Ramesh Nair", {"student_name": "Ananya"})
    assert "Greenfield Academy" in line and "{" not in line
    assert opening_language(spec, "hi-IN") in spec.persona.languages
    assert opening_language(spec, "ta-IN") is spec.persona.default_language
    assert set(voices_for(spec)) == {language.value for language in spec.persona.voices}
    assert "Ramesh Nair" in line


def test_without_a_contact_name_the_opening_asks_for_the_students_parent():
    spec = admissions_spec(institution_name="Greenfield Academy")
    for name in (None, "", "  "):
        for language in spec.persona.languages:
            line = render_opening(spec, language, name, {"student_name": "Ananya"})
            assert "Ananya" in line and "Greenfield Academy" in line and "{" not in line
    line = render_opening(spec, Language.ENGLISH, None, {"student_name": "Ananya"})
    assert "Ananya's parent" in line and "AI assistant" in line and "recorded" in line


def test_call_context_says_when_the_contact_name_is_unknown():
    spec = admissions_spec()
    fields = {"student_name": "Ananya", "grade": None}
    context = call_context(spec, contact_name=None, fields=fields, subject_is_minor=True, now=NOW)
    assert "Contact name: not given" in context
    assert "Student name: Ananya" in context
    assert "Grade" not in context  # empty fields are left out, so the agent asks for them
    named = call_context(spec, contact_name="Ramesh Nair", fields=fields, subject_is_minor=True, now=NOW)
    assert "Contact name: Ramesh Nair" in named


def test_tool_schemas_are_strict_and_arguments_are_validated():
    specs = {s.name: s for s in tool_specs(list(ToolName), ["en-IN", "hi-IN"])}
    assert specs["switch_language"].parameters["properties"]["language"]["enum"] == ["en-IN", "hi-IN"]
    assert all(s.parameters["additionalProperties"] is False for s in specs.values())
    args = parse_arguments(ToolName.SCHEDULE_CALLBACK, {"date": "2026-12-10", "time": "17:30"})
    assert args.date == date(2026, 12, 10)
    with pytest.raises(ToolArgumentError, match="time"):
        parse_arguments(ToolName.SCHEDULE_CALLBACK, {"date": "2026-12-10", "time": "5pm"})
    with pytest.raises(ToolArgumentError):
        parse_arguments(ToolName.LIST_VISIT_SLOTS, {"from_date": "2026-12-10", "to_date": "2027-01-30"})
    with pytest.raises(ToolArgumentError):
        parse_arguments(ToolName.BOOK_VISIT, {"slot_id": "x", "visitors": 2, "note": "extra field"})


def _recorder_with(*calls: tuple[str, bool, dict | None]) -> TranscriptRecorder:
    recorder = TranscriptRecorder(uuid.uuid4(), NOW, "en-IN")
    recorder.turn(Speaker.AGENT, "Hello", language="en-IN")
    for name, ok, result in calls:
        recorder.tool(name, {}, ok=ok, result=result, error=None if ok else "refused", at=NOW)
    return recorder


def test_conversation_outcome_prefers_do_not_call_then_callback_unless_booked():
    callback = {"callback_at": ist(2026, 12, 9, 17, 0).isoformat()}
    recorder = _recorder_with(("schedule_callback", True, callback))
    assert conversation_outcome(recorder.tool_calls) == (
        SystemOutcome.CALL_BACK_LATER,
        ist(2026, 12, 9, 17, 0),
    )
    recorder = _recorder_with(("schedule_callback", True, callback), ("book_visit", True, {"slot_id": "s"}))
    assert conversation_outcome(recorder.tool_calls)[0] is SystemOutcome.CONNECTED
    recorder = _recorder_with(("book_visit", True, {}), ("mark_do_not_call", True, {"blocked": True}))
    assert conversation_outcome(recorder.tool_calls)[0] is SystemOutcome.DO_NOT_CALL
    recorder = _recorder_with(("schedule_callback", False, None), ("made_up_tool", True, {}))
    assert conversation_outcome(recorder.tool_calls) == (SystemOutcome.CONNECTED, None)
    assert len(recorder.tool_calls) == 1  # an invented tool name is not recorded
    transcript = recorder.build(
        ended_at=datetime(2026, 12, 8, 5, 0, tzinfo=NOW.tzinfo), end_reason="end_call"
    )
    assert transcript.ended_at >= transcript.started_at
