"""Builders for test data."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from reachloop.domain.calls.transcript import Transcript
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.campaigns.templates import template_registry
from reachloop.domain.compliance.eligibility import DialFacts
from reachloop.domain.compliance.rules import IST, CampaignType, ConsentBasis, Sector
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ScriptedProvider
from reachloop.llm.registry import ModelRegistry, model_registry
from reachloop.llm.types import ProviderError, ProviderReply, TokenUsage


def ist(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=IST)


# Tuesday 8 December 2026, 11:00 IST: inside the legal window, the campaign window and the morning band.
NOW = ist(2026, 12, 8, 11, 0)


def admissions_spec(**changes: Any) -> CampaignSpec:
    spec = template_registry().get("admissions").spec
    if not changes:
        return spec
    return CampaignSpec.model_validate({**spec.model_dump(mode="json"), **changes})


def dial_facts(**changes: Any) -> DialFacts:
    base = DialFacts(
        campaign_type=CampaignType.PROMOTIONAL,
        sector=Sector.EDUCATION,
        calling=admissions_spec().calling,
        caller_id_series="140",
        caller_id_declared=True,
        contact_invalid=False,
        opted_out=False,
        dnd_categories=frozenset(),
        dnd_checked_at=ist(2026, 12, 8, 9, 0),
        enquiry_at=ist(2026, 12, 6, 15, 0),
        consent_bases=frozenset({ConsentBasis.ENQUIRY}),
        attempts_made=0,
        tried_bands=frozenset(),
    )
    return replace(base, **changes)


# --- Calls and the language model ------------------------------------------------------------

VISIT = "2026-12-12T10:30:00+05:30"  # Saturday morning, the slot the hot-lead caller books


def turn(speaker: str, text: str, language: str = "en-IN") -> dict[str, Any]:
    return {"speaker": speaker, "text": text, "language": language}


def make_transcript(attempt_id: uuid.UUID | None = None, **changes: Any) -> Transcript:
    base: dict[str, Any] = {
        "call_attempt_id": attempt_id or uuid.uuid4(),
        "started_at": NOW.isoformat(),
        "ended_at": (NOW + timedelta(minutes=2, seconds=30)).isoformat(),
        "opening_language": "en-IN",
        "end_reason": "agent_end_call",
        "turns": [
            turn(
                "agent",
                "Hello, am I speaking with Ramesh Nair? I'm Asha, a virtual assistant from Greenfield Academy.",
            ),
            turn("caller", "Yes, speaking. What are the fees for grade 6?"),
            turn("agent", "Grade 6 tuition is 85,000 rupees a year. Would you like to visit the campus?"),
            turn("caller", "Yes, can we come on Saturday morning? My wife and I."),
            turn("agent", "Saturday at 10:30 is open. Shall I book it for two people?"),
            turn("caller", "Yes please, book it."),
        ],
        "tool_calls": [
            {
                "name": "list_visit_slots",
                "arguments": {"from": "2026-12-12", "to": "2026-12-13"},
                "ok": True,
                "result": {"slots": [{"slot_id": "s-1030", "starts_at": VISIT}]},
            },
            {
                "name": "book_visit",
                "arguments": {"slot_id": "s-1030", "visitors": 2},
                "ok": True,
                "result": {"slot_id": "s-1030", "starts_at": VISIT, "visitors": 2},
            },
        ],
    }
    return Transcript.model_validate({**base, **changes})


def answer(**changes: Any) -> dict[str, Any]:
    """The analyser answer for make_transcript(): a hot lead with a booked visit."""
    fields = {
        "grade": "Grade 6",
        "visit_slot": VISIT,
        "visitors": 2,
        "questions": ["fees"],
        "objection": None,
        "application_requested": False,
        "counsellor_requested": False,
        "objection_category": None,
        "competitor": None,
        **changes.pop("fields", {}),
    }
    return {
        "outcome": "lead",
        "sub_label": "hot",
        "confidence": 0.92,
        "language": "en-IN",
        "fields": fields,
        "summary": "Father asked about grade 6 fees and booked a campus visit for Saturday 10:30 for two.",
        "next_action": "send_visit_confirmation",
        **changes,
    }


def reply(
    content: dict[str, Any] | str, *, input_tokens: int = 1000, cached: int = 0, output: int = 200
) -> ProviderReply:
    text = content if isinstance(content, str) else json.dumps(content)
    return ProviderReply(text, "stop", TokenUsage(input_tokens, cached, output))


Script = ProviderReply | dict[str, Any] | str | Exception | Callable[..., Any]


def scripted_gateway(
    *replies: Script, registry: ModelRegistry | None = None
) -> tuple[ModelGateway, ScriptedProvider]:
    """A gateway whose only provider, "sarvam", answers with `replies` in order."""
    queue = list(replies)

    def respond(model, messages, response_format):
        if not queue:
            raise ProviderError("script_exhausted", retryable=False)
        item = queue.pop(0)
        if callable(item) and not isinstance(item, Exception):
            item = item(model, messages, response_format)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, ProviderReply) else reply(item)

    async def no_sleep(_: float) -> None:
        return None

    provider = ScriptedProvider("sarvam", respond)
    gateway = ModelGateway(
        registry or model_registry(), {"sarvam": provider}, sleep=no_sleep, jitter=lambda: 0.5
    )
    return gateway, provider


def outage() -> ProviderError:
    return ProviderError("http_503", "HTTP 503", retryable=True, status=503)
