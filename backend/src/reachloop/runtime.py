"""Builds the model gateway, analyser, knowledge components and channels from settings.

The API, the journey worker and the dialler all use these, so each process wires the same
providers the same way.
"""

from __future__ import annotations

import logging

from reachloop.analysis.call_analyser import CallAnalyser
from reachloop.config import Settings
from reachloop.knowledge.embeddings import Embedder, HashingEmbedder, OpenAICompatibleEmbedder
from reachloop.knowledge.fact_sheet import FactSheetExtractor
from reachloop.knowledge.search import HttpReranker, Reranker
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ChatProvider, OpenAICompatibleProvider
from reachloop.llm.registry import ModelRegistry, model_registry
from reachloop.prompts import prompt_registry

logger = logging.getLogger("reachloop")


def build_providers(settings: Settings, registry: ModelRegistry) -> dict[str, ChatProvider]:
    providers: dict[str, ChatProvider] = {}
    for name, spec in registry.providers.items():
        secret = getattr(settings, spec.api_key_setting, None)
        key = secret.get_secret_value().strip() if secret is not None else ""
        if key:
            providers[name] = OpenAICompatibleProvider(name, spec, key)
        else:
            logger.warning(
                "model provider %s has no API key (%s); its models are skipped", name, spec.api_key_setting
            )
    return providers


def build_gateway(settings: Settings) -> ModelGateway:
    registry = model_registry()
    return ModelGateway(registry, build_providers(settings, registry))


def build_analyser(settings: Settings, gateway: ModelGateway) -> CallAnalyser:
    return CallAnalyser(gateway, prompt_registry().get("call_analyser", settings.analyser_prompt_version))


def build_fact_sheet_extractor(settings: Settings, gateway: ModelGateway) -> FactSheetExtractor:
    return FactSheetExtractor(
        gateway, prompt_registry().get("fact_sheet", settings.fact_sheet_prompt_version)
    )


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "openai_compatible":
        if not settings.embedding_base_url:
            raise RuntimeError("REACHLOOP_EMBEDDING_BASE_URL is required for openai_compatible embeddings")
        key = settings.embedding_api_key.get_secret_value() if settings.embedding_api_key else None
        return OpenAICompatibleEmbedder(
            base_url=settings.embedding_base_url, model=settings.embedding_model, api_key=key
        )
    if settings.env == "prod":
        raise RuntimeError("The hashing embedder is for development; configure an embedding model.")
    return HashingEmbedder()


def build_reranker(settings: Settings) -> Reranker | None:
    return HttpReranker(settings.reranker_url) if settings.reranker_url else None
