"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from reachloop import __version__
from reachloop.api.deps import Container
from reachloop.api.routes import router
from reachloop.config import Settings, get_settings
from reachloop.db.session import Database
from reachloop.domain.campaigns.templates import template_registry
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import KeyRing, ServiceError
from reachloop.services.contact_imports import ContactImportService
from reachloop.services.workspaces import TableDndRegistry
from reachloop.storage.objects import LocalObjectStore


def build_container(settings: Settings) -> Container:
    if settings.env == "prod":
        # Production wraps keys with a cloud KMS and stores objects in a Mumbai bucket;
        # both adapters arrive before the pilot. Refuse to start rather than run on dev stand-ins.
        raise RuntimeError("Production key management and object storage are not configured yet.")
    keyring = KeyRing(LocalKeyWrapper(settings.master_key_bytes))
    templates = template_registry()
    return Container(
        settings=settings,
        db=Database(settings.database_url),
        keyring=keyring,
        templates=templates,
        campaigns=CampaignService(templates),
        imports=ContactImportService(
            settings, keyring, LocalObjectStore(settings.object_dir), TableDndRegistry()
        ),
    )


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or build_container(settings or get_settings())
        try:
            yield
        finally:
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
    return app
