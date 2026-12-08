"""The rate card, the usage lines of each step, and the agent's usage report."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from reachloop.agent.behaviour import usage_report, voice_catalogue
from reachloop.agent.contract import SttSettings, UsageReport
from reachloop.costs.rates import CallLine, parse_rate_card, rate_card
from reachloop.db.models import CallAttempt, JourneyJob
from reachloop.domain.campaigns.spec import TemplateCategory
from reachloop.llm.registry import model_registry
from reachloop.llm.types import ModelCall, TokenUsage
from reachloop.services.usage import CostOwner, call_lines, embedding_line, message_line, model_call_lines

WORKSPACE, CAMPAIGN, CONTACT = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def attempt() -> CallAttempt:
    return CallAttempt(id=uuid.uuid4(), workspace_id=WORKSPACE, campaign_id=CAMPAIGN, contact_id=CONTACT)


def lines_of(usage: UsageReport, connected: int, fallback: str = "bulbul:v4-flash") -> dict[str, list]:
    found: dict[str, list] = {}
    owner = CostOwner.call(attempt())
    for line in call_lines(
        owner,
        usage,
        connected_seconds=connected,
        fallback_tts_model=fallback,
        card=rate_card(),
        registry=model_registry(),
    ):
        found.setdefault(line.kind, []).append(line)
    return found


# --- Rate card -----------------------------------------------------------------------------------


def test_the_packaged_rate_card_prices_every_model_the_agent_uses():
    card = rate_card()
    assert card.version.startswith("rates-")
    assert SttSettings().model in card.stt_inr_per_minute
    for voice in voice_catalogue().values():
        assert voice.model in card.tts_inr_per_1000_characters, voice.model
    assert set(card.whatsapp_inr_per_message) == set(TemplateCategory)
    assert {line.basis for line in card.call_lines.values()} == {"session", "sip", "connected"}
    assert model_registry().version.startswith("models-")


def test_the_rate_card_refuses_a_card_it_cannot_price_with():
    base = """
