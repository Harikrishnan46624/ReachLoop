"""The rate card, loaded from rate_card.yaml in this package, and the arithmetic that prices usage."""

from __future__ import annotations

import logging
import math
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.domain.campaigns.spec import TemplateCategory

logger = logging.getLogger("reachloop.costs")

# Six places: a short embedding query or a cached prompt costs a small fraction of a paisa.
COST_PLACES = Decimal("0.000001")
_MILLION = Decimal(1_000_000)
_SIXTY = Decimal(60)

# A call line is billed on the answered time; a dial nobody answered costs nothing per minute.
Basis = Literal["connected"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CallLine(_Model):
    inr_per_minute: Decimal = Field(ge=0)
    basis: Basis
    billing_increment_seconds: int = Field(default=1, ge=1, le=60)

    def billed_seconds(self, seconds: float) -> int:
        if seconds <= 0:
            return 0
        increment = self.billing_increment_seconds
        return math.ceil(seconds / increment) * increment

    def cost(self, seconds: float) -> Decimal:
        return (self.inr_per_minute * self.billed_seconds(seconds) / _SIXTY).quantize(COST_PLACES)


class RateCard(_Model):
    version: str = Field(pattern=r"^[a-z0-9][a-z0-9._\-]{0,59}$")
    stt_inr_per_minute: dict[str, Decimal]
    tts_inr_per_1000_characters: dict[str, Decimal]
    call_lines: dict[str, CallLine]
    whatsapp_inr_per_message: dict[TemplateCategory, Decimal]
    embedding_inr_per_million_tokens: dict[str, Decimal]

    @model_validator(mode="after")
    def _check(self) -> RateCard:
        if "default" not in self.embedding_inr_per_million_tokens:
            raise ValueError("embedding_inr_per_million_tokens needs a default")
        missing = set(TemplateCategory) - set(self.whatsapp_inr_per_message)
        if missing:
            raise ValueError(f"no WhatsApp price for {sorted(m.value for m in missing)}")
        for kind in self.call_lines:
            if ":" not in kind:
                raise ValueError(f"call line {kind!r} must be a usage kind such as sarvam:voice_agent")
        prices = [
            *self.stt_inr_per_minute.values(),
            *self.tts_inr_per_1000_characters.values(),
            *self.whatsapp_inr_per_message.values(),
            *self.embedding_inr_per_million_tokens.values(),
        ]
        if any(price < 0 for price in prices):
            raise ValueError("prices cannot be negative")
        return self

    def stt(self, model: str, seconds: float) -> Decimal:
        rate = self.stt_inr_per_minute.get(model)
        if rate is None:
            logger.warning("no speech-to-text price for %s; the line is recorded at zero", model)
            return Decimal(0)
        return (rate * Decimal(str(seconds)) / _SIXTY).quantize(COST_PLACES)

    def tts(self, model: str, characters: int) -> Decimal | None:
        """None when the model has no price, so the caller can choose a fallback."""
        rate = self.tts_inr_per_1000_characters.get(model)
        if rate is None:
            return None
        return (rate * characters / 1000).quantize(COST_PLACES)

    def whatsapp(self, category: TemplateCategory) -> Decimal:
        return self.whatsapp_inr_per_message[category]

    def embedding(self, model: str, tokens: int) -> Decimal:
        prices = self.embedding_inr_per_million_tokens
        rate = prices.get(model, prices["default"])
        return (rate * tokens / _MILLION).quantize(COST_PLACES)


def parse_rate_card(text: str) -> RateCard:
    return RateCard.model_validate(yaml.safe_load(text))


@lru_cache
def rate_card() -> RateCard:
    return parse_rate_card(resources.files("reachloop.costs").joinpath("rate_card.yaml").read_text("utf-8"))
