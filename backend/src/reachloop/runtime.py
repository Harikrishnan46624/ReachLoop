"""Builds the model gateway, analyser, knowledge components and channels from settings.

The API, the journey worker and the dialler all use these, so each process wires the same
providers the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from reachloop.analysis.call_analyser import CallAnalyser
from reachloop.cache import Cache, NullCache, RedisCache
from reachloop.channels.whatsapp import RecordingWhatsAppSender, WhatsAppCredentials, WhatsAppSender
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender
from reachloop.config import Settings
from reachloop.knowledge.embeddings import Embedder, HashingEmbedder, OpenAICompatibleEmbedder
from reachloop.knowledge.fact_sheet import FactSheetExtractor
from reachloop.knowledge.search import HttpReranker, Reranker
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ChatProvider, OpenAICompatibleProvider
from reachloop.llm.registry import ModelRegistry, model_registry
from reachloop.prompts import prompt_registry
from reachloop.services.assistant import WhatsAppAssistant
from reachloop.services.common import KeyRing
from reachloop.services.conversations import Conversation
from reachloop.services.knowledge import KnowledgeService
from reachloop.storage.objects import ObjectStore

logger = logging.getLogger("reachloop")


def stop_on_signals(stop: asyncio.Event) -> None:
    """Set `stop` on SIGTERM or SIGINT, so a process finishes its current work before it exits.

    A redeploy sends SIGTERM; dying in the middle of a send would leave the message's delivery
    unknown. Windows event loops take no signal handlers: there Ctrl+C interrupts as before.
    """
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)


def build_cache(settings: Settings, *, process: str) -> Cache:
    """The shared cache, or none when REACHLOOP_REDIS_URL is unset. One pool per process."""
    if settings.redis_url is None:
        if settings.env == "prod":
            logger.warning("REACHLOOP_REDIS_URL is unset: nothing is cached")
        return NullCache()
    return RedisCache.from_url(
        settings.redis_url.get_secret_value().strip(),
        timeout_seconds=settings.redis_timeout_ms / 1000,
        max_connections=settings.redis_max_connections,
        client_name=f"reachloop-{process}",
    )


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


def build_whatsapp_cloud(settings: Settings) -> CloudApiWhatsAppSender | None:
    """The Cloud API client, or None in recording mode.

    It sends from the platform's number unless a message names the workspace's own number.
    """
    if settings.whatsapp_mode != "cloud_api":
        return None
    number, token = settings.whatsapp_phone_number_id, settings.whatsapp_access_token
    if not number or token is None:  # Settings refuses cloud_api without them; this keeps mypy sure
        raise RuntimeError("WhatsApp cloud_api mode needs the platform phone number id and access token")
    return CloudApiWhatsAppSender(
        WhatsAppCredentials(number, token.get_secret_value().strip()),
        graph_url=settings.whatsapp_graph_url,
        version=settings.whatsapp_graph_version,
    )


def build_assistant(
    settings: Settings,
    keyring: KeyRing,
    gateway: ModelGateway,
    store: ObjectStore,
    cache: Cache | None = None,
) -> WhatsAppAssistant | None:
    """The WhatsApp assistant, or None when it is turned off (typed messages become tasks)."""
    if not settings.whatsapp_assistant:
        return None
    knowledge = KnowledgeService(
        keyring,
        store,
        build_embedder(settings),
        None,
        reranker=build_reranker(settings),
        cache=cache,
        cache_ttl_seconds=settings.knowledge_cache_ttl_seconds,
    )
    return WhatsAppAssistant(
        settings,
        keyring,
        gateway,
        prompt_registry().get("whatsapp_assistant", settings.assistant_prompt_version),
        knowledge,
        Conversation(flows=settings.whatsapp_flows),
    )


def build_whatsapp_sender(settings: Settings) -> WhatsAppSender:
    cloud = build_whatsapp_cloud(settings)
    if cloud is not None:
        return cloud
    logger.warning("WhatsApp is in recording mode: messages are logged, not sent")
    return RecordingWhatsAppSender()
