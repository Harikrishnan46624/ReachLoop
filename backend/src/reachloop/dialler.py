"""The dialler process: places calls for running campaigns.

    python -m reachloop.dialler

It connects as the restricted application role and finds running campaigns only through the
dialler_runs() function. With the Sarvam Voice Agents settings complete (REACHLOOP_SARVAM_AGENTS_API_KEY,
_ORG_ID, _WORKSPACE_ID, _APP_ID, _APP_VERSION, _CONNECTION_ID) it asks Sarvam to place each call;
without them it records the jobs and places none, so a development machine never places a real
call by accident.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from reachloop.cache import Cache
from reachloop.channels.sarvam_voice import SarvamVoiceClient
from reachloop.config import Settings, get_settings
from reachloop.db.session import Database
from reachloop.domain.campaigns.templates import template_registry
from reachloop.observability.logs import configure_logging
from reachloop.observability.tracing import configure_tracing, shutdown_tracing
from reachloop.runtime import (
    build_cache,
    build_embedder,
    build_fact_sheet_extractor,
    build_gateway,
    build_reranker,
    stop_on_signals,
)
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.calls import CallService
from reachloop.services.common import KeyRing
from reachloop.services.dialler import Dialler, Dispatcher, RecordingDispatcher, SarvamDispatcher
from reachloop.services.holds import follow_tracing_switch
from reachloop.services.knowledge import KnowledgeService
from reachloop.storage.objects import LocalObjectStore

logger = logging.getLogger("reachloop.dialler")


def build_dispatcher(settings: Settings) -> Dispatcher:
    if settings.sarvam_calling_configured:
        return SarvamDispatcher(SarvamVoiceClient.from_settings(settings))
    if settings.env == "prod":
        raise RuntimeError(
            "The Sarvam Voice Agents settings (REACHLOOP_SARVAM_*) are required in production."
        )
    logger.warning("Sarvam calling is not configured: dial jobs are recorded and no call is placed")
    return RecordingDispatcher()


def build_call_services(
    settings: Settings, cache: Cache | None = None
) -> tuple[KeyRing, CallService, AgentCallService]:
    """What opening an attempt and building its agent context need, as the dialler has them."""
    if settings.env == "prod":
        raise RuntimeError("Production key management and object storage are not configured yet.")
    keyring = KeyRing(LocalKeyWrapper(settings.master_key_bytes))
    store = LocalObjectStore(settings.object_dir)
    calls = CallService(keyring)
    knowledge = KnowledgeService(
        keyring,
        store,
        build_embedder(settings),
        build_fact_sheet_extractor(settings, build_gateway(settings)),
        reranker=build_reranker(settings),
        cache=cache,
        cache_ttl_seconds=settings.knowledge_cache_ttl_seconds,
    )
    agent_calls = AgentCallService(settings, keyring, calls, knowledge, template_registry())
    return keyring, calls, agent_calls


def build_dialler(
    settings: Settings,
    *,
    db: Database,
    dispatcher: Dispatcher,
    clock: Callable[[], datetime] | None = None,
    cache: Cache | None = None,
) -> Dialler:
    _, calls, agent_calls = build_call_services(settings, cache)
    return Dialler(settings, db, calls, agent_calls, dispatcher, clock or (lambda: datetime.now(UTC)))


async def serve(settings: Settings, stop: asyncio.Event) -> None:
    db = Database(settings.database_url)
    dispatcher = build_dispatcher(settings)
    cache = build_cache(settings, process="dialler")
    dialler = build_dialler(settings, db=db, dispatcher=dispatcher, cache=cache)
    logger.info("dialler started")
    switch = asyncio.create_task(follow_tracing_switch(db, stop))
    try:
        while not stop.is_set():
            try:
                await dialler.tick()
            except Exception:  # noqa: BLE001  a database blip must not end the dialler
                logger.exception("dialler tick failed; retrying")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), settings.dialler_poll_seconds)
    finally:
        switch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await switch
        if isinstance(dispatcher, SarvamDispatcher):
            await dispatcher.close()
        await cache.aclose()
        await db.dispose()
        logger.info("dialler stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings, process="dialler")
    configure_tracing(settings, process="dialler")
    try:
        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(_run())
    finally:
        shutdown_tracing()


async def _run() -> None:
    stop = asyncio.Event()
    stop_on_signals(stop)
    await serve(get_settings(), stop)


if __name__ == "__main__":
    main()
