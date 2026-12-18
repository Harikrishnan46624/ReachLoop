"""The journey worker: analyses finished calls, carries out playbook steps, runs the WhatsApp
assistant's turns, and delivers webhooks to workspaces' own systems.

    python -m reachloop.worker

It connects as the restricted application role. Several workers can run at once: each job is
leased to one of them, and a job whose worker dies is leased again when its lease runs out.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from reachloop.cache import Cache
from reachloop.channels.whatsapp import WhatsAppSender
from reachloop.config import Settings, get_settings
from reachloop.db.session import Database
from reachloop.llm.gateway import ModelGateway
from reachloop.observability.logs import configure_logging
from reachloop.observability.tracing import configure_tracing, shutdown_tracing
from reachloop.runtime import (
    build_analyser,
    build_assistant,
    build_cache,
    build_gateway,
    build_whatsapp_sender,
    stop_on_signals,
)
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.calls import CallService
from reachloop.services.common import KeyRing
from reachloop.services.holds import follow_tracing_switch
from reachloop.services.journeys import JourneyRunner, RunnerDeps
from reachloop.services.webhooks import DeliveryRunner, WebhookSender
from reachloop.storage.objects import LocalObjectStore

logger = logging.getLogger("reachloop.worker")
# How often old data events (and their deliveries) are removed.
PRUNE_EVERY_SECONDS = 3600
# Daily log partitions created ahead of time, so a stopped worker does not stop log writing.
LOG_DAYS_AHEAD = 7


def build_runner(
    settings: Settings,
    *,
    db: Database | None = None,
    gateway: ModelGateway | None = None,
    whatsapp: WhatsAppSender | None = None,
    clock: Callable[[], datetime] | None = None,
    cache: Cache | None = None,
) -> JourneyRunner:
    if settings.env == "prod":
        # Production needs KMS key wrapping, Mumbai object storage and a WhatsApp provider adapter.
        raise RuntimeError("Production adapters for the worker are not configured yet.")
    keyring = KeyRing(LocalKeyWrapper(settings.master_key_bytes))
    gateway = gateway or build_gateway(settings)
    store = LocalObjectStore(settings.object_dir)
    deps = RunnerDeps(
        db=db or Database(settings.database_url),
        keyring=keyring,
        calls=CallService(keyring),
        analyser=build_analyser(settings, gateway),
        whatsapp=whatsapp or build_whatsapp_sender(settings),
        clock=clock or (lambda: datetime.now(UTC)),
        assistant=build_assistant(settings, keyring, gateway, store, cache),
        read_receipts=settings.whatsapp_read_receipts,
    )
    return JourneyRunner(deps, concurrency=settings.worker_concurrency)


def build_deliveries(settings: Settings, db: Database) -> DeliveryRunner:
    return DeliveryRunner(
        db=db,
        keyring=KeyRing(LocalKeyWrapper(settings.master_key_bytes)),
        sender=WebhookSender(
            timeout=settings.webhook_timeout_seconds, allow_private=settings.webhook_allow_private_urls
        ),
        clock=lambda: datetime.now(UTC),
        disable_after=settings.webhook_disable_after_failures,
        retention=timedelta(days=settings.data_event_retention_days),
    )


async def maintain_app_logs(db: Database, retention_days: int) -> None:
    """Create the coming days' log partitions and drop those past the retention."""
    try:
        async with db.unscoped() as session:
            done = (
                await session.execute(
                    text("SELECT maintain_app_logs(:days, :ahead)"),
                    {"days": retention_days, "ahead": LOG_DAYS_AHEAD},
                )
            ).scalar_one()
    except Exception:  # noqa: BLE001  log upkeep must never stop the journeys
        logger.exception("log partition upkeep failed", extra={"event": "logs.maintain_error"})
        return
    if done.get("created") or done.get("dropped") or done.get("pruned_default_rows"):
        # Prefixed: "created" is a LogRecord attribute, and logging refuses to overwrite one.
        logger.info(
            "log partitions: %s",
            done,
            extra={
                "event": "logs.maintained",
                "partitions_created": done.get("created", []),
                "partitions_dropped": done.get("dropped", []),
                "pruned_default_rows": done.get("pruned_default_rows", 0),
            },
        )


async def serve(settings: Settings, stop: asyncio.Event) -> None:
    db = Database(settings.database_url)
    cache = build_cache(settings, process="worker")
    runner = build_runner(settings, db=db, cache=cache)
    deliveries = build_deliveries(settings, db)
    next_prune = next_log_upkeep = 0.0
    logger.info("journey worker started")
    switch = asyncio.create_task(follow_tracing_switch(db, stop))
    try:
        while not stop.is_set():
            ran = 0
            try:
                ran += await runner.run_due(settings.worker_batch_size)
            except Exception:  # noqa: BLE001  a database blip must not end the worker
                logger.exception("claiming jobs failed; retrying")
            try:
                ran += await deliveries.run_due(settings.worker_batch_size)
                if time.monotonic() >= next_prune:
                    removed = await deliveries.prune()
                    if removed:
                        logger.info("pruned %d old data events", removed)
                    next_prune = time.monotonic() + PRUNE_EVERY_SECONDS
            except Exception:  # noqa: BLE001  webhooks must not stop the journeys
                logger.exception("webhook deliveries failed; retrying")
            if settings.log_to_db and time.monotonic() >= next_log_upkeep:
                await maintain_app_logs(db, settings.log_db_retention_days)
                next_log_upkeep = time.monotonic() + PRUNE_EVERY_SECONDS
            if ran == 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), settings.worker_poll_seconds)
    finally:
        switch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await switch
        await cache.aclose()
        await db.dispose()
        logger.info("journey worker stopped")


def main() -> None:
    settings = get_settings()
    configure_logging(settings, process="worker")
    configure_tracing(settings, process="worker")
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
