"""The data API's public contract (/v1/data).

These models are what workspaces' own systems code against, so they change only by addition within
v1: a new optional field or a new event type may appear; nothing is renamed, retyped or removed.
They are kept apart from the console's schemas so a console change cannot alter this contract.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    """One page of a list. Pass `next_cursor` back as `cursor` for the next page."""

    object: Literal["list"] = "list"
    data: list[T]
    has_more: bool = Field(description="True when another page is ready now.")
    next_cursor: str | None = Field(description="Opaque. None when this was the last page.")


class KeyInfo(BaseModel):
    object: Literal["data_key"] = "data_key"
    id: UUID
    name: str
    purpose: str
    scopes: list[str]
    expires_at: datetime
    workspace_id: UUID
    workspace_name: str


class CampaignData(_Out):
    object: Literal["campaign"] = "campaign"
    id: UUID
    name: str
    type: str = Field(description="promotional or service")
    status: str = Field(description="draft, published, running, paused, completed or archived")
    template_key: str
    created_at: datetime
    updated_at: datetime


class ContactData(BaseModel):
    object: Literal["contact"] = "contact"
    id: UUID
    name: str | None
    phone_masked: str = Field(description="Always present, e.g. +91 ******3210.")
    phone_last4: str
    phone: str | None = Field(
        None,
        description=("E.164. Only with the contacts:phone scope, and never for a contact who opted out."),
    )
    language: str | None
    subject_is_minor: bool = Field(description="The person the enquiry is about is under 18.")
    enquiry_at: datetime | None
    enquiry_source: str | None
    fields: dict[str, Any] = Field(description="The extra columns of the uploaded list, as mapped.")
    opted_out: bool
    opted_out_at: datetime | None
    invalid_reason: str | None
    created_at: datetime
    updated_at: datetime


class EnrolmentData(_Out):
    """One contact's progress in one campaign."""

    object: Literal["enrolment"] = "enrolment"
    id: UUID
    campaign_id: UUID
    contact_id: UUID
    status: str = Field(description="pending, in_progress, done or stopped")
    attempts: int
    last_attempt_at: datetime | None
    callback_at: datetime | None = Field(description="A time the person asked to be called back at.")
    final_outcome: str | None
    created_at: datetime
    updated_at: datetime


class OutcomeData(BaseModel):
    """What the call came to. After a human review, the reviewer's correction."""

    label: str
    sub_label: str
    summary: str
    next_action: str
    fields: dict[str, Any]
    language: str | None
    confidence: Decimal | None = Field(description="The model's confidence; None once a person reviewed it.")
    status: str = Field(description="valid, needs_review or reviewed")
    reviewed_at: datetime | None
    analysed_at: datetime


class CallData(BaseModel):
    object: Literal["call"] = "call"
    id: UUID
    campaign_id: UUID
    contact_id: UUID
    direction: str = Field(description="outbound or inbound")
    attempt_no: int
    result: str | None = Field(
        description="How the call ended, e.g. connected, no_answer, busy. None while in progress."
    )
    started_at: datetime | None
    answered_at: datetime | None
    ended_at: datetime | None
    duration_seconds: int | None
    cost_inr: Decimal | None
    has_transcript: bool
    outcome: OutcomeData | None
    created_at: datetime


class TranscriptTurn(BaseModel):
    speaker: str = Field(description="agent or caller")
    text: str
    language: str | None
    started_at: datetime | None


class TranscriptData(BaseModel):
    object: Literal["transcript"] = "transcript"
    call_id: UUID
    started_at: datetime
    ended_at: datetime
    opening_language: str
    end_reason: str | None
    turns: list[TranscriptTurn]


class MessageData(_Out):
    object: Literal["message"] = "message"
    id: UUID
    contact_id: UUID
    campaign_id: UUID | None
    channel: str
    kind: str = Field(description="template (paid) or session (free, inside the 24-hour window)")
    template_name: str
    template_language: str | None
    status: str = Field(description="queued, sent, delivered, read, replied or failed")
    error: str | None
    cost_inr: Decimal | None
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None
    replied_at: datetime | None
    created_at: datetime
    updated_at: datetime


class VisitSlotData(BaseModel):
    id: UUID
    label: str
    starts_at: datetime
    ends_at: datetime


class VisitData(BaseModel):
    object: Literal["visit"] = "visit"
    id: UUID
    contact_id: UUID
    campaign_id: UUID | None
    call_id: UUID | None = Field(description="The call it was booked on; None when booked on WhatsApp.")
    visitors: int
    status: str = Field(description="booked or cancelled")
    slot: VisitSlotData
    created_at: datetime


class EventObject(BaseModel):
    object: str = Field(description="contact, enrolment, call or visit")
    id: UUID
    url: str = Field(description="Where to fetch it, relative to the API's base URL.")


class EventData(BaseModel):
    object: Literal["event"] = "event"
    id: str = Field(description="evt_<n>. The same id a webhook carries in ReachLoop-Event-Id.")
    type: str
    created_at: datetime
    data: EventObject


class EventPage(Page[EventData]):
    next_cursor: str | None = Field(
        description="Always set: keep it and pass it back as `cursor`, even when this page was empty."
    )


class FeedStart(BaseModel):
    object: Literal["cursor"] = "cursor"
    cursor: str = Field(
        description="The current end of the feed. Take it before a backfill, then follow from it."
    )


class EventTypeInfo(BaseModel):
    type: str
    scope: str
    description: str
