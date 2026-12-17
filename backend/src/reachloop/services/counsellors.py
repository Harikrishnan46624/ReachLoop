"""Counsellors, and which of them owns a family.

A family belongs to at most one counsellor. Every task for the family goes to that counsellor:
a task created without one takes the contact's (database trigger tasks_inherit_counsellor). A new
hot lead with no counsellor is given to the active counsellor with the fewest open tasks, when the
workspace's growth settings allow it. A counsellor is deactivated, never deleted; their families and
open tasks are released so they can be given to someone else.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import ApiKey, Contact, Counsellor, Task
from reachloop.services.common import Actor, audit, conflict, invalid, not_found

OPEN_TASK = ("open", "acknowledged")


async def list_counsellors(session: AsyncSession) -> list[tuple[Counsellor, int, int]]:
    """Each counsellor with their families and open tasks."""
    families = (
        select(Contact.counsellor_id, func.count().label("n"))
        .where(Contact.counsellor_id.is_not(None))
        .group_by(Contact.counsellor_id)
        .subquery()
    )
    tasks = (
        select(Task.counsellor_id, func.count().label("n"))
        .where(Task.counsellor_id.is_not(None), Task.status.in_(OPEN_TASK))
        .group_by(Task.counsellor_id)
        .subquery()
    )
    rows = await session.execute(
        select(Counsellor, func.coalesce(families.c.n, 0), func.coalesce(tasks.c.n, 0))
        .outerjoin(families, families.c.counsellor_id == Counsellor.id)
        .outerjoin(tasks, tasks.c.counsellor_id == Counsellor.id)
        .order_by(Counsellor.active.desc(), Counsellor.name)
    )
    return [(c, int(f), int(t)) for c, f, t in rows.all()]


async def _check_key(session: AsyncSession, api_key_id: uuid.UUID | None) -> None:
    if api_key_id is None:
        return
    key = await session.get(ApiKey, api_key_id)
    if key is None or key.revoked_at is not None:
        raise invalid("api_key_unknown", "That console key does not exist or is revoked.")


async def create(
    session: AsyncSession, actor: Actor, workspace_id: uuid.UUID, *, name: str, api_key_id: uuid.UUID | None
) -> Counsellor:
    name = " ".join(name.split())
    if not name:
        raise invalid("name_required", "Give the counsellor a name.")
    if await session.scalar(select(Counsellor.id).where(func.lower(Counsellor.name) == name.lower())):
        raise conflict("counsellor_exists", "A counsellor with that name already exists.")
    await _check_key(session, api_key_id)
    counsellor = Counsellor(workspace_id=workspace_id, name=name[:100], api_key_id=api_key_id)
    session.add(counsellor)
    await session.flush()
    audit(
        session, workspace_id, actor, "counsellor.created", target_type="counsellor", target_id=counsellor.id
    )
    return counsellor


async def update_counsellor(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    counsellor_id: uuid.UUID,
    *,
    name: str | None,
    api_key_id: uuid.UUID | None,
    set_api_key: bool,
    active: bool | None,
) -> Counsellor:
    counsellor = await session.get(Counsellor, counsellor_id, with_for_update=True)
    if counsellor is None:
        raise not_found("Counsellor")
    if name is not None:
        name = " ".join(name.split())
        if not name:
            raise invalid("name_required", "Give the counsellor a name.")
        clash = await session.scalar(
            select(Counsellor.id).where(
                func.lower(Counsellor.name) == name.lower(), Counsellor.id != counsellor_id
            )
        )
        if clash:
            raise conflict("counsellor_exists", "A counsellor with that name already exists.")
        counsellor.name = name[:100]
    if set_api_key:
        await _check_key(session, api_key_id)
        counsellor.api_key_id = api_key_id
    if active is not None and active != counsellor.active:
        counsellor.active = active
        if not active:
            await release(session, counsellor_id)
    audit(
        session,
        workspace_id,
        actor,
        "counsellor.updated",
        target_type="counsellor",
        target_id=counsellor_id,
        data={"active": counsellor.active},
    )
    return counsellor


async def release(session: AsyncSession, counsellor_id: uuid.UUID) -> None:
    """Hand back a counsellor's families and open tasks, so others can take them."""
    await session.execute(
        update(Contact).where(Contact.counsellor_id == counsellor_id).values(counsellor_id=None)
    )
    await session.execute(
        update(Task)
        .where(Task.counsellor_id == counsellor_id, Task.status.in_(OPEN_TASK))
        .values(counsellor_id=None)
    )


async def assign(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    contact: Contact,
    counsellor_id: uuid.UUID | None,
) -> None:
    """Give the family, and their open tasks, to a counsellor (None: to nobody)."""
    if counsellor_id is not None:
        counsellor = await session.get(Counsellor, counsellor_id)
        if counsellor is None:
            raise not_found("Counsellor")
        if not counsellor.active:
            raise conflict("counsellor_inactive", "That counsellor is no longer active.")
    contact.counsellor_id = counsellor_id
    await session.execute(
        update(Task)
        .where(Task.contact_id == contact.id, Task.status.in_(OPEN_TASK))
        .values(counsellor_id=counsellor_id)
    )
    audit(
        session,
        workspace_id,
        actor,
        "contact.counsellor_assigned",
        target_type="contact",
        target_id=contact.id,
        data={"counsellor_id": str(counsellor_id) if counsellor_id else None},
    )


async def least_busy(session: AsyncSession) -> uuid.UUID | None:
    """The active counsellor with the fewest open tasks; ties go by name."""
    open_tasks = (
        select(func.count())
        .where(Task.counsellor_id == Counsellor.id, Task.status.in_(OPEN_TASK))
        .correlate(Counsellor)
        .scalar_subquery()
    )
    return await session.scalar(
        select(Counsellor.id)
        .where(Counsellor.active.is_(True))
        .order_by(open_tasks, Counsellor.name)
        .limit(1)
    )


async def for_key(session: AsyncSession, api_key_id: uuid.UUID) -> Counsellor | None:
    """The counsellor who signs in with this console key, if any."""
    return await session.scalar(select(Counsellor).where(Counsellor.api_key_id == api_key_id))
