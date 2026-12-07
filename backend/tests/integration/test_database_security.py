"""The database itself enforces tenant isolation and append-only history, whatever the application does."""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, ProgrammingError

from reachloop.db.models import AuditEvent, Campaign, CampaignVersion, Contact, OptOut
from reachloop.db.session import Database
from reachloop.security.crypto import hash_api_key
from tests.integration.conftest import APP_URL, alembic_config

pytestmark = pytest.mark.integration


def test_models_and_migrations_agree(migrated):
    command.check(alembic_config())  # raises if autogenerate would emit any operation


def _contact(workspace_id: uuid.UUID, name: str) -> Contact:
    return Contact(
        workspace_id=workspace_id,
        phone_ciphertext=b"x",
        phone_hash=uuid.uuid4().bytes,
        phone_last4="0000",
        name=name,
        subject_is_minor=True,
    )


@pytest.fixture
async def app_db(migrated):
    db = Database(APP_URL, pool_size=2)
    yield db
    await db.dispose()


@pytest.fixture
async def two_workspaces(new_workspace, admin_db):
    a, _ = await new_workspace("School A")
    b, _ = await new_workspace("School B")
    for workspace_id, name in ((a, "Parent of A"), (b, "Parent of B")):
        async with admin_db.tenant(workspace_id) as session:
            session.add(_contact(workspace_id, name))
    return a, b


async def test_each_workspace_sees_only_its_own_rows(app_db, two_workspaces):
    a, b = two_workspaces
    async with app_db.tenant(a) as session:
        names = set(await session.scalars(select(Contact.name)))
        workspaces = set(await session.scalars(select(text("id")).select_from(text("workspaces"))))
    assert names == {"Parent of A"}
    assert workspaces == {a}
    async with app_db.unscoped() as session:
        assert await session.scalar(select(func.count()).select_from(Contact)) == 0


async def test_writing_into_another_workspace_is_refused(app_db, two_workspaces):
    a, b = two_workspaces
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_db.tenant(a) as session:
            session.add(_contact(b, "Smuggled"))
    with pytest.raises(DBAPIError, match="row-level security"):
        async with app_db.tenant(a) as session:
            await session.execute(update(Contact).values(workspace_id=b))


async def test_child_rows_cannot_point_at_another_workspace(admin_db, two_workspaces):
    a, b = two_workspaces
    async with admin_db.tenant(b) as session:
        other_contact = await session.scalar(select(Contact.id))
    from reachloop.db.models import ConsentRecord

    with pytest.raises(DBAPIError, match="foreign key"):
        async with admin_db.tenant(a) as session:
            session.add(
                ConsentRecord(
                    workspace_id=a,
                    contact_id=other_contact,
                    channel="voice",
                    basis="enquiry",
                    source="test",
                    captured_at=func.now(),
                    proof_ref="test",
                )
            )


async def test_audit_events_and_campaign_versions_are_append_only(admin_db, app_db, new_workspace):
    workspace_id, _ = await new_workspace()
    async with admin_db.tenant(workspace_id) as session:
        campaign = Campaign(
            workspace_id=workspace_id,
            name="c",
            campaign_type="promotional",
            template_key="admissions",
            template_version="1.0.0",
            draft_spec={},
        )
        session.add(campaign)
        await session.flush()
        session.add(
            CampaignVersion(
                workspace_id=workspace_id,
                campaign_id=campaign.id,
                version=1,
                spec={},
                spec_sha256="0" * 64,
                template_key="admissions",
                template_version="1.0.0",
                published_by="test",
            )
        )
    # The application role has no UPDATE or DELETE privilege at all.
    for statement in (update(AuditEvent).values(action="x"), delete(CampaignVersion)):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with app_db.tenant(workspace_id) as session:
                await session.execute(statement)
    # Even the owner is stopped by the trigger.
    for statement in (
        update(AuditEvent).values(action="x"),
        delete(CampaignVersion),
        text("TRUNCATE audit_events"),
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with admin_db.tenant(workspace_id) as session:
                await session.execute(statement)


async def test_opt_outs_cannot_be_deleted_by_the_application(app_db, new_workspace):
    workspace_id, _ = await new_workspace()
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with app_db.tenant(workspace_id) as session:
            await session.execute(delete(OptOut))


async def test_api_keys_resolve_only_through_the_lookup_function(app_db, new_workspace, admin_db):
    workspace_id, key = await new_workspace()
    lookup = text("SELECT workspace_id, role FROM authenticate_api_key(:h)")
    async with app_db.unscoped() as session:
        row = (await session.execute(lookup, {"h": hash_api_key(key)})).one()
        assert (row.workspace_id, row.role) == (workspace_id, "owner")
        assert (await session.execute(lookup, {"h": hash_api_key(key + "x")})).first() is None
        # Without a workspace set, the table itself shows nothing.
        assert (await session.execute(text("SELECT count(*) FROM api_keys"))).scalar() == 0
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(
            text("UPDATE api_keys SET revoked_at = now() WHERE workspace_id = :w"), {"w": workspace_id}
        )
    async with app_db.unscoped() as session:
        assert (await session.execute(lookup, {"h": hash_api_key(key)})).first() is None
