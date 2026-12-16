"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DataError, DBAPIError, IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from reachloop import __version__
from reachloop.api.agent_routes import router as agent_router
from reachloop.api.agent_routes import webhooks as agent_webhooks
from reachloop.api.contact_routes import router as contact_router
from reachloop.api.conversation_routes import router as conversation_router
from reachloop.api.data_access_routes import router as data_access_router
from reachloop.api.data_routes import router as data_router
from reachloop.api.deps import Container
from reachloop.api.growth_routes import public as growth_public
from reachloop.api.growth_routes import router as growth_router
from reachloop.api.limits import BodySizeLimit, NoStore, RateLimit
from reachloop.api.mvp_routes import router as mvp_router
from reachloop.api.phone_routes import router as phone_router
from reachloop.api.phone_routes import webhooks as phone_webhooks
from reachloop.api.platform_routes import router as platform_router
from reachloop.api.post_call_routes import router as post_call_router
from reachloop.api.request_log import RequestLog, bind_path_ids
from reachloop.api.routes import router
from reachloop.channels.meta_leads import GraphLeadFetcher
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
    build_whatsapp_cloud,
)
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.calls import CallService
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import KeyRing, ServiceError
from reachloop.services.contact_imports import ContactImportService
from reachloop.services.conversations import Conversation
from reachloop.services.dial_facts import platform_number
from reachloop.services.dialler import RunService, SarvamDispatcher
from reachloop.services.holds import follow_tracing_switch
from reachloop.services.inbound import WhatsAppInbox
from reachloop.services.inbound_calls import InboundCallService
from reachloop.services.knowledge import KnowledgeService
from reachloop.services.lead_intake import LeadIntakeService
from reachloop.services.test_calls import TestCallService
from reachloop.services.webhooks import WebhookSender
from reachloop.services.workspaces import TableDndRegistry
from reachloop.storage.objects import LocalObjectStore

logger = logging.getLogger("reachloop.api")
# Seconds the readiness check waits for the database.
READY_TIMEOUT = 2.0


def build_container(settings: Settings) -> Container:
    if settings.env == "prod":
        # Production wraps keys with a cloud KMS and stores objects in a Mumbai bucket;
        # both adapters arrive before the pilot. Refuse to start rather than run on dev stand-ins.
        raise RuntimeError("Production key management and object storage are not configured yet.")
    keyring = KeyRing(LocalKeyWrapper(settings.master_key_bytes))
    templates = template_registry()
    store = LocalObjectStore(settings.object_dir)
    db = Database(settings.database_url)
    calls = CallService(keyring)
    cache = build_cache(settings, process="api")
    knowledge = KnowledgeService(
        keyring,
        store,
        build_embedder(settings),
        build_fact_sheet_extractor(settings, build_gateway(settings)),
        reranker=build_reranker(settings),
        max_upload_bytes=settings.max_upload_bytes,
        cache=cache,
        cache_ttl_seconds=settings.knowledge_cache_ttl_seconds,
    )
    campaigns = CampaignService(templates, platform_number=platform_number(settings))
    imports = ContactImportService(settings, keyring, store, TableDndRegistry())
    agent_calls = AgentCallService(settings, keyring, calls, knowledge, templates)
    dispatcher = test_calls = None
    if settings.sarvam_calling_configured and settings.env != "prod":
        dispatcher = SarvamDispatcher(SarvamVoiceClient.from_settings(settings))
        test_calls = TestCallService(settings, db, keyring, calls, agent_calls, campaigns, dispatcher)
    return Container(
        settings=settings,
        db=db,
        keyring=keyring,
        templates=templates,
        campaigns=campaigns,
        imports=imports,
        calls=calls,
        knowledge=knowledge,
        agent_calls=agent_calls,
        runs=RunService(settings),
        inbox=WhatsAppInbox(
            db,
            keyring,
            phone_hash_key=settings.phone_hash_key_bytes,
            default_region=settings.default_phone_region,
            conversation=Conversation(flows=settings.whatsapp_flows),
            assistant=settings.whatsapp_assistant,
            assistant_delay=timedelta(seconds=settings.assistant_debounce_seconds),
        ),
        whatsapp_cloud=build_whatsapp_cloud(settings),
        inbound_calls=InboundCallService(settings, db, keyring, calls, agent_calls, campaigns),
        test_calls=test_calls,
        dispatcher=dispatcher,
        cache=cache,
        leads=LeadIntakeService(
            db,
            keyring,
            imports,
            phone_hash_key=settings.phone_hash_key_bytes,
            default_region=settings.default_phone_region,
            # Meta lead ads are read from the Graph API with each source's own page token.
            fetcher=GraphLeadFetcher(settings.whatsapp_graph_url, settings.whatsapp_graph_version),
        ),
        webhook_sender=WebhookSender(
            timeout=settings.webhook_timeout_seconds, allow_private=settings.webhook_allow_private_urls
        ),
    )


