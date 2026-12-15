"""Integration fixtures: a freshly migrated reachloop_test database and an in-process API client.

Needs the PostgreSQL service from docker-compose; the tests skip when it is not reachable.
"""

from __future__ import annotations

import os
import socket
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from reachloop.api.app import build_container, create_app
from reachloop.api.deps import Container
from reachloop.config import Settings
from reachloop.db.session import Database
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.workspaces import create_workspace, issue_api_key
from tests.factories import NOW

ADMIN_URL = os.environ.get(
    "REACHLOOP_TEST_ADMIN_DATABASE_URL",
    "postgresql+asyncpg://reachloop:reachloop@localhost:5434/reachloop_test",
)
APP_URL = os.environ.get(
    "REACHLOOP_TEST_DATABASE_URL",
    "postgresql+asyncpg://reachloop_app:reachloop_app@localhost:5434/reachloop_test",
)
BACKEND = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.integration


def _reachable(url: str) -> bool:
    host_port = url.split("@", 1)[1].split("/", 1)[0]
    host, port = host_port.rsplit(":", 1)
    try:
        with socket.create_connection((host, int(port)), timeout=1):
            return True
    except OSError:
        return False


def alembic_config() -> Config:
    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["url"] = ADMIN_URL
    config.attributes["configure_logger"] = False
    return config


@pytest.fixture(scope="session")
def migrated() -> None:
    if not _reachable(ADMIN_URL):
        pytest.skip("PostgreSQL test database is not reachable; run `docker compose up -d postgres`")
    config = alembic_config()
    command.downgrade(config, "base")
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    # WhatsApp is pinned to recording mode and calling to no number, whatever the developer's .env
    # says: a test must never send from, sync templates of, or call from the real platform number.
    return Settings(
        platform_caller_number=None,
        platform_caller_declaration_ref=None,
        platform_caller_any_series=False,
        sarvam_agents_api_key=None,
        sarvam_org_id=None,
        sarvam_workspace_id=None,
        sarvam_app_id=None,
        sarvam_app_version=None,
        sarvam_connection_id=None,
        env="test",
        database_url=APP_URL,
        admin_database_url=ADMIN_URL,
        object_dir=tmp_path_factory.mktemp("objects"),
        phone_hash_key=os.environ["REACHLOOP_PHONE_HASH_KEY"],
        master_key=os.environ["REACHLOOP_MASTER_KEY"],
        whatsapp_mode="recording",
        whatsapp_phone_number_id=None,
        whatsapp_business_account_id=None,
        whatsapp_access_token=None,
        whatsapp_display_number=None,
        whatsapp_app_secret=None,
        whatsapp_verify_token=None,
        # The rule-only conversation; test_whatsapp_assistant.py turns the assistant on itself.
        whatsapp_assistant=False,
        # Tests fire requests faster than any client; the limiter has its own tests.
        rate_limit_per_minute=0,
        # Never the developer's Redis: tests that need a cache put their own in place.
        redis_url=None,
    )


@pytest.fixture(scope="session")
async def admin_db(migrated: None) -> AsyncIterator[Database]:
    db = Database(ADMIN_URL, pool_size=2)
    yield db
    await db.dispose()


@pytest.fixture(scope="session")
async def app_container(migrated: None, settings: Settings) -> AsyncIterator[Container]:
    container = build_container(settings)
    container.clock = lambda: NOW
    yield container
    await container.db.dispose()


@pytest.fixture(scope="session")
async def client(app_container: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(container=app_container)
    app.state.container = app_container  # ASGITransport does not run the lifespan
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


@pytest.fixture(autouse=True)
async def no_jobs_left_by_earlier_tests(admin_db: Database) -> None:
    """A runner works due jobs in every workspace, so a follow-up an earlier test left scheduled
    (most wait a while after the call) would run in, and be counted by, a later test whose clock
    moves past it. Retire them before each test."""
    async with admin_db.unscoped() as session:
        await session.execute(
            text(
                "UPDATE journey_jobs SET status = 'skipped', finished_at = now() "
                "WHERE status IN ('scheduled', 'running')"
            )
        )


NewWorkspace = Callable[..., Awaitable[tuple[uuid.UUID, str]]]


@pytest.fixture
def new_workspace(admin_db: Database, settings: Settings) -> NewWorkspace:
    """Create a workspace and return (workspace_id, owner API key)."""

    async def make(name: str = "Greenfield Academy", **kwargs) -> tuple[uuid.UUID, str]:
        async with admin_db.unscoped() as session:
            workspace = await create_workspace(
                session, LocalKeyWrapper(settings.master_key_bytes), name=name, **kwargs
            )
            key, _ = await issue_api_key(session, workspace.id, name="owner", role="owner")
        return workspace.id, key

    return make


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}
