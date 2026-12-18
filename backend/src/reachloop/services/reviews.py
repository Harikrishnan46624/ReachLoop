"""Human review of call outcomes, and counsellor tasks.

Low-confidence or invalid outcomes wait in the review queue and trigger no follow-up until a
reviewer corrects them. Reviewers can also correct any outcome in the weekly sample; a
correction to an outcome whose playbook already ran is kept as evaluation data only, because
its messages have gone out.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.analysis.call_analyser import UNANALYSED
from reachloop.db.models import CallAttempt, Contact, Outcome, Task
from reachloop.domain.campaigns.outcome_schema import blank_fields, validate_outcome
from reachloop.services.calls import campaign_link, load_spec, masked_from_last4
from reachloop.services.common import Actor, audit, conflict, invalid, not_found
from reachloop.services.followup_plans import enqueue_playbook


async def review_queue(session: AsyncSession, *, limit: int = 50) -> list[tuple[Outcome, CallAttempt]]:
    rows = await session.execute(
        select(Outcome, CallAttempt)
        .join(CallAttempt, CallAttempt.id == Outcome.call_attempt_id)
        .where(Outcome.validation_status == "needs_review")
        .order_by(Outcome.created_at)
        .limit(limit)
    )
    return [(outcome, attempt) for outcome, attempt in rows.all()]


async def submit_review(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    outcome_id: uuid.UUID,
    *,
    correction: dict[str, Any],
    note: str | None,
    now: datetime,
) -> Outcome:
    outcome = await session.scalar(select(Outcome).where(Outcome.id == outcome_id).with_for_update())
    if outcome is None:
        raise not_found("Outcome")
    if outcome.validation_status == "reviewed":
        raise conflict("already_reviewed", "This outcome has been reviewed already.")
    attempt = await session.get(CallAttempt, outcome.call_attempt_id)
    assert attempt is not None
    _, spec = await load_spec(session, attempt.campaign_version_id)

    fields = correction["fields"] if correction.get("fields") is not None else outcome.fields
    if outcome.label == UNANALYSED:
        # There is no analyser answer to keep, so what the reviewer leaves out is left blank.
        fields = {**blank_fields(spec.outcome), **fields}

    candidate = {
        "outcome": correction["outcome"],
        "sub_label": correction["sub_label"],
        "confidence": 1.0,
        "language": correction.get("language") or outcome.language or "",
        "fields": fields,
        "summary": correction.get("summary") or outcome.summary,
        "next_action": correction["next_action"],
    }
    # Reviewers are held to the schema but not to the evidence rules: those guard against a
    # model inventing a booking, and a person may judge a lead hot on what was said.
    errors = validate_outcome(candidate, spec.outcome)
    if errors:
        raise invalid("review_invalid", "The correction does not fit the campaign's outcome schema.", errors)

    previous = (outcome.label, outcome.sub_label)
    outcome.review = {**{k: v for k, v in candidate.items() if k != "confidence"}, "note": note}
    outcome.review_label = candidate["outcome"]
    outcome.reviewed_by = actor.ref
    outcome.reviewed_at = now
    outcome.validation_status = "reviewed"
    # The review the call's task asked for is done.
    await session.execute(
        update(Task)
        .where(
            Task.outcome_id == outcome.id,
            Task.kind == "review",
            Task.status.in_(("open", "acknowledged")),
        )
        .values(status="done", completed_at=now, completed_by=actor.ref[:100])
    )

    actioned = outcome.actioned_at is None
    if actioned:
        link = await campaign_link(session, attempt.campaign_id, attempt.contact_id, for_update=True)
        link.final_outcome = candidate["outcome"]
        await enqueue_playbook(
            session,
            workspace_id=workspace_id,
            contact_id=attempt.contact_id,
            campaign_id=attempt.campaign_id,
            campaign_version_id=attempt.campaign_version_id,
            spec=spec,
            outcome=candidate["outcome"],
            sub_label=candidate["sub_label"],
            fields=candidate["fields"],
            recorded_at=now,
            source_key=str(outcome.id),
            outcome_id=outcome.id,
            call_attempt_id=attempt.id,
        )
        outcome.actioned_at = now
        if link.status == "in_progress":
            link.status = "done"

    audit(
        session,
        workspace_id,
        actor,
        "outcome.reviewed",
        target_type="outcome",
        target_id=outcome.id,
        reason=note,
        data={
            "from": "/".join(previous),
            "to": f"{candidate['outcome']}/{candidate['sub_label']}",
            "playbook_started": actioned,
        },
    )
    await session.flush()
    return outcome


# --- Tasks -----------------------------------------------------------------------------------


async def list_tasks(
    session: AsyncSession,
    *,
    status: str | None,
    limit: int = 100,
    counsellor_id: uuid.UUID | None = None,
    unassigned: bool = False,
) -> list[Task]:
    query = select(Task).order_by(Task.due_at).limit(limit)
    if status is not None:
        query = query.where(Task.status == status)
    if counsellor_id is not None:
        query = query.where(Task.counsellor_id == counsellor_id)
    elif unassigned:
        query = query.where(Task.counsellor_id.is_(None))
    return list(await session.scalars(query))


async def task_views(session: AsyncSession, tasks: list[Task]) -> list[dict[str, Any]]:
    """Tasks with the name and masked phone of the person each is about, so a counsellor sees
    who to help rather than an ID. Every role that works tasks may already read names."""
    ids = {task.contact_id for task in tasks}
    people: dict[uuid.UUID, tuple[str | None, str]] = {}
    if ids:
        rows = await session.execute(
            select(Contact.id, Contact.name, Contact.phone_last4).where(Contact.id.in_(ids))
        )
        people = {row.id: (row.name, masked_from_last4(row.phone_last4)) for row in rows}
    views = []
    for task in tasks:
        name, phone = people.get(task.contact_id, (None, None))
        views.append(
            {
                **{column.key: getattr(task, column.key) for column in Task.__table__.columns},
                "contact_name": name,
                "contact_phone_masked": phone,
            }
        )
    return views


async def update_task(
    session: AsyncSession,
    actor: Actor,
    workspace_id: uuid.UUID,
    task_id: uuid.UUID,
    *,
    action: str,
    now: datetime,
) -> Task:
    task = await session.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if task is None:
        raise not_found("Task")
    if action == "acknowledge":
        if task.status != "open":
            raise conflict("task_not_open", f"The task is {task.status}.")
        task.status, task.acknowledged_at, task.acknowledged_by = "acknowledged", now, actor.ref
    elif action == "complete":
        if task.status not in ("open", "acknowledged"):
            raise conflict("task_closed", f"The task is {task.status}.")
        if task.acknowledged_at is None:
            task.acknowledged_at, task.acknowledged_by = now, actor.ref
        task.status, task.completed_at, task.completed_by = "done", now, actor.ref
    else:
        raise invalid("task_action_unknown", f"Unknown task action {action!r}.")
    audit(session, workspace_id, actor, f"task.{action}d", target_type="task", target_id=task.id)
    return task
