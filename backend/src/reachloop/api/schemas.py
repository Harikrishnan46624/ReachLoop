"""Request and response bodies of the v1 API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from reachloop.domain.campaigns.spec import TemplateCategory
from reachloop.domain.compliance.rules import CallerIdSeries

# A name people give something: spaces around it are dropped, and spaces alone are no name.
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --- Templates -------------------------------------------------------------------------------


class TemplateSummary(BaseModel):
    key: str
    version: str
    title: str
    description: str


class TemplateDetail(TemplateSummary):
    spec: dict[str, Any]


# --- Campaigns -------------------------------------------------------------------------------


class CampaignCreate(BaseModel):
    name: Name
    template_key: str = "admissions"
    template_version: str | None = None


class DraftUpdate(BaseModel):
    revision: int = Field(description="The draft_revision you edited; a stale value is rejected.")
    changes: dict[str, Any] = Field(description="Top-level spec parts to replace, e.g. institution_name.")


class CampaignSummary(_Out):
    id: UUID
    name: str
    campaign_type: str
    template_key: str
    template_version: str
    status: str
    draft_revision: int
    current_version: int | None
    created_at: datetime
    updated_at: datetime


class CampaignDetail(CampaignSummary):
    draft_spec: dict[str, Any]


class CampaignVersionOut(_Out):
    id: UUID
    campaign_id: UUID
    version: int
    spec: dict[str, Any]
    spec_sha256: str
    template_key: str
    template_version: str
    published_by: str
    published_at: datetime


# --- Contact imports -------------------------------------------------------------------------


class FieldOut(BaseModel):
    key: str
    label: str
    type: str
    required: bool


class ContactImportOut(_Out):
    id: UUID
    campaign_id: UUID
    filename: str
    status: str
    row_count: int
    headers: list[str]
    suggested_mapping: dict[str, str | None]
    mapping: dict[str, str | None] | None
    report: dict[str, Any] | None
    created_at: datetime
    committed_at: datetime | None
    fields: list[FieldOut] | None = None


class ContactImportSummary(BaseModel):
    """One upload in a campaign's list, without its column mapping or row problems."""

    id: UUID
    filename: str
    status: str
    row_count: int
    created_at: datetime
    committed_at: datetime | None
    added_to_campaign: int | None = None
    rejected: int | None = None


class CampaignContactsOut(BaseModel):
    total_contacts: int = Field(description="Contacts in the campaign, from every upload together.")
    imports: list[ContactImportSummary] = Field(description="Uploads, newest first.")


class ContactImportCommit(BaseModel):
    mapping: dict[str, str | None] = Field(
        description="Field key to column header; null leaves a field empty."
    )
    keep_unmapped_columns: bool = Field(
        False, description="Keep columns that map to no field. Off by default to keep only what calls need."
    )
    stated_enquiry_date: date | None = Field(
        None,
        description=(
            "The enquiry date for rows without one, as the uploader states it; recorded as such in the "
            "consent proof. Rows with neither are added but not called by a promotional campaign."
        ),
    )


# --- Workspace, caller IDs, WhatsApp templates, opt-outs -------------------------------------


class WorkspaceOut(_Out):
    id: UUID
    name: str
    plan: str
    regulated_entity: bool
    a2p_declaration_ref: str | None


class WorkspaceUpdate(BaseModel):
    a2p_declaration_ref: str | None = Field(None, max_length=200)


class CallerIdIn(BaseModel):
    number: str = Field(max_length=30)
    series: CallerIdSeries
    trunk_ref: str | None = Field(None, max_length=100)
    declaration_ref: str | None = Field(None, max_length=200)
    declared_at: datetime | None = None


class CallerIdOut(_Out):
    id: UUID
    number_e164: str
    series: str
    trunk_ref: str | None
    declaration_ref: str | None
    declared_at: datetime | None
    status: str
    created_at: datetime


class PlatformCallerIdOut(BaseModel):
    """The platform's calling number. A campaign that attaches no caller ID of its own calls from it."""

    number_e164: str | None  # None while the platform has no calling number set up
    series: str | None  # "140" or "1600"; None for a number in neither series
    declared: bool
    any_series: bool  # True: calls for every campaign type whatever its series
    trunks_configured: bool  # False while the platform has no Sarvam calling connection to call on


class WhatsAppTemplateIn(BaseModel):
    category: TemplateCategory
    status: Literal["pending", "approved", "rejected", "paused"]
    provider_template_id: str | None = Field(None, max_length=100)


class WhatsAppTemplateOut(_Out):
    id: UUID
    name: str
    language: str
    category: str
    status: str
    provider_template_id: str | None
    updated_at: datetime


class OptOutIn(BaseModel):
    phone: str = Field(max_length=30)
    source: Literal["call", "whatsapp", "sms", "email", "api"] = "api"
    reason: str | None = Field(None, max_length=200)


class OptOutOut(BaseModel):
    id: UUID
    source: str
    created_at: datetime
    created: bool = Field(description="False if the number was already opted out.")


# --- Calls, outcomes, review and tasks -------------------------------------------------------


class OutcomeOut(_Out):
    id: UUID
    call_attempt_id: UUID
    label: str
    sub_label: str
    confidence: float
    language: str | None
    fields: dict[str, Any]
    summary: str
    next_action: str
    validation_status: str
    model_id: str
    prompt_version: str
    analysis: dict[str, Any] = Field(description="How the answer was produced: conflicts, errors, cost.")
    review_label: str | None
    review: dict[str, Any] | None
    reviewed_by: str | None
    reviewed_at: datetime | None
    actioned_at: datetime | None = Field(description="When the follow-up playbook was started.")
    created_at: datetime


class CallOut(_Out):
    id: UUID
    campaign_id: UUID
    campaign_version_id: UUID
    contact_id: UUID
    attempt_no: int
    band: str | None
    system_outcome: str | None
    sip_status: int | None
    amd_result: str | None
    started_at: datetime | None
    answered_at: datetime | None
    ended_at: datetime | None
    duration_seconds: int | None
    has_transcript: bool = False
    outcome: OutcomeOut | None = None


class ReviewItem(BaseModel):
    outcome: OutcomeOut
    campaign_id: UUID
    contact_id: UUID
    attempt_no: int


class ReviewIn(BaseModel):
    outcome: str = Field(max_length=40)
    sub_label: str = Field(max_length=40)
    next_action: str = Field(max_length=40)
    fields: dict[str, Any] | None = Field(None, description="Corrected fields; omit to keep the model's.")
    summary: str | None = Field(None, max_length=1000)
    language: str | None = Field(None, max_length=10)
    note: str | None = Field(None, max_length=500, description="Why the label changed; kept for evaluation.")


class TaskOut(_Out):
    id: UUID
    contact_id: UUID
    contact_name: str | None = Field(None, description="Who the task is about, if the list gave a name.")
    contact_phone_masked: str | None = Field(None, description="Their phone, last 4 digits shown.")
    campaign_id: UUID | None
    outcome_id: UUID | None
    counsellor_id: UUID | None
    kind: str
    reason: str
    status: str
    due_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by: str | None
    completed_at: datetime | None
    completed_by: str | None
    created_at: datetime
