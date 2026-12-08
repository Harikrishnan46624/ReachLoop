"""Usage lines: what each step of a journey cost us, priced and attributed when it is recorded.

Every vendor cost is one UsageRecord, written in the same transaction as the work it pays for.
A line carries its journey (campaign and contact) and its step (call attempt, journey job), the
quantity and unit it was priced on, and the version of the price list that priced it:

- a dial: speech-to-text, text-to-speech per voice model, the in-call model, the LiveKit session,
  the SIP leg, noise cancellation and the SIP trunk; an unanswered dial still costs its ringing;
- a knowledge lookup during the call: the query's embedding;
- an analysis job: each billed model request, retries included;
- a WhatsApp step: the message.

Knowledge-set work (document embeddings, fact-sheet drafting) belongs to no journey; its lines
name the knowledge set.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from reachloop.agent.contract import SttSettings, UsageReport
from reachloop.costs.rates import RateCard
from reachloop.db.models import CallAttempt, JourneyJob, UsageRecord
from reachloop.domain.campaigns.spec import TemplateCategory
from reachloop.llm.registry import ModelRegistry
from reachloop.llm.types import ModelCall, TokenUsage

SECOND, CHARACTER, TOKEN, MESSAGE = "second", "character", "token", "message"


@dataclass(frozen=True, slots=True)
class CostOwner:
    """Where a cost belongs: its workspace and source record, and the journey and step it is part of."""

    workspace_id: uuid.UUID
    source_type: str
    source_id: uuid.UUID
    campaign_id: uuid.UUID | None = None
    contact_id: uuid.UUID | None = None
    call_attempt_id: uuid.UUID | None = None
    journey_job_id: uuid.UUID | None = None

    @classmethod
    def call(cls, attempt: CallAttempt) -> CostOwner:
        return cls(
            workspace_id=attempt.workspace_id,
            source_type="call_attempt",
            source_id=attempt.id,
            campaign_id=attempt.campaign_id,
            contact_id=attempt.contact_id,
            call_attempt_id=attempt.id,
        )

    @classmethod
    def job(cls, job: JourneyJob, *, source_type: str, source_id: uuid.UUID) -> CostOwner:
        return cls(
            workspace_id=job.workspace_id,
            source_type=source_type,
            source_id=source_id,
            campaign_id=job.campaign_id,
            contact_id=job.contact_id,
            call_attempt_id=job.call_attempt_id,
            journey_job_id=job.id,
        )

    @classmethod
    def knowledge_set(cls, workspace_id: uuid.UUID, set_id: uuid.UUID) -> CostOwner:
        return cls(workspace_id=workspace_id, source_type="knowledge_set", source_id=set_id)

    def line(
        self,
        kind: str,
        *,
        quantity: Decimal | int | float,
        unit: str,
        cost_inr: Decimal,
        price_version: str,
        model: str | None = None,
        tokens: TokenUsage | None = None,
    ) -> UsageRecord:
        return UsageRecord(
            workspace_id=self.workspace_id,
            source_type=self.source_type,
            source_id=self.source_id,
            campaign_id=self.campaign_id,
            contact_id=self.contact_id,
            call_attempt_id=self.call_attempt_id,
            journey_job_id=self.journey_job_id,
            kind=kind,
            quantity=Decimal(str(quantity)),
            unit=unit,
            input_tokens=tokens.input_tokens if tokens else None,
            cached_tokens=tokens.cached_tokens if tokens else None,
            output_tokens=tokens.output_tokens if tokens else None,
            model=model,
            cost_inr=cost_inr,
            price_version=price_version,
        )


def model_call_lines(
    owner: CostOwner, kind: str, calls: Sequence[ModelCall], registry: ModelRegistry
) -> list[UsageRecord]:
    """One line per billed model request. A request that never got a reply was not billed."""
    return [
        owner.line(
            kind,
            quantity=call.usage.input_tokens + call.usage.output_tokens,
            unit=TOKEN,
            cost_inr=call.cost_inr,
            price_version=registry.version,
            model=call.model,
            tokens=call.usage,
        )
        for call in calls
        if call.usage.input_tokens or call.usage.output_tokens
    ]


def call_lines(
    owner: CostOwner,
    usage: UsageReport,
    *,
    connected_seconds: int,
    fallback_tts_model: str,
    card: RateCard,
    registry: ModelRegistry,
) -> list[UsageRecord]:
    """Every vendor line of one dial, from the agent's usage report and the answered time.

    Text-to-speech is priced per voice model. Characters the agent could not attribute to a model,
    or reported under a model with no price, are priced at `fallback_tts_model`.
    """
    rates = card.version
    lines: list[UsageRecord] = []

    if usage.stt_seconds > 0:
        model = usage.stt_model or SttSettings().model
        lines.append(
            owner.line(
                "voice:stt",
                quantity=round(usage.stt_seconds, 1),
                unit=SECOND,
                cost_inr=card.stt(model, usage.stt_seconds),
                price_version=rates,
                model=model,
            )
        )

    by_model = {m: n for m, n in usage.tts_characters_by_model.items() if n > 0}
    unattributed = usage.tts_characters - sum(by_model.values())
    if unattributed > 0:
        by_model[fallback_tts_model] = by_model.get(fallback_tts_model, 0) + unattributed
    for model, characters in sorted(by_model.items()):
        cost = card.tts(model, characters)
        if cost is None:
            cost = card.tts(fallback_tts_model, characters) or Decimal(0)
        lines.append(
            owner.line(
                "voice:tts",
                quantity=characters,
                unit=CHARACTER,
                cost_inr=cost,
                price_version=rates,
                model=model,
            )
        )

    if usage.llm_input_tokens or usage.llm_output_tokens:
        model_key = registry.route("voice_agent").models[0]
        tokens = TokenUsage(usage.llm_input_tokens, usage.llm_cached_tokens, usage.llm_output_tokens)
        lines.append(
            owner.line(
                "llm:voice_agent",
                quantity=tokens.input_tokens + tokens.output_tokens,
                unit=TOKEN,
                cost_inr=registry.cost(model_key, tokens),
                price_version=registry.version,
                model=registry.models[model_key].name,
                tokens=tokens,
            )
        )

    seconds = {"session": usage.session_seconds, "sip": usage.sip_seconds, "connected": connected_seconds}
    for kind, rate in card.call_lines.items():
        billed = rate.billed_seconds(seconds[rate.basis])
        if billed:
            lines.append(
                owner.line(
                    kind,
                    quantity=billed,
                    unit=SECOND,
                    cost_inr=rate.cost(billed),
                    price_version=rates,
                )
            )
    return lines


def embedding_line(owner: CostOwner, kind: str, *, model: str, tokens: int, card: RateCard) -> UsageRecord:
    return owner.line(
        kind,
        quantity=tokens,
        unit=TOKEN,
        cost_inr=card.embedding(model, tokens),
        price_version=card.version,
        model=model,
    )


def message_line(
    owner: CostOwner, category: TemplateCategory, *, cost_inr: Decimal, card: RateCard
) -> UsageRecord:
    return owner.line(
        f"whatsapp:{category.value}",
        quantity=1,
        unit=MESSAGE,
        cost_inr=cost_inr,
        price_version=card.version,
    )
