"""The model registry, loaded from models.yaml in this package."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from functools import lru_cache
from importlib import resources
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.llm.types import TokenUsage

_MILLION = Decimal(1_000_000)
Key = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._\-]{0,79}$")]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderSpec(_Model):
    kind: Literal["openai_compatible"]
    base_url: str = Field(pattern=r"^https://")
    auth_headers: tuple[Literal["authorization", "api-subscription-key"], ...] = ("authorization",)
    api_key_setting: str = Field(pattern=r"^[a-z_]+$")


class Price(_Model):
    input: Decimal = Field(ge=0)
    cached_input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


class ModelSpec(_Model):
    provider: Key
    name: str
    context_tokens: int = Field(gt=0)
    reasoning_effort: Literal["low", "medium", "high"] | None = None
    price_inr_per_million: Price
    introductory_price_until: date | None = None


class Route(_Model):
    models: tuple[Key, ...] = Field(min_length=1)
    timeout_seconds: float = Field(gt=0, le=300)
    retries: int = Field(ge=0, le=5)
    max_input_tokens: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    temperature: float = Field(ge=0, le=2)


class ModelRegistry(_Model):
    version: Key
    providers: dict[Key, ProviderSpec]
    models: dict[Key, ModelSpec]
    routes: dict[Key, Route]

    @model_validator(mode="after")
    def _check(self) -> ModelRegistry:
        for key, model in self.models.items():
            if model.provider not in self.providers:
                raise ValueError(f"model {key!r} uses unknown provider {model.provider!r}")
        for purpose, route in self.routes.items():
            for key in route.models:
                if key not in self.models:
                    raise ValueError(f"route {purpose!r} uses unknown model {key!r}")
                if self.models[key].context_tokens < route.max_input_tokens + route.max_output_tokens:
                    raise ValueError(f"route {purpose!r} budget exceeds the context of {key!r}")
        return self

    def route(self, purpose: str) -> Route:
        try:
            return self.routes[purpose]
        except KeyError:
            raise LookupError(f"no model route for {purpose!r}") from None

    def cost(self, model_key: str, usage: TokenUsage) -> Decimal:
        price = self.models[model_key].price_inr_per_million
        cached = min(usage.cached_tokens, usage.input_tokens)
        total = (
            (usage.input_tokens - cached) * price.input
            + cached * price.cached_input
            + usage.output_tokens * price.output
        )
        return (total / _MILLION).quantize(Decimal("0.000001"))


def parse_registry(text: str) -> ModelRegistry:
    return ModelRegistry.model_validate(yaml.safe_load(text))


@lru_cache
def model_registry() -> ModelRegistry:
    return parse_registry(resources.files("reachloop.llm").joinpath("models.yaml").read_text("utf-8"))