version: test
stt_inr_per_minute: {}
tts_inr_per_1000_characters: {}
call_lines: {}
whatsapp_inr_per_message: {utility: "0.1", marketing: "0.8"}
"""
    with pytest.raises(ValueError, match="needs a default"):
        parse_rate_card(base + "embedding_inr_per_million_tokens: {}")
    with pytest.raises(ValueError, match="cannot be negative"):
        parse_rate_card(base.replace('"0.1"', '"-0.1"') + 'embedding_inr_per_million_tokens: {default: "0"}')
    with pytest.raises(ValueError, match="usage kind"):
        parse_rate_card(
            base.replace("call_lines: {}", 'call_lines: {trunk: {inr_per_minute: "1", basis: connected}}')
            + 'embedding_inr_per_million_tokens: {default: "0"}'
        )


def test_a_call_line_rounds_each_call_up_to_its_billing_increment():
    per_second = CallLine(inr_per_minute=Decimal("0.50"), basis="connected")
    pulse = CallLine(inr_per_minute=Decimal("0.50"), basis="connected", billing_increment_seconds=60)
    assert per_second.billed_seconds(61.2) == 62 and per_second.cost(61.2) == Decimal("0.516667")
    assert pulse.billed_seconds(61) == 120 and pulse.cost(61) == Decimal("1.000000")
    assert pulse.billed_seconds(0) == 0 and pulse.cost(0) == Decimal(0)


# --- A dial's lines ------------------------------------------------------------------------------


def test_an_answered_call_records_every_vendor_line_with_its_journey_and_step():
    usage = UsageReport(
        stt_seconds=150,
        stt_model="saaras:v4",
        tts_characters=1200,
        tts_characters_by_model={"bulbul:v4-flash": 1200},
        llm_input_tokens=9000,
        llm_output_tokens=400,
        session_seconds=175,
        sip_seconds=170,
    )
    found = lines_of(usage, connected=150)
    costs = {kind: lines[0].cost_inr for kind, lines in found.items()}
    assert costs == {
        "voice:stt": Decimal("1.225000"),  # 150 s at ₹0.49 a minute
        "voice:tts": Decimal("2.400000"),  # 1,200 characters at ₹2 per 1,000
        "llm:voice_agent": Decimal("0.100000"),  # 9,000 in at ₹10/M, 400 out at ₹25/M
        "livekit:agent_session": Decimal("2.712500"),  # 175 s at ₹0.93 a minute
        "livekit:sip": Decimal("1.054000"),  # 170 s at ₹0.372
        "livekit:noise_cancellation": Decimal("0.316200"),  # 170 s at ₹0.1116
        "telephony:sip_trunk": Decimal("1.250000"),  # 150 connected s at ₹0.50
    }
    every = [line for lines in found.values() for line in lines]
    assert {(line.campaign_id, line.contact_id, line.journey_job_id) for line in every} == {
        (CAMPAIGN, CONTACT, None)
    }
    assert all(line.call_attempt_id == line.source_id for line in every)
    assert {line.price_version for line in every} == {rate_card().version, model_registry().version}
    assert found["telephony:sip_trunk"][0].unit == "second" and found["voice:tts"][0].unit == "character"
    assert found["llm:voice_agent"][0].quantity == Decimal(9400)


def test_an_unanswered_dial_still_costs_its_ringing():
    found = lines_of(UsageReport(session_seconds=34, sip_seconds=30), connected=0)
    assert set(found) == {"livekit:agent_session", "livekit:sip", "livekit:noise_cancellation"}
    assert found["livekit:sip"][0].quantity == Decimal(30)


def test_text_to_speech_is_priced_per_voice_model():
    usage = UsageReport(
        tts_characters=2000,
        tts_characters_by_model={"bulbul:v3": 1000, "bulbul:v4-flash": 500, "bulbul:v9": 200},
    )
    tts = {line.model: line.cost_inr for line in lines_of(usage, connected=60)["voice:tts"]}
    assert tts == {
        "bulbul:v3": Decimal("3.000000"),  # Malayalam at ₹3 per 1,000
        "bulbul:v4-flash": Decimal("1.600000"),  # 500 + the 300 characters no model claimed, at ₹2
        "bulbul:v9": Decimal("0.400000"),  # not on the card: priced at the fallback model
    }
    only_total = lines_of(UsageReport(tts_characters=1000), connected=60, fallback="bulbul:v3")
    assert [(line.model, line.cost_inr) for line in only_total["voice:tts"]] == [
        ("bulbul:v3", Decimal("3.000000"))
    ]


# --- Journey jobs, messages, embeddings ----------------------------------------------------------


def test_analysis_lines_name_their_job_and_the_call_and_count_tokens():
    job = JourneyJob(
        id=uuid.uuid4(),
        workspace_id=WORKSPACE,
        campaign_id=CAMPAIGN,
        contact_id=CONTACT,
        call_attempt_id=uuid.uuid4(),
    )
    owner = CostOwner.job(job, source_type="call_attempt", source_id=job.call_attempt_id)
    calls = [
        ModelCall("sarvam-105b", "sarvam", 1, 900, TokenUsage(), Decimal(0), error="timeout"),
        ModelCall("sarvam-105b", "sarvam", 2, 900, TokenUsage(1000, 0, 200), Decimal("0.015"), None),
    ]
    [line] = model_call_lines(owner, "llm:call_analysis", calls, model_registry())
    assert (line.journey_job_id, line.call_attempt_id, line.contact_id) == (
        job.id,
        job.call_attempt_id,
        CONTACT,
    )
    assert (line.quantity, line.unit, line.cost_inr) == (Decimal(1200), "token", Decimal("0.015"))
    assert line.price_version == model_registry().version

    message = message_line(owner, TemplateCategory.MARKETING, cost_inr=Decimal("0.8631"), card=rate_card())
    assert (message.kind, message.quantity, message.unit) == ("whatsapp:marketing", Decimal(1), "message")


def test_an_embedding_line_counts_tokens_even_when_the_model_is_free():
    owner = CostOwner.knowledge_set(WORKSPACE, uuid.uuid4())
    line = embedding_line(owner, "embedding:knowledge_ingest", model="bge-m3", tokens=5000, card=rate_card())
    assert (line.quantity, line.cost_inr, line.campaign_id) == (Decimal(5000), Decimal("0.000000"), None)
    priced = parse_rate_card(
        rate_card().model_dump_json().replace('"default":"0"', '"default":"0","hosted":"1.86"')
    )
    assert priced.embedding("hosted", 20) == Decimal("0.000037")  # a fraction of a paisa, kept


# --- The agent's usage report --------------------------------------------------------------------


def test_the_agent_sums_session_usage_per_model():
    model_usage = [
        SimpleNamespace(
            type="llm_usage",
            model="sarvam-105b-conversations",
            input_tokens=5000,
            input_cached_tokens=4000,
            output_tokens=300,
        ),
        SimpleNamespace(type="tts_usage", model="bulbul:v4-flash", characters_count=800),
        SimpleNamespace(type="tts_usage", model="bulbul:v3", characters_count=400),
        SimpleNamespace(type="stt_usage", model="saaras:v4", audio_duration=95.5),
        SimpleNamespace(type="eot_usage", model="turn-detector", total_requests=12),
    ]
    report = usage_report(model_usage, session_seconds=121.04, sip_seconds=118.96)
    assert report.tts_characters == 1200
    assert report.tts_characters_by_model == {"bulbul:v4-flash": 800, "bulbul:v3": 400}
    assert (report.stt_seconds, report.stt_model) == (95.5, "saaras:v4")
    assert (report.llm_input_tokens, report.llm_cached_tokens, report.llm_output_tokens) == (5000, 4000, 300)
    assert (report.session_seconds, report.sip_seconds) == (121.0, 119.0)


def test_the_usage_report_rejects_values_that_cannot_be_priced():
    with pytest.raises(ValueError):
        UsageReport(sip_seconds=-1)
    with pytest.raises(ValueError):
        UsageReport(tts_characters_by_model={"x" * 101: 10})
