"""Request and response bodies for runs, knowledge, visits, WhatsApp, credits and results."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from reachloop.knowledge.fact_sheet import Fact


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Runs -------------------------------------------------------------------------------------


class CampaignRunOut(_Out):
    id: UUID
    campaign_id: UUID
    campaign_version_id: UUID
    status: str
    started_by: str
    started_at: datetime
    paused_at: datetime | None
    pause_reason: str | None
    completed_at: datetime | None


class RunAction(BaseModel):
    reason: str = Field("paused_by_user", max_length=200)


# --- Knowledge --------------------------------------------------------------------------------


class KnowledgeSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class KnowledgeDocumentOut(_Out):
    id: UUID
    filename: str
    content_type: str | None
    size_bytes: int | None
    chunk_count: int
    created_at: datetime


class KnowledgeSetOut(_Out):
    id: UUID
    name: str
    version: int
    status: str
    embedding_model: str | None
    approved_by: str | None
    approved_at: datetime | None
    created_at: datetime


class KnowledgeSetDetail(KnowledgeSetOut):
    fact_sheet: dict[str, Any] | None
    documents: list[KnowledgeDocumentOut] = []


class FactSheetGenerate(BaseModel):
    institution_name: str = Field(min_length=1, max_length=200)


class FactSheetIn(BaseModel):
    facts: list[Fact] = Field(max_length=200)


class SearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=200)


class PassageOut(BaseModel):
    chunk_id: UUID
    document: str
    section: str | None
    content: str
    score: float


# --- Visits -----------------------------------------------------------------------------------


class VisitSlotIn(BaseModel):
    campaign_id: UUID | None = None
    label: str = Field("Campus visit", min_length=1, max_length=100)
    starts_at: datetime
    ends_at: datetime
    capacity: int = Field(10, ge=1, le=500)

    @model_validator(mode="after")
    def _check(self) -> VisitSlotIn:
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("give times with a UTC offset, e.g. 2026-12-12T10:00:00+05:30")
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class VisitSlotUpdate(BaseModel):
    status: Literal["open", "closed"] | None = None
    capacity: int | None = Field(None, ge=1, le=500)


class VisitSlotOut(_Out):
    id: UUID
    campaign_id: UUID | None
    label: str
    starts_at: datetime
    ends_at: datetime
    capacity: int
    booked: int
    status: str


class VisitBookingOut(_Out):
    id: UUID
    slot_id: UUID
    contact_id: UUID
    campaign_id: UUID | None
    call_attempt_id: UUID | None
    visitors: int
    status: str
    created_at: datetime


# --- WhatsApp ---------------------------------------------------------------------------------


class WhatsAppAccountIn(BaseModel):
    phone_number_id: str = Field(pattern=r"^\d{5,40}$")
    waba_id: str = Field(pattern=r"^\d{5,40}$")
    display_number: str = Field(min_length=8, max_length=20)
    access_token: str = Field(min_length=20, max_length=1000, repr=False)


class WhatsAppAccountOut(_Out):
    id: UUID
    phone_number_id: str
    waba_id: str
    display_number: str
    status: str
    updated_at: datetime


class TemplateSyncOut(BaseModel):
    added: int
    updated: int
    skipped: int


# --- Credits ----------------------------------------------------------------------------------


class CreditEntryOut(_Out):
    delta_inr: Decimal
    reason: str
    ref: str | None
    created_at: datetime


class CreditsOut(BaseModel):
    balance_inr: Decimal
    voice_rate_inr_per_minute: Decimal
    recent: list[CreditEntryOut]
