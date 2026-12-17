"""v1 routes for the post-call loop: call details, transcripts, the review queue and tasks."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from reachloop.api.deps import (
    ALL_ROLES,
    READ_TRANSCRIPTS,
    REVIEW_OUTCOMES,
    WORK_TASKS,
    RequestContext,
    require,
)
from reachloop.api.schemas import CallOut, OutcomeOut, ReviewIn, ReviewItem, TaskOut
from reachloop.db.models import CallAttempt, Outcome
from reachloop.services import counsellors, reviews
from reachloop.services.calls import has_transcript
from reachloop.services.common import audit, conflict, not_found

router = APIRouter(prefix="/v1")

Reader = Annotated[RequestContext, Depends(require(*ALL_ROLES))]
TranscriptReader = Annotated[RequestContext, Depends(require(*READ_TRANSCRIPTS))]
Reviewer = Annotated[RequestContext, Depends(require(*REVIEW_OUTCOMES))]
TaskWorker = Annotated[RequestContext, Depends(require(*WORK_TASKS))]


@router.get("/calls/{attempt_id}", response_model=CallOut, tags=["calls"])
async def get_call(attempt_id: UUID, ctx: Reader) -> CallOut:
    async with ctx.session() as session:
        attempt = await session.get(CallAttempt, attempt_id)
        if attempt is None:
            raise not_found("Call attempt")
        outcome = await session.scalar(select(Outcome).where(Outcome.call_attempt_id == attempt_id))
        transcript = await has_transcript(session, attempt_id)
    call = CallOut.model_validate(attempt)
    call.has_transcript = transcript
    call.outcome = OutcomeOut.model_validate(outcome) if outcome else None
    return call


@router.get(
    "/calls/{attempt_id}/transcript",
    tags=["calls"],
    summary="The call's transcript and tool log; every read is written to the audit log",
)
async def get_call_transcript(attempt_id: UUID, ctx: TranscriptReader) -> dict[str, Any]:
    async with ctx.session() as session:
        attempt = await session.get(CallAttempt, attempt_id)
        if attempt is None:
            raise not_found("Call attempt")
        transcript = await ctx.container.calls.load_transcript(session, attempt)
        audit(
            session,
            ctx.workspace_id,
            ctx.actor,
            "transcript.read",
            target_type="call_attempt",
            target_id=attempt_id,
        )
    return transcript.model_dump(mode="json")


@router.get(
    "/review-queue",
    response_model=list[ReviewItem],
    tags=["review"],
    summary="Outcomes waiting for a person, oldest first; their follow-ups wait too",
)
async def get_review_queue(
    ctx: Reviewer, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[ReviewItem]:
    async with ctx.session() as session:
        rows = await reviews.review_queue(session, limit=limit)
    return [
        ReviewItem(
            outcome=OutcomeOut.model_validate(outcome),
            campaign_id=attempt.campaign_id,
            contact_id=attempt.contact_id,
            attempt_no=attempt.attempt_no,
        )
        for outcome, attempt in rows
    ]


@router.post(
    "/outcomes/{outcome_id}/review",
    response_model=OutcomeOut,
    tags=["review"],
    summary="Record a human correction; starts the playbook if the outcome was waiting for review",
)
async def review_outcome(outcome_id: UUID, body: ReviewIn, ctx: Reviewer):
    async with ctx.session() as session:
        outcome = await reviews.submit_review(
            session,
            ctx.actor,
            ctx.workspace_id,
            outcome_id,
            correction=body.model_dump(exclude={"note"}),
            note=body.note,
            now=ctx.now(),
        )
    return outcome


@router.get("/tasks", response_model=list[TaskOut], tags=["tasks"])
async def get_tasks(
    ctx: TaskWorker,
    status: Literal["open", "acknowledged", "done", "cancelled"] | None = "open",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    counsellor_id: UUID | None = None,
    assigned: Annotated[
        Literal["mine", "unassigned"] | None,
        Query(description="mine: the counsellor linked to this key; unassigned: no counsellor yet"),
    ] = None,
):
    async with ctx.session() as session:
        if assigned == "mine":
            me = await counsellors.for_key(session, ctx.principal.api_key_id)
            if me is None:
                raise conflict(
                    "no_counsellor", "No counsellor is linked to this key; ask an admin to link it."
                )
            counsellor_id = me.id
        tasks = await reviews.list_tasks(
            session,
            status=status,
            limit=limit,
            counsellor_id=counsellor_id,
            unassigned=assigned == "unassigned",
        )
        return await reviews.task_views(session, tasks)


@router.post("/tasks/{task_id}/{action}", response_model=TaskOut, tags=["tasks"])
async def act_on_task(task_id: UUID, action: Literal["acknowledge", "complete"], ctx: TaskWorker):
    async with ctx.session() as session:
        task = await reviews.update_task(
            session, ctx.actor, ctx.workspace_id, task_id, action=action, now=ctx.now()
        )
        [view] = await reviews.task_views(session, [task])
    return view
