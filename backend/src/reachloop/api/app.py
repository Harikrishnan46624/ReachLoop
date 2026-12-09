"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from reachloop import __version__
from reachloop.api.agent_routes import router as agent_router
from reachloop.api.agent_routes import webhooks as agent_webhooks
from reachloop.api.conversation_routes import router as conversation_router
from reachloop.api.deps import Container
from reachloop.api.mvp_routes import router as mvp_router
from reachloop.api.phone_routes import router as phone_router
from reachloop.api.phone_routes import webhooks as phone_webhooks
from reachloop.api.post_call_routes import router as post_call_router
from reachloop.api.routes import router
from reachloop.channels.sarvam_voice import SarvamVoiceClient
from reachloop.config import Settings, get_settings
from reachloop.db.session import Database
from reachloop.domain.campaigns.templates import template_registry
from reachloop.runtime import (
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
from reachloop.services.inbound import WhatsAppInbox
from reachloop.services.inbound_calls import InboundCallService
from reachloop.services.knowledge import KnowledgeService
from reachloop.services.test_calls import TestCallService
from reachloop.services.workspaces import TableDndRegistry
from reachloop.storage.objects import LocalObjectStore


def build_container(settings: Settings) -> Container:
    if settings.env == "prod":
        # Production wraps keys with a cloud KMS and stores objects in a Mumbai bucket;
        # both adapters arrive before the pilot. Refuse to start rather than run on dev stand-ins.
        raise RuntimeError("Production key management and object storage are not configured yet.")
    keyring = KeyRing(LocalKeyWrapper(settings.master_key_bytes))
    templates = template_registry()
    store = LocalObjectStore(settings.object_dir)
    db = Database(settings.database_url)
    calls = CallService(keyring, store)
    knowledge = KnowledgeService(
        keyring,
        store,
        build_embedder(settings),
        build_fact_sheet_extractor(settings, build_gateway(settings)),
        reranker=build_reranker(settings),
        max_upload_bytes=settings.max_upload_bytes,
    )
    campaigns = CampaignService(templates, platform_number=platform_number(settings))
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
        imports=ContactImportService(settings, keyring, store, TableDndRegistry()),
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
    )


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or build_container(settings or get_settings())
        try:
            yield
        finally:
            if app.state.container.dispatcher is not None:
                await app.state.container.dispatcher.close()
            await app.state.container.db.dispose()

    app = FastAPI(title="ReachLoop API", version=__version__, lifespan=lifespan)

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
        )

    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    app.include_router(router)
    app.include_router(post_call_router)
    app.include_router(mvp_router)
    app.include_router(agent_router)
    app.include_router(conversation_router)
    app.include_router(agent_webhooks)
    app.include_router(phone_router)
    app.include_router(phone_webhooks)
    return app
