"""The journey worker: analyses finished calls and carries out playbook steps.

    python -m reachloop.worker

It connects as the restricted application role. Several workers can run at once: each job is
leased to one of them, and a job whose worker dies is leased again when its lease runs out.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from reachloop.channels.whatsapp import RecordingWhatsAppSender, WhatsAppSender
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender
from reachloop.config import Settings, get_settings
from reachloop.db.session import Database
from reachloop.llm.gateway import ModelGateway
from reachloop.runtime import build_analyser, build_gateway
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.calls import CallService
from reachloop.services.common import KeyRing
from reachloop.services.journeys import JourneyRunner, RunnerDeps
from reachloop.storage.objects import LocalObjectStore

logger = logging.getLogger("reachloop.worker")


def build_whatsapp_sender(settings: Settings) -> WhatsAppSender:
    if settings.whatsapp_mode == "cloud_api":
        return CloudApiWhatsAppSender(
            graph_url=settings.whatsapp_graph_url, version=settings.whatsapp_graph_version
        )
    logger.warning("WhatsApp is in recording mode: messages are logged, not sent")
    return RecordingWhatsAppSender()


def build_runner(
    settings: Settings,
    *,
    db: Database | None = None,
    gateway: ModelGateway | None = None,
    whatsapp: WhatsAppSender | None = None,
    clock: Callable[[], datetime] | None = None,
) -> JourneyRunner:
    if settings.env == "prod":
        # Production needs KMS key wrapping, Mumbai object storage and a WhatsApp provider adapter.
        raise RuntimeError("Production adapters for the worker are not configured yet.")
    keyring = KeyRing(LocalKeyWrapper(settings.master_key_bytes))
    gateway = gateway or build_gateway(settings)
    deps = RunnerDeps(
        db=db or Database(settings.database_url),
        keyring=keyring,
        calls=CallService(keyring, LocalObjectStore(settings.object_dir)),
        analyser=build_analyser(settings, gateway),
        whatsapp=whatsapp or build_whatsapp_sender(settings),
        clock=clock or (lambda: datetime.now(UTC)),
    )
    return JourneyRunner(deps, concurrency=settings.worker_concurrency)


async def serve(settings: Settings, stop: asyncio.Event) -> None:
    db = Database(settings.database_url)
    runner = build_runner(settings, db=db)
    logger.info("journey worker started")
    try:
        while not stop.is_set():
            try:
                ran = await runner.run_due(settings.worker_batch_size)
            except Exception:  # noqa: BLE001  a database blip must not end the worker
                logger.exception("claiming jobs failed; retrying")
                ran = 0
            if ran == 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), settings.worker_poll_seconds)
    finally:
        await db.dispose()
        logger.info("journey worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = asyncio.Event()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve(get_settings(), stop))


if __name__ == "__main__":
    main()
