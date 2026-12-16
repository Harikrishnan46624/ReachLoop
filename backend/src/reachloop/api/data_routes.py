"""The data API: read-only access for a workspace's own systems (CRM, ERP, warehouse), with a data key.

Every route needs a data key (rld_...) holding the scope it names; console keys are refused. Lists
page with an opaque cursor; the event feed says what changed since. See DOCS/guides/data-api.md.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from reachloop.api.data_schemas import (
    CallData,
    CampaignData,
    ContactData,
    EnrolmentData,
    EventData,
    EventObject,
    EventPage,
    EventTypeInfo,
    FeedStart,
    KeyInfo,
    MessageData,
    Page,
    TranscriptData,
    VisitData,
)
from reachloop.api.deps import DataContext, authenticate_data, require_scope
from reachloop.db.models import (
    ApiKey,
    CallAttempt,
    Campaign,
    CampaignContact,
    Contact,
    Message,
    VisitBooking,
    Workspace,
)
from reachloop.services import data_api
from reachloop.services.common import ServiceError, audit, invalid, not_found
from reachloop.services.data_api import DEFAULT_LIMIT, MAX_LIMIT, finish_page, page_query, parse_ids
from reachloop.services.data_events import (
    EVENT_DESCRIPTIONS,
    EVENT_TYPES,
    OBJECT_PATHS,
    FeedCursor,
    event_types_for,
    feed_start,
    public_event_id,
    read_feed,
)

router = APIRouter(prefix="/v1/data", tags=["data API"])

AnyKey = Annotated[DataContext, Depends(require_scope())]
Campaigns = Annotated[DataContext, Depends(require_scope("campaigns:read"))]
Contacts = Annotated[DataContext, Depends(require_scope("contacts:read"))]
Calls = Annotated[DataContext, Depends(require_scope("calls:read"))]
Transcripts = Annotated[DataContext, Depends(require_scope("calls:read", "transcripts:read"))]
Messages = Annotated[DataContext, Depends(require_scope("messages:read"))]
Visits = Annotated[DataContext, Depends(require_scope("visits:read"))]

Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT, description="Items per page.")]
Cursor = Annotated[str | None, Query(max_length=400, description="next_cursor from the previous page.")]
CreatedAfter = Annotated[datetime | None, Query(description="Only items created after this time (ISO 8601).")]
Ids = Annotated[str | None, Query(max_length=4000, description="Up to 100 comma-separated ids.")]


def _withheld(what: str) -> ServiceError:
    return ServiceError("withheld", f"{what} is withheld: the contact opted out.", status=403)


@router.get("/key", response_model=KeyInfo, summary="The calling key: its scopes, purpose and expiry")
async def whoami(ctx: AnyKey) -> KeyInfo:
    async with ctx.session() as session:
        key = await session.get(ApiKey, ctx.principal.api_key_id)
        workspace = await session.get(Workspace, ctx.workspace_id)
    if key is None or workspace is None or key.expires_at is None:
        raise not_found("Key")
    return KeyInfo(
        id=key.id,
        name=key.name,
        purpose=key.purpose or "",
        scopes=list(key.scopes),
        expires_at=key.expires_at,
        workspace_id=workspace.id,
        workspace_name=workspace.name,
    )


# --- Campaigns ----------------------------------------------------------------------------------


@router.get("/campaigns", response_model=Page[CampaignData], summary="Campaigns, oldest first")
async def list_campaigns(
    ctx: Campaigns, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None, created_after: CreatedAfter = None
) -> Page[CampaignData]:
    query = page_query(
        select(Campaign),
        Campaign.created_at,
        Campaign.id,
        cursor=cursor,
        created_after=created_after,
        limit=limit,
    )
    async with ctx.session() as session:
        rows = (await session.scalars(query)).all()
    items, next_cursor, more = finish_page(rows, limit, lambda c: (c.created_at, c.id))
    return Page(
        data=[
            CampaignData(
                id=c.id,
                name=c.name,
                type=c.campaign_type,
                status=c.status,
                template_key=c.template_key,
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
            for c in items
        ],
        has_more=more,
        next_cursor=next_cursor,
    )


# --- Contacts and enrolments --------------------------------------------------------------------


async def _contacts_page(ctx: DataContext, rows: list[Contact]) -> list[ContactData]:
    """Shape contacts; with contacts:phone, decrypt numbers and audit that they were read."""
    if not ctx.can("contacts:phone"):
        return [data_api.contact_data(c, None) for c in rows]
    async with ctx.session() as session:
        cipher = await ctx.container.keyring.cipher(session, ctx.workspace_id)
        items = [data_api.contact_data(c, cipher) for c in rows]
        shown = sum(1 for item in items if item.phone is not None)
        if shown:
            audit(
                session,
                ctx.workspace_id,
                ctx.principal.actor,
                "data_api.phones_read",
                target_type="api_key",
                target_id=ctx.principal.api_key_id,
                data={"count": shown, "contact_ids": [str(i.id) for i in items if i.phone is not None][:100]},
            )
    return items


@router.get(
    "/contacts",
    response_model=Page[ContactData],
    summary="Contacts, oldest first; full phone numbers only with contacts:phone",
)
async def list_contacts(
    ctx: Contacts,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    created_after: CreatedAfter = None,
    ids: Ids = None,
) -> Page[ContactData]:
    query = select(Contact)
    wanted = parse_ids(ids)
    if wanted is not None:
        query = query.where(Contact.id.in_(wanted))
    query = page_query(
        query, Contact.created_at, Contact.id, cursor=cursor, created_after=created_after, limit=limit
    )
    async with ctx.session() as session:
        rows = list((await session.scalars(query)).all())
    items, next_cursor, more = finish_page(rows, limit, lambda c: (c.created_at, c.id))
    return Page(data=await _contacts_page(ctx, items), has_more=more, next_cursor=next_cursor)


@router.get("/contacts/{contact_id}", response_model=ContactData, summary="One contact")
async def get_contact(contact_id: UUID, ctx: Contacts) -> ContactData:
    async with ctx.session() as session:
        contact = await session.get(Contact, contact_id)
    if contact is None:
        raise not_found("Contact")
    return (await _contacts_page(ctx, [contact]))[0]


@router.get(
    "/enrolments",
    response_model=Page[EnrolmentData],
    summary="Each contact's progress in each campaign, oldest first",
)
async def list_enrolments(
    ctx: Contacts,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    created_after: CreatedAfter = None,
    campaign_id: UUID | None = None,
    contact_id: UUID | None = None,
    ids: Ids = None,
) -> Page[EnrolmentData]:
    query = select(CampaignContact)
    if campaign_id is not None:
        query = query.where(CampaignContact.campaign_id == campaign_id)
    if contact_id is not None:
        query = query.where(CampaignContact.contact_id == contact_id)
    wanted = parse_ids(ids)
    if wanted is not None:
        query = query.where(CampaignContact.id.in_(wanted))
    query = page_query(
        query,
        CampaignContact.created_at,
        CampaignContact.id,
        cursor=cursor,
        created_after=created_after,
        limit=limit,
    )
    async with ctx.session() as session:
        rows = (await session.scalars(query)).all()
    items, next_cursor, more = finish_page(rows, limit, lambda e: (e.created_at, e.id))
    return Page(data=[EnrolmentData.model_validate(e) for e in items], has_more=more, next_cursor=next_cursor)


@router.get("/enrolments/{enrolment_id}", response_model=EnrolmentData, summary="One enrolment")
async def get_enrolment(enrolment_id: UUID, ctx: Contacts) -> EnrolmentData:
    async with ctx.session() as session:
        enrolment = await session.get(CampaignContact, enrolment_id)
    if enrolment is None:
        raise not_found("Enrolment")
    return EnrolmentData.model_validate(enrolment)


# --- Calls --------------------------------------------------------------------------------------


@router.get("/calls", response_model=Page[CallData], summary="Calls with their outcomes, oldest first")
async def list_calls(
    ctx: Calls,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    created_after: CreatedAfter = None,
    campaign_id: UUID | None = None,
    contact_id: UUID | None = None,
    ids: Ids = None,
) -> Page[CallData]:
    query = data_api.calls_query()
    if campaign_id is not None:
        query = query.where(CallAttempt.campaign_id == campaign_id)
    if contact_id is not None:
        query = query.where(CallAttempt.contact_id == contact_id)
    wanted = parse_ids(ids)
    if wanted is not None:
        query = query.where(CallAttempt.id.in_(wanted))
    query = page_query(
        query, CallAttempt.created_at, CallAttempt.id, cursor=cursor, created_after=created_after, limit=limit
    )
    async with ctx.session() as session:
        rows = (await session.execute(query)).all()
    items, next_cursor, more = finish_page(rows, limit, lambda r: (r[0].created_at, r[0].id))
    return Page(
        data=[data_api.call_data(a, o, t) for a, o, t in items], has_more=more, next_cursor=next_cursor
    )


@router.get("/calls/{call_id}", response_model=CallData, summary="One call and its outcome")
async def get_call(call_id: UUID, ctx: Calls) -> CallData:
    async with ctx.session() as session:
        row = (await session.execute(data_api.calls_query().where(CallAttempt.id == call_id))).first()
    if row is None:
        raise not_found("Call")
    return data_api.call_data(*row)


@router.get(
    "/calls/{call_id}/transcript",
    response_model=TranscriptData,
    summary="What was said on the call; needs transcripts:read; every read is audited",
    responses={403: {"description": "The key lacks the scope, or the contact opted out."}},
)
async def get_call_transcript(call_id: UUID, ctx: Transcripts) -> TranscriptData:
    async with ctx.session() as session:
        attempt = await session.get(CallAttempt, call_id)
        if attempt is None:
            raise not_found("Call")
        if await data_api.contact_opted_out(session, attempt.contact_id):
            raise _withheld("The transcript")
        transcript = await ctx.container.calls.load_transcript(session, attempt)
        audit(
            session,
            ctx.workspace_id,
            ctx.principal.actor,
            "data_api.transcript_read",
            target_type="call_attempt",
            target_id=call_id,
        )
    return data_api.transcript_data(call_id, transcript)


# --- Messages and visits ------------------------------------------------------------------------


@router.get(
    "/messages", response_model=Page[MessageData], summary="WhatsApp messages' delivery status, oldest first"
)
async def list_messages(
    ctx: Messages,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    created_after: CreatedAfter = None,
    campaign_id: UUID | None = None,
    contact_id: UUID | None = None,
) -> Page[MessageData]:
    query = select(Message)
    if campaign_id is not None:
        query = query.where(Message.campaign_id == campaign_id)
    if contact_id is not None:
        query = query.where(Message.contact_id == contact_id)
    query = page_query(
        query, Message.created_at, Message.id, cursor=cursor, created_after=created_after, limit=limit
    )
    async with ctx.session() as session:
        rows = (await session.scalars(query)).all()
    items, next_cursor, more = finish_page(rows, limit, lambda m: (m.created_at, m.id))
    return Page(data=[MessageData.model_validate(m) for m in items], has_more=more, next_cursor=next_cursor)


@router.get("/visits", response_model=Page[VisitData], summary="Campus visit bookings, oldest first")
async def list_visits(
    ctx: Visits,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    created_after: CreatedAfter = None,
    campaign_id: UUID | None = None,
    contact_id: UUID | None = None,
    ids: Ids = None,
) -> Page[VisitData]:
    query = data_api.visits_query()
    if campaign_id is not None:
        query = query.where(VisitBooking.campaign_id == campaign_id)
    if contact_id is not None:
        query = query.where(VisitBooking.contact_id == contact_id)
    wanted = parse_ids(ids)
    if wanted is not None:
        query = query.where(VisitBooking.id.in_(wanted))
    query = page_query(
        query,
        VisitBooking.created_at,
        VisitBooking.id,
        cursor=cursor,
        created_after=created_after,
        limit=limit,
    )
    async with ctx.session() as session:
        rows = (await session.execute(query)).all()
    items, next_cursor, more = finish_page(rows, limit, lambda r: (r[0].created_at, r[0].id))
    return Page(data=[data_api.visit_data(b, s) for b, s in items], has_more=more, next_cursor=next_cursor)


@router.get("/visits/{visit_id}", response_model=VisitData, summary="One visit booking")
async def get_visit(visit_id: UUID, ctx: Visits) -> VisitData:
    async with ctx.session() as session:
        row = (await session.execute(data_api.visits_query().where(VisitBooking.id == visit_id))).first()
    if row is None:
        raise not_found("Visit")
    return data_api.visit_data(*row)


# --- The event feed -----------------------------------------------------------------------------


@router.get(
    "/events",
    response_model=EventPage,
    summary="What changed, in commit order; only the event types the key's scopes cover",
)
async def list_events(
    ctx: AnyKey,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
    created_after: CreatedAfter = None,
    types: Annotated[str | None, Query(max_length=600, description="Comma-separated event types.")] = None,
) -> EventPage:
    allowed = event_types_for(ctx.scopes)
    if types is not None:
        asked = [t.strip() for t in types.split(",") if t.strip()]
        unknown = [t for t in asked if t not in EVENT_TYPES]
        if unknown:
            raise invalid("event_types_invalid", "Unknown event types.", [t[:40] for t in unknown][:20])
        allowed = [t for t in allowed if t in asked]
    after = FeedCursor.decode(cursor) if cursor else None
    async with ctx.session() as session:
        if after is None and created_after is None:
            # A first read starts from the oldest event still kept.
            after = FeedCursor(0, 0)
        events, next_cursor, more = await read_feed(
            session, types=allowed, after=after, created_after=created_after, limit=limit
        )
        if next_cursor is None:
            next_cursor = await feed_start(session)
    return EventPage(
        data=[
            EventData(
                id=public_event_id(e.id),
                type=e.type,
                created_at=e.created_at,
                data=EventObject(
                    object=e.object_type,
                    id=e.object_id,
                    url=OBJECT_PATHS[e.object_type].format(id=e.object_id),
                ),
            )
            for e in events
        ],
        has_more=more,
        next_cursor=next_cursor.encode(),
    )


@router.get("/events/start", response_model=FeedStart, summary="A cursor at the current end of the feed")
async def events_start(ctx: AnyKey) -> FeedStart:
    async with ctx.session() as session:
        start = await feed_start(session)
    return FeedStart(cursor=start.encode())


@router.get(
    "/event-types", response_model=list[EventTypeInfo], summary="Every event type and the scope it needs"
)
async def event_types(_: Annotated[object, Depends(authenticate_data)]) -> list[EventTypeInfo]:
    return [EventTypeInfo(type=t, scope=s, description=EVENT_DESCRIPTIONS[t]) for t, s in EVENT_TYPES.items()]