DATA_API_PREFIX = "/v1/data/"
HTTP_CODES = {401: "unauthorized", 403: "forbidden", 404: "not_found", 405: "method_not_allowed"}
VALUE_INVALID = "A value is too long, out of range, or holds characters that cannot be stored."
WRITE_CONFLICT = "The change conflicts with what is already stored. Reload and try again."


def _refused(request: Request, exc: DBAPIError, status: int, code: str, message: str) -> JSONResponse:
    # The error's type only: its message quotes the values, which may be personal data.
    logger.warning(
        "database refused %s %s: %s",
        request.method,
        request.url.path,
        type(exc.orig).__name__,
        extra={"event": "db.refused", "reason": type(exc.orig).__name__, "status": status, "code": code},
    )
    return JSONResponse(
        status_code=status, content={"error": {"code": code, "message": message, "details": []}}
    )


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    resolved = container.settings if container is not None else settings or get_settings()
    if container is None:
        # A real process (uvicorn's factory call), not a test with its own container: its records
        # go to the console and to var/logs/api.jsonl.
        configure_logging(resolved, process="api")
        configure_tracing(resolved, process="api")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or build_container(resolved)
        # A real process follows the platform admin's tracing switch; a test's container does not.
        stop_switch = asyncio.Event()
        switch = (
            asyncio.create_task(follow_tracing_switch(app.state.container.db, stop_switch))
            if container is None
            else None
        )
        try:
            yield
        finally:
            stop_switch.set()
            if switch is not None:
                await switch
            if app.state.container.dispatcher is not None:
                await app.state.container.dispatcher.close()
            if app.state.container.leads is not None:
                await app.state.container.leads.aclose()
            await app.state.container.cache.aclose()
            await app.state.container.db.dispose()
            if container is None:
                shutdown_tracing()

    app = FastAPI(
        title="ReachLoop API",
        version=__version__,
        lifespan=lifespan,
        # Lines logged inside a route carry the ids in its path.
        dependencies=[Depends(bind_path_ids)],
    )
    # The last added runs first: the rate is checked before any of the body is read, and the
    # request log, outermost, gives every request its id and logs refused ones too.
    app.add_middleware(NoStore)
    app.add_middleware(BodySizeLimit, max_bytes=resolved.max_request_bytes)
    app.add_middleware(RateLimit, per_minute=resolved.rate_limit_per_minute, burst=resolved.rate_limit_burst)
    app.add_middleware(RequestLog, slow_ms=resolved.log_slow_request_ms)

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # The data API answers every error in one shape, with a code a program can branch on.
        # The console's routes keep FastAPI's {"detail": ...}, which the console already reads.
        if not request.url.path.startswith(DATA_API_PREFIX):
            return await http_exception_handler(request, exc)
        code = HTTP_CODES.get(exc.status_code, f"http_{exc.status_code}")
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": code, "message": str(exc.detail), "details": []}},
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _request_invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        if not request.url.path.startswith(DATA_API_PREFIX):
            return await request_validation_exception_handler(request, exc)
        details = [
            {
                "location": ".".join(str(p) for p in e.get("loc", ()) if p not in ("query", "path")),
                "message": e.get("msg", "Not valid."),
            }
            for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "request_invalid",
                    "message": "Some values are not valid.",
                    "details": details,
                }
            },
        )

    @app.exception_handler(DataError)
    async def _value_refused(request: Request, exc: DataError) -> JSONResponse:
        return _refused(request, exc, 422, "value_invalid", VALUE_INVALID)

    @app.exception_handler(IntegrityError)
    async def _write_refused(request: Request, exc: IntegrityError) -> JSONResponse:
        return _refused(request, exc, 409, "conflict", WRITE_CONFLICT)

    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        """Liveness: the process answers. It does not touch the database, so a database outage
        takes instances out of rotation (readyz) without restarting them."""
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", tags=["health"])
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: the database answers within READY_TIMEOUT seconds.

        The cache is reported but never fails the check: without it answers come from the
        database, so a Redis outage must not take instances out of rotation."""
        db: Database = request.app.state.container.db
        cache = request.app.state.container.cache
        cache_status = "off" if cache.kind == "off" else ("ok" if await cache.ping() else "unreachable")
        try:
            async with asyncio.timeout(READY_TIMEOUT):
                async with db.engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
        except (TimeoutError, OSError, DBAPIError) as exc:
            logger.warning(
                "readiness check failed: %s",
                type(exc).__name__,
                extra={"event": "health.not_ready", "reason": type(exc).__name__},
            )
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unavailable",
                    "database": "unreachable",
                    "cache": cache_status,
                    "version": __version__,
                },
            )
        return JSONResponse({"status": "ok", "database": "ok", "cache": cache_status, "version": __version__})

    app.include_router(router)
    app.include_router(post_call_router)
    app.include_router(mvp_router)
    app.include_router(agent_router)
    app.include_router(conversation_router)
    app.include_router(contact_router)
    app.include_router(agent_webhooks)
    app.include_router(phone_router)
    app.include_router(phone_webhooks)
    app.include_router(growth_router)
    app.include_router(growth_public)
    app.include_router(data_access_router)
    app.include_router(data_router)
    app.include_router(platform_router)
    return app
