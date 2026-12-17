"""Tables for every entity in the technical design.

Tenant safety comes from two mechanisms:
- Row-level security on workspace_id (set up in the migrations) confines every query the
  API makes to the caller's workspace.
- Child rows reference parents through composite (workspace_id, id) foreign keys, so a row
  can never point at another workspace's data, even though foreign-key checks bypass RLS.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    LargeBinary,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Embedding width for knowledge chunks. 1024 fits multilingual models such as BGE-M3;
# changing the embedding model to a different width needs a migration and a re-embed.
EMBEDDING_DIMENSIONS = 1024

ROLES = ("owner", "admin", "campaign_manager", "counsellor", "reviewer", "viewer")
CHANNELS = ("voice", "whatsapp", "sms", "email")


def _one_of(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(f"'{v}'" for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    # Fetch server-generated values (created_at, updated_at) with RETURNING on insert and update,
    # so objects stay readable after their transaction commits.
    __mapper_args__ = {"eager_defaults": True}

    type_annotation_map = {
        dict[str, Any]: JSONB,
        datetime: DateTime(timezone=True),
        uuid.UUID: PG_UUID(as_uuid=True),
        bytes: LargeBinary,
        Decimal: Numeric(14, 4),
    }


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4, server_default=func.gen_random_uuid())


def _workspace() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))


def _created() -> Mapped[datetime]:
    return mapped_column(server_default=func.now())


def _updated() -> Mapped[datetime]:
    return mapped_column(server_default=func.now(), onupdate=func.now())


def _tenant_fk(columns: list[str], parent: str, ondelete: str = "CASCADE") -> ForeignKeyConstraint:
    """(workspace_id, <parent>_id) -> parent(workspace_id, id)."""
    return ForeignKeyConstraint(
        ["workspace_id", *columns], [f"{parent}.workspace_id", f"{parent}.id"], ondelete=ondelete
    )


# --- Workspaces and access -------------------------------------------------------------------


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    plan: Mapped[str] = mapped_column(String(40), server_default="pilot")
    timezone: Mapped[str] = mapped_column(String(64), server_default="Asia/Kolkata")
    wrapped_data_key: Mapped[bytes]
    key_id: Mapped[str] = mapped_column(String(100))
    a2p_declaration_ref: Mapped[str | None] = mapped_column(String(200))
    regulated_entity: Mapped[bool] = mapped_column(server_default=text("false"))
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _created()


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _id()
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (CheckConstraint(_one_of("role", ROLES), name="role"),)

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = _created()


API_KEY_KINDS = ("console", "data")


class ApiKey(Base):
    """A console key signs in to the web console with a role. A data key reads only the data API
    (/v1/data), within its scopes, until it expires; it may be held to an IP allowlist."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(_one_of("role", ROLES), name="role"),
        CheckConstraint(_one_of("kind", API_KEY_KINDS), name="kind"),
        CheckConstraint(
            "kind <> 'data' OR (cardinality(scopes) > 0 AND purpose IS NOT NULL AND expires_at IS NOT NULL)",
            name="data_key",
        ),
        Index(None, "workspace_id", "kind"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(100))
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[bytes] = mapped_column(unique=True)
    role: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = _created()
    revoked_at: Mapped[datetime | None]
    kind: Mapped[str] = mapped_column(String(10), server_default="console")
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(40)), server_default=text("'{}'"))
    # Why the key exists (DPDP purpose limitation), shown wherever the key is listed.
    purpose: Mapped[str | None] = mapped_column(String(300))
    expires_at: Mapped[datetime | None]
    allowed_cidrs: Mapped[list[str]] = mapped_column(ARRAY(String(50)), server_default=text("'{}'"))
    last_used_at: Mapped[datetime | None]
    created_by: Mapped[str | None] = mapped_column(String(100))
    revoked_by: Mapped[str | None] = mapped_column(String(100))
    # Set on a support key: a short-lived owner key a platform admin opened this workspace with.
    platform_admin_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("platform_admins.id", ondelete="SET NULL")
    )


# --- Caller IDs and message templates --------------------------------------------------------


class CallerId(Base):
    __tablename__ = "caller_ids"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number_e164"),
        UniqueConstraint("workspace_id", "id"),
        CheckConstraint(_one_of("series", ("140", "1600")), name="series"),
        CheckConstraint(_one_of("status", ("active", "suspended")), name="status"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    number_e164: Mapped[str] = mapped_column(String(20))
    series: Mapped[str] = mapped_column(String(10))
    trunk_ref: Mapped[str | None] = mapped_column(String(100))
    declaration_ref: Mapped[str | None] = mapped_column(String(200))
    declared_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    created_at: Mapped[datetime] = _created()


class WhatsAppTemplateRecord(Base):
    """A workspace's WhatsApp template and its approval status at the provider."""

    __tablename__ = "whatsapp_templates"
    __table_args__ = (
        UniqueConstraint("workspace_id", "name", "language"),
        CheckConstraint(_one_of("category", ("utility", "marketing")), name="category"),
        CheckConstraint(_one_of("status", ("pending", "approved", "rejected", "paused")), name="status"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(100))
    language: Mapped[str] = mapped_column(String(10))
    category: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    provider_template_id: Mapped[str | None] = mapped_column(String(100))
    # Named variables in the approved body, from the provider. None: not synced yet.
    body_parameters: Mapped[list[str] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- Contacts, consent and opt-outs ----------------------------------------------------------


ADMISSION_STAGES = ("applied", "fee_paid", "joined", "lost")
LOST_REASONS = (
    "chose_other_institution",
    "fees",
    "distance",
    "course_unavailable",
    "not_eligible",
    "no_response",
    "other",
)
LEAD_TIERS = ("hot", "warm", "cold")


class Counsellor(Base):
    """A person on the admissions team who works leads. Signs in with their own console key when
    `api_key_id` is set, so "my tasks" can be shown. Deactivated, never deleted: tasks keep their owner."""

    __tablename__ = "counsellors"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("workspace_id", "name"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(100))
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"))
    active: Mapped[bool] = mapped_column(server_default=text("true"))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "phone_hash"),
        UniqueConstraint("workspace_id", "id"),
        _tenant_fk(["counsellor_id"], "counsellors", ondelete="RESTRICT"),
        CheckConstraint(_one_of("admission_stage", ADMISSION_STAGES), name="admission_stage"),
        CheckConstraint(_one_of("lead_tier", LEAD_TIERS), name="lead_tier"),
        CheckConstraint("lead_score >= 0 AND lead_score <= 100", name="lead_score"),
        Index(None, "workspace_id", "lead_score"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    phone_ciphertext: Mapped[bytes]
    phone_hash: Mapped[bytes]
    phone_last4: Mapped[str] = mapped_column(String(4))
    # None: the list gave no name; the agent opens with the line written for that case.
    name: Mapped[str | None] = mapped_column(String(200))
    language: Mapped[str | None] = mapped_column(String(10))
    subject_is_minor: Mapped[bool]
    enquiry_at: Mapped[datetime | None]
    enquiry_source: Mapped[str | None] = mapped_column(String(200))
    fields: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    dnd_categories: Mapped[list[str] | None] = mapped_column(ARRAY(String(40)))
    dnd_checked_at: Mapped[datetime | None]
    opted_out_at: Mapped[datetime | None]
    invalid_reason: Mapped[str | None] = mapped_column(String(100))
    # The latest admission stage recorded for the contact (admission_records is the history).
    admission_stage: Mapped[str | None] = mapped_column(String(20))
    admission_stage_on: Mapped[date | None]
    # How likely the person is to enrol, 0-100, scored by rules (services/lead_scores.py).
    lead_score: Mapped[int | None] = mapped_column(SmallInteger)
    lead_tier: Mapped[str | None] = mapped_column(String(10))
    lead_score_reasons: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    lead_scored_at: Mapped[datetime | None]
    # The counsellor who owns this family; their tasks go to that counsellor.
    counsellor_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ConsentRecord(Base):
    """Proof of an enquiry or consent. Append-only: a new proof is a new row."""

    __tablename__ = "consent_records"
    __table_args__ = (
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("channel", CHANNELS), name="channel"),
        CheckConstraint(_one_of("basis", ("enquiry", "explicit_consent", "existing_customer")), name="basis"),
        Index(None, "contact_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    channel: Mapped[str] = mapped_column(String(20))
    basis: Mapped[str] = mapped_column(String(30))
    source: Mapped[str] = mapped_column(String(200))
    captured_at: Mapped[datetime]
    proof_ref: Mapped[str] = mapped_column(String(300))
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class OptOut(Base):
    """One opt-out blocks a number on every channel. Keyed on the phone hash so it outlives erasure."""

    __tablename__ = "opt_outs"
    __table_args__ = (
        CheckConstraint(_one_of("source", ("call", "whatsapp", "sms", "email", "api")), name="source"),
        Index(
            "uq_opt_outs_active",
            "workspace_id",
            "phone_hash",
            unique=True,
            postgresql_where=text("reversed_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    phone_hash: Mapped[bytes]
    source: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str | None] = mapped_column(String(200))
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()
    reversed_at: Mapped[datetime | None]
    reversed_by: Mapped[str | None] = mapped_column(String(100))


class DndEntry(Base):
    """Platform-wide DND registry results, keyed on the phone hash. Not workspace data."""

    __tablename__ = "dnd_registry"

    phone_hash: Mapped[bytes] = mapped_column(primary_key=True)
    categories: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    source: Mapped[str] = mapped_column(String(100))
    updated_at: Mapped[datetime] = _updated()


# --- Campaigns -------------------------------------------------------------------------------


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        CheckConstraint(_one_of("campaign_type", ("promotional", "service")), name="campaign_type"),
        CheckConstraint(
            _one_of("status", ("draft", "published", "running", "paused", "completed", "archived")),
            name="status",
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(200))
    campaign_type: Mapped[str] = mapped_column(String(20))
    template_key: Mapped[str] = mapped_column(String(40))
    template_version: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), server_default="draft")
    draft_spec: Mapped[dict[str, Any]]
    draft_revision: Mapped[int] = mapped_column(server_default=text("1"))
    current_version: Mapped[int | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class CampaignVersion(Base):
    """An immutable, published copy of a campaign's spec. Calls reference a version, never the draft."""

    __tablename__ = "campaign_versions"
    __table_args__ = (
        UniqueConstraint("campaign_id", "version"),
        UniqueConstraint("workspace_id", "id"),
        _tenant_fk(["campaign_id"], "campaigns"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    version: Mapped[int]
    spec: Mapped[dict[str, Any]]
    spec_sha256: Mapped[str] = mapped_column(String(64))
    template_key: Mapped[str] = mapped_column(String(40))
    template_version: Mapped[str] = mapped_column(String(20))
    published_by: Mapped[str] = mapped_column(String(100))
    published_at: Mapped[datetime] = _created()


class ContactImport(Base):
    __tablename__ = "contact_imports"
    __table_args__ = (
        _tenant_fk(["campaign_id"], "campaigns"),
        CheckConstraint(_one_of("status", ("uploaded", "committed")), name="status"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    filename: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(String(300))
    file_sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    status: Mapped[str] = mapped_column(String(20), server_default="uploaded")
    headers: Mapped[list[str]] = mapped_column(JSONB)
    row_count: Mapped[int]
    suggested_mapping: Mapped[dict[str, Any]]
    mapping: Mapped[dict[str, Any] | None]
    keep_unmapped: Mapped[bool] = mapped_column(server_default=text("false"))
    report: Mapped[dict[str, Any] | None]
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()
    committed_at: Mapped[datetime | None]


class CampaignContact(Base):
    """A contact's progress through one campaign: attempts, bands tried, final outcome."""

    __tablename__ = "campaign_contacts"
    __table_args__ = (
        UniqueConstraint("campaign_id", "contact_id"),
        _tenant_fk(["campaign_id"], "campaigns"),
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("status", ("pending", "in_progress", "done", "stopped")), name="status"),
        Index(None, "campaign_id", "status", "next_eligible_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    contact_id: Mapped[uuid.UUID]
    import_id: Mapped[uuid.UUID | None]
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    tried_bands: Mapped[list[str]] = mapped_column(ARRAY(String(24)), server_default=text("'{}'"))
    last_attempt_at: Mapped[datetime | None]
    next_eligible_at: Mapped[datetime | None]
    # A time the person asked to be called at. Band rotation does not apply to it.
    callback_at: Mapped[datetime | None]
    # When someone on the team asked for one more call after an unanswered one (Calls page,
    # Retry). That call may go past the campaign's attempt limit; every legal check still applies.
    retry_requested_at: Mapped[datetime | None]
    final_outcome: Mapped[str | None] = mapped_column(String(40))
    # When the campaign's WhatsApp first touch was queued (spec.first_touch), before any call.
    first_touch_at: Mapped[datetime | None]
    # The A/B variant of the campaign's experiment this contact was given (spec.experiment).
    variant: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


RUN_STATUSES = ("running", "paused", "completed", "stopped")


class CampaignRun(Base):
    """One period of calling for a campaign. Starting the first run is a human approval step.

    At most one run per campaign is running or paused. The dialler finds running campaigns
    across workspaces only through dialler_runs(); RLS is enabled but not forced, as on
    journey_jobs, so that function's owner can see them.
    """

    __tablename__ = "campaign_runs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        _tenant_fk(["campaign_id"], "campaigns"),
        _tenant_fk(["campaign_version_id"], "campaign_versions", ondelete="RESTRICT"),
        CheckConstraint(_one_of("status", RUN_STATUSES), name="status"),
        Index(
            "uq_campaign_runs_active",
            "campaign_id",
            unique=True,
            postgresql_where=text("status IN ('running', 'paused')"),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    campaign_version_id: Mapped[uuid.UUID]
    status: Mapped[str] = mapped_column(String(20), server_default="running")
    started_by: Mapped[str] = mapped_column(String(100))
    started_at: Mapped[datetime]
    paused_at: Mapped[datetime | None]
    pause_reason: Mapped[str | None] = mapped_column(String(200))
    completed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- Knowledge -------------------------------------------------------------------------------


class KnowledgeSet(Base):
    __tablename__ = "knowledge_sets"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        CheckConstraint(_one_of("status", ("draft", "approved", "retired")), name="status"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[int] = mapped_column(server_default=text("1"))
    status: Mapped[str] = mapped_column(String(20), server_default="draft")
    fact_sheet: Mapped[dict[str, Any] | None]
    # The model that embedded the chunks; queries must be embedded with the same one.
    embedding_model: Mapped[str | None] = mapped_column(String(100))
    approved_by: Mapped[str | None] = mapped_column(String(100))
    approved_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("knowledge_set_id", "sha256"),
        _tenant_fk(["knowledge_set_id"], "knowledge_sets"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    knowledge_set_id: Mapped[uuid.UUID]
    filename: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(64))
    content_type: Mapped[str | None] = mapped_column(String(100))
    size_bytes: Mapped[int | None]
    chunk_count: Mapped[int] = mapped_column(server_default=text("0"))
    created_at: Mapped[datetime] = _created()


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        _tenant_fk(["knowledge_set_id"], "knowledge_sets"),
        _tenant_fk(["document_id"], "knowledge_documents"),
        Index(None, "workspace_id", "knowledge_set_id"),
        Index(
            "ix_knowledge_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_knowledge_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    knowledge_set_id: Mapped[uuid.UUID]
    document_id: Mapped[uuid.UUID]
    ordinal: Mapped[int]
    section: Mapped[str | None] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int]
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # 'simple' configuration: no English stemming, so Hindi and Malayalam text is indexed as written.
    tsv: Mapped[str] = mapped_column(TSVECTOR, Computed("to_tsvector('simple', content)", persisted=True))
    created_at: Mapped[datetime] = _created()


# --- Calls, outcomes, follow-ups -------------------------------------------------------------

SYSTEM_OUTCOMES = (
    "connected",
    "no_answer",
    "busy",
    "voicemail",
    "call_back_later",
    "do_not_call",
    "trunk_failure",
    "platform_failure",
)


class CallAttempt(Base):
    __tablename__ = "call_attempts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        _tenant_fk(["campaign_id"], "campaigns"),
        _tenant_fk(["campaign_version_id"], "campaign_versions", ondelete="RESTRICT"),
        _tenant_fk(["contact_id"], "contacts"),
        _tenant_fk(["caller_id_id"], "caller_ids", ondelete="RESTRICT"),
        CheckConstraint(
            f"system_outcome IS NULL OR {_one_of('system_outcome', SYSTEM_OUTCOMES)}", name="outcome"
        ),
        CheckConstraint(_one_of("direction", ("outbound", "inbound")), name="direction"),
        Index(None, "campaign_id", "created_at"),
        Index(None, "contact_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    campaign_version_id: Mapped[uuid.UUID]
    contact_id: Mapped[uuid.UUID]
    caller_id_id: Mapped[uuid.UUID | None]
    # outbound: we called the person; inbound: they called one of our inbound lines.
    direction: Mapped[str] = mapped_column(String(10), server_default="outbound")
    attempt_no: Mapped[int]
    band: Mapped[str | None] = mapped_column(String(24))
    room_name: Mapped[str | None] = mapped_column(String(100))
    sip_status: Mapped[int | None]
    system_outcome: Mapped[str | None] = mapped_column(String(30))
    amd_result: Mapped[str | None] = mapped_column(String(30))
    started_at: Mapped[datetime | None]
    answered_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    duration_seconds: Mapped[int | None]
    # Set when a sweep closed the attempt as a platform failure because no result came in time.
    # The real result, if it still arrives, replaces that placeholder (see CallService).
    swept_at: Mapped[datetime | None]
    cost_inr: Mapped[Decimal | None]
    recording_key: Mapped[str | None] = mapped_column(String(300))
    turn_latency: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = _created()


class CallTranscript(Base):
    """What was said on one call, written once at hang-up.

    `content_ciphertext` is the whole transcript (turns and tool log) as JSON, encrypted with the
    workspace key: it holds what the person said. The columns beside it are times and counts in
    clear, so calls can be listed, filtered and measured without decrypting anything. Rows go with
    the call attempt, and so with the contact when it is erased.
    """

    __tablename__ = "call_transcripts"
    __table_args__ = (
        UniqueConstraint("call_attempt_id"),
        _tenant_fk(["call_attempt_id"], "call_attempts"),
        Index(None, "workspace_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    call_attempt_id: Mapped[uuid.UUID]
    schema_version: Mapped[int]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime]
    opening_language: Mapped[str] = mapped_column(String(10))
    end_reason: Mapped[str | None] = mapped_column(String(100))
    turn_count: Mapped[int]
    caller_words: Mapped[int]
    tool_call_count: Mapped[int]
    # Names of the tools the agent used successfully, e.g. {lookup_knowledge,book_visit}.
    tools_used: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    content_ciphertext: Mapped[bytes]
    size_bytes: Mapped[int]
    created_at: Mapped[datetime] = _created()


class Outcome(Base):
    __tablename__ = "outcomes"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("call_attempt_id"),
        _tenant_fk(["call_attempt_id"], "call_attempts"),
        CheckConstraint(
            _one_of("validation_status", ("valid", "needs_review", "reviewed")), name="validation"
        ),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence"),
        Index(None, "workspace_id", "validation_status", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    call_attempt_id: Mapped[uuid.UUID]
    label: Mapped[str] = mapped_column(String(40))
    sub_label: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    language: Mapped[str | None] = mapped_column(String(10))
    fields: Mapped[dict[str, Any]]
    summary: Mapped[str] = mapped_column(Text)
    next_action: Mapped[str] = mapped_column(String(40))
    validation_status: Mapped[str] = mapped_column(String(20))
    model_id: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(40))
    # How the answer was produced: prompt hash, model confidence, conflicts, validation errors, cost.
    analysis: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    reviewed_by: Mapped[str | None] = mapped_column(String(100))
    reviewed_at: Mapped[datetime | None]
    review_label: Mapped[str | None] = mapped_column(String(40))
    # The reviewer's corrected outcome. The model's answer stays in the columns above, so each
    # correction is a labelled example for the evaluation dataset.
    review: Mapped[dict[str, Any] | None]
    # When the playbook was planned for this outcome. It runs once: on a valid answer, or after review.
    actioned_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class Message(Base):
    """An outbound message. `kind` is "template" for a paid template, or "session" for a free
    message inside the service window a person's own message opened. A session message is either a
    reply (template_name "reply:<what it answered>"), which does not count towards the daily
    follow-up cap, or a playbook step sent free while the window was open, which does."""

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("workspace_id", "idempotency_key"),
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("channel", CHANNELS[1:]), name="channel"),
        CheckConstraint(_one_of("kind", ("template", "session")), name="kind"),
        CheckConstraint(
            _one_of("status", ("queued", "sent", "delivered", "read", "replied", "failed")), name="status"
        ),
        Index(None, "contact_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    campaign_id: Mapped[uuid.UUID | None]
    channel: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20), server_default="template")
    # The template's name, or "reply:<what it answered>" for a session reply.
    template_name: Mapped[str] = mapped_column(String(100))
    provider_message_id: Mapped[str | None] = mapped_column(String(200))
    template_language: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), server_default="queued")
    cost_inr: Mapped[Decimal | None]
    idempotency_key: Mapped[str] = mapped_column(String(200))
    error: Mapped[str | None] = mapped_column(String(200))
    sent_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    read_at: Mapped[datetime | None]
    replied_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


TASK_KINDS = ("follow_up", "review", "question", "reply")


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        _tenant_fk(["contact_id"], "contacts"),
        _tenant_fk(["outcome_id"], "outcomes"),
        CheckConstraint(_one_of("status", ("open", "acknowledged", "done", "cancelled")), name="status"),
        CheckConstraint(_one_of("kind", TASK_KINDS), name="kind"),
        _tenant_fk(["counsellor_id"], "counsellors", ondelete="RESTRICT"),
        Index(None, "workspace_id", "status", "due_at"),
        Index(None, "counsellor_id", "status"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    campaign_id: Mapped[uuid.UUID | None]
    outcome_id: Mapped[uuid.UUID | None]
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set from the contact's counsellor by a trigger when a task is created without one.
    counsellor_id: Mapped[uuid.UUID | None]
    kind: Mapped[str] = mapped_column(String(20), server_default="follow_up")
    reason: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), server_default="open")
    due_at: Mapped[datetime]
    acknowledged_at: Mapped[datetime | None]
    acknowledged_by: Mapped[str | None] = mapped_column(String(100))
    completed_at: Mapped[datetime | None]
    completed_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()


JOB_KINDS = ("analyse_call", "playbook_step", "whatsapp_reply", "assistant_turn")
JOB_STATUSES = ("scheduled", "running", "done", "skipped", "failed")


class JourneyJob(Base):
    """One durable step of a contact's journey: analysing a call, one playbook step, the
    WhatsApp reply to a person's own message, or an assistant turn (the AI's answer to typed
    messages, or its follow-up after an analysed call).

    Workers claim due jobs through claim_journey_jobs() and run each inside its workspace.
    The idempotency key makes planning a step twice harmless. The design's Temporal journey
    workflow will drive the same steps; until then this table is the queue and the retry store.
    """

    __tablename__ = "journey_jobs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "idempotency_key"),
        _tenant_fk(["contact_id"], "contacts"),
        _tenant_fk(["campaign_id"], "campaigns"),
        _tenant_fk(["campaign_version_id"], "campaign_versions", ondelete="RESTRICT"),
        _tenant_fk(["call_attempt_id"], "call_attempts"),
        _tenant_fk(["outcome_id"], "outcomes"),
        CheckConstraint(_one_of("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_one_of("status", JOB_STATUSES), name="status"),
        Index("ix_journey_jobs_due", "run_at", postgresql_where=text("status IN ('scheduled', 'running')")),
        Index(None, "contact_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    campaign_id: Mapped[uuid.UUID]
    campaign_version_id: Mapped[uuid.UUID]
    call_attempt_id: Mapped[uuid.UUID | None]
    outcome_id: Mapped[uuid.UUID | None]
    kind: Mapped[str] = mapped_column(String(30))
    # For playbook steps: the trigger, the step index, its action and its parameters.
    step: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), server_default="scheduled")
    run_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    locked_until: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(500))
    result: Mapped[dict[str, Any] | None]
    finished_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- Visits and the agent's tool calls -------------------------------------------------------


class VisitSlot(Base):
    """A campus visit time the institution offers. The agent lists and books these."""

    __tablename__ = "visit_slots"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        _tenant_fk(["campaign_id"], "campaigns"),
        CheckConstraint("ends_at > starts_at", name="times"),
        CheckConstraint("capacity >= 1 AND booked >= 0 AND booked <= capacity", name="capacity"),
        CheckConstraint(_one_of("status", ("open", "closed")), name="status"),
        Index(None, "workspace_id", "starts_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID | None]  # None: offered to every campaign in the workspace
    label: Mapped[str] = mapped_column(String(100), server_default="Campus visit")
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    capacity: Mapped[int] = mapped_column(server_default=text("10"))  # visitors, not families
    booked: Mapped[int] = mapped_column(server_default=text("0"))
    status: Mapped[str] = mapped_column(String(20), server_default="open")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


VISIT_STATUSES = ("booked", "cancelled", "attended", "no_show")
MARKED_VIA = ("console", "import", "api")


class VisitBooking(Base):
    """A visit booked during a call (one per call attempt, so a repeated tool call books once) or
    on WhatsApp, where call_attempt_id is None."""

    __tablename__ = "visit_bookings"
    __table_args__ = (
        UniqueConstraint("call_attempt_id"),
        _tenant_fk(["slot_id"], "visit_slots", ondelete="RESTRICT"),
        _tenant_fk(["contact_id"], "contacts"),
        _tenant_fk(["call_attempt_id"], "call_attempts"),
        CheckConstraint("visitors >= 1 AND visitors <= 10", name="visitors"),
        CheckConstraint(_one_of("status", VISIT_STATUSES), name="status"),
        CheckConstraint(_one_of("attendance_marked_via", MARKED_VIA), name="attendance_marked_via"),
        CheckConstraint(_one_of("feedback", ("great", "okay", "poor")), name="feedback"),
        CheckConstraint("actual_visitors >= 0 AND actual_visitors <= 20", name="actual_visitors"),
        Index(None, "slot_id"),
        Index(None, "contact_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    slot_id: Mapped[uuid.UUID]
    contact_id: Mapped[uuid.UUID]
    campaign_id: Mapped[uuid.UUID | None]
    call_attempt_id: Mapped[uuid.UUID | None]
    visitors: Mapped[int]
    # booked, then attended or no_show once the slot has started; or cancelled.
    status: Mapped[str] = mapped_column(String(20), server_default="booked")
    attendance_marked_at: Mapped[datetime | None]
    attendance_marked_by: Mapped[str | None] = mapped_column(String(100))
    attendance_marked_via: Mapped[str | None] = mapped_column(String(10))
    actual_visitors: Mapped[int | None]
    # The family tapped "I'll be there" on a reminder.
    confirmed_at: Mapped[datetime | None]
    # Their one-tap rating after the visit.
    feedback: Mapped[str | None] = mapped_column(String(10))
    created_at: Mapped[datetime] = _created()


class ToolInvocation(Base):
    """Every tool call the agent made, valid or not, in order. Append-only."""

    __tablename__ = "tool_invocations"
    __table_args__ = (
        _tenant_fk(["call_attempt_id"], "call_attempts"),
        Index(None, "call_attempt_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    call_attempt_id: Mapped[uuid.UUID]
    name: Mapped[str] = mapped_column(String(40))
    arguments: Mapped[dict[str, Any]]
    ok: Mapped[bool]
    result: Mapped[dict[str, Any] | None]
    error: Mapped[str | None] = mapped_column(String(500))
    latency_ms: Mapped[int]
    created_at: Mapped[datetime] = _created()


# --- Admissions -------------------------------------------------------------------------------


class AdmissionRecord(Base):
    """One admission stage a family reached: applied, fee paid, joined, or lost.

    Append-only: a mistake is voided (voided_at), never edited or deleted, so reports and any
    future pricing rest on what was recorded, by whom and how. `attributed_campaign_id` is the
    campaign credited when the record was made, by the rule named in `attribution_rule`; it is not
    a foreign key, so the history outlives a deleted campaign. Rows go with the contact on erasure.
    """

    __tablename__ = "admission_records"
    __table_args__ = (
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("stage", ADMISSION_STAGES), name="stage"),
        CheckConstraint(_one_of("lost_reason", LOST_REASONS), name="lost_reason"),
        CheckConstraint("(stage = 'lost') = (lost_reason IS NOT NULL)", name="lost_reason_needed"),
        CheckConstraint(_one_of("source", MARKED_VIA), name="source"),
        Index(None, "contact_id", "stage", "occurred_on"),
        Index(None, "workspace_id", "occurred_on"),
        Index(None, "attributed_campaign_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    stage: Mapped[str] = mapped_column(String(20))
    lost_reason: Mapped[str | None] = mapped_column(String(40))
    occurred_on: Mapped[date]
    source: Mapped[str] = mapped_column(String(10))
    recorded_by: Mapped[str] = mapped_column(String(100))
    external_ref: Mapped[str | None] = mapped_column(String(100))
    attributed_campaign_id: Mapped[uuid.UUID | None]
    attribution_rule: Mapped[str] = mapped_column(String(10))
    voided_at: Mapped[datetime | None]
    voided_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()


# --- Lead sources ------------------------------------------------------------------------------

LEAD_SOURCE_KINDS = ("webhook", "meta_lead_ads")


class LeadSource(Base):
    """Where new enquiries arrive from on their own: a website form posting to the intake API with
    the source's token, or a Meta lead ads form. Each lead joins `campaign_id` and is called first.

    Looked up before any workspace is known (by token hash, or by Meta page id) through SECURITY
    DEFINER functions, so row-level security here is enabled but not forced.
    """

    __tablename__ = "lead_sources"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        UniqueConstraint("token_hash"),
        _tenant_fk(["campaign_id"], "campaigns"),
        CheckConstraint(_one_of("kind", LEAD_SOURCE_KINDS), name="kind"),
        CheckConstraint(_one_of("status", ("active", "disabled")), name="status"),
        CheckConstraint("kind <> 'meta_lead_ads' OR meta_page_id IS NOT NULL", name="meta_page"),
        Index(None, "meta_page_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(20))
    token_prefix: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[bytes]
    meta_page_id: Mapped[str | None] = mapped_column(String(40))
    meta_form_ids: Mapped[list[str]] = mapped_column(ARRAY(String(40)), server_default=text("'{}'"))
    meta_access_token_ciphertext: Mapped[bytes | None]
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    lead_count: Mapped[int] = mapped_column(server_default=text("0"))
    last_lead_at: Mapped[datetime | None]
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class LeadIntake(Base):
    """One lead a source delivered, and what became of it. `external_id` (a form's own id, or
    Meta's leadgen id) makes a redelivered lead a no-op."""

    __tablename__ = "lead_intakes"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id"),
        _tenant_fk(["source_id"], "lead_sources"),
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("status", ("accepted", "rejected", "failed")), name="status"),
        Index(None, "workspace_id", "received_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    source_id: Mapped[uuid.UUID]
    external_id: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20))
    error: Mapped[str | None] = mapped_column(String(200))
    contact_id: Mapped[uuid.UUID | None]
    import_id: Mapped[uuid.UUID | None]
    received_at: Mapped[datetime]
    created_at: Mapped[datetime] = _created()


# --- Inbound calling lines ---------------------------------------------------------------------


class InboundLine(Base):
    """A phone number people call, answered by the agent of one of the workspace's campaigns.

    The agent answers from `answer_campaign_id`, an archived "[inbound] <name>" copy of
    `source_campaign_id` made when the line was switched on, so the dialler never dials it. A
    number answers for one workspace only; inbound_line_workspace, a SECURITY DEFINER lookup,
    finds that workspace for an incoming call.
    """

    __tablename__ = "inbound_lines"
    __table_args__ = (
        UniqueConstraint("number_e164"),
        _tenant_fk(["source_campaign_id"], "campaigns"),
        _tenant_fk(["answer_campaign_id"], "campaigns"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    number_e164: Mapped[str] = mapped_column(String(20))
    source_campaign_id: Mapped[uuid.UUID]
    answer_campaign_id: Mapped[uuid.UUID]
    enabled_by: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- WhatsApp numbers, routing and inbound events ---------------------------------------------


class WhatsAppAccount(Base):
    """A WhatsApp Business number a workspace connected, to send from instead of the platform's.

    A workspace has at most one active number; without one it sends from the platform's number.
    The access token is encrypted with the workspace's key and erased when the number is
    disconnected or replaced. The row stays, so replies and STOP sent to that number still reach
    the workspace through whatsapp_account_workspace, a SECURITY DEFINER lookup.
    """

    __tablename__ = "whatsapp_accounts"
    __table_args__ = (
        UniqueConstraint("phone_number_id"),
        CheckConstraint(_one_of("status", ("active", "disconnected")), name="status"),
        CheckConstraint(
            "status = 'disconnected' OR access_token_ciphertext IS NOT NULL", name="active_has_token"
        ),
        Index(
            "uq_whatsapp_accounts_active_workspace",
            "workspace_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    phone_number_id: Mapped[str] = mapped_column(String(40))
    waba_id: Mapped[str] = mapped_column(String(40))
    display_number: Mapped[str] = mapped_column(String(20))
    access_token_ciphertext: Mapped[bytes | None]
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class WhatsAppSend(Base):
    """A message sent from the platform's WhatsApp number, and the workspace that sent it.

    Workspaces without a number of their own share this one, so a webhook names only the
    provider's message id and the person's phone. These rows route it back to the right workspace
    through SECURITY DEFINER lookups (whatsapp_message_workspace, whatsapp_recipient_workspaces),
    so row-level security on the table is enabled but not forced. The phone is kept only as its
    keyed hash.
    """

    __tablename__ = "whatsapp_sends"
    __table_args__ = (Index(None, "phone_hash", "sent_at"),)

    provider_message_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    phone_hash: Mapped[bytes]
    sent_at: Mapped[datetime]


class InboundEvent(Base):
    """A webhook event, stored before it is processed. The raw payload is encrypted: it holds
    phone numbers and message text."""

    __tablename__ = "inbound_events"
    __table_args__ = (
        UniqueConstraint("workspace_id", "provider", "external_id"),
        CheckConstraint(_one_of("provider", ("whatsapp",)), name="provider"),
        CheckConstraint(_one_of("kind", ("status", "message")), name="kind"),
        Index(None, "workspace_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    provider: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str] = mapped_column(String(200))
    payload_ciphertext: Mapped[bytes]
    processed_at: Mapped[datetime | None]
    result: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _created()


# --- Conversation memory ---------------------------------------------------------------------

TURN_SPEAKERS = ("person", "assistant", "agent", "counsellor", "system")


class ConversationTurn(Base):
    """One entry in a contact's timeline: a WhatsApp message in or out, or an analysed call.

    The text is encrypted: it holds what people wrote and said. `source_ref` names what the entry
    records (the provider's message id, a reply job, a call attempt), so recording it twice is
    harmless. Rows go with the contact when it is erased.
    """

    __tablename__ = "conversation_turns"
    __table_args__ = (
        UniqueConstraint("workspace_id", "source_ref"),
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("channel", ("whatsapp", "call")), name="channel"),
        CheckConstraint(_one_of("speaker", TURN_SPEAKERS), name="speaker"),
        Index(None, "contact_id", "at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    # Not a foreign key: the timeline outlives a deleted campaign.
    campaign_id: Mapped[uuid.UUID | None]
    channel: Mapped[str] = mapped_column(String(20))
    speaker: Mapped[str] = mapped_column(String(20))
    # text, tap, form, reply, template or call
    kind: Mapped[str] = mapped_column(String(20))
    content_ciphertext: Mapped[bytes]
    at: Mapped[datetime]
    source_ref: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()


class ContactMemory(Base):
    """The assistant's notes on one contact, and the state of their WhatsApp conversation.

    The notes (summary, facts, open items, next step) are encrypted JSON, rewritten whole by each
    assistant turn; `version` makes two turns that overlap retry instead of overwriting each other.
    `last_inbound_at` and `last_inbound_number` say whether the 24-hour service window is open
    and which number a reply must come from (None: the platform's). A counsellor can pause the
    assistant for this contact; their typed messages then become tasks.
    """

    __tablename__ = "contact_memories"
    __table_args__ = (
        UniqueConstraint("workspace_id", "contact_id"),
        _tenant_fk(["contact_id"], "contacts"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    memory_ciphertext: Mapped[bytes | None]
    version: Mapped[int] = mapped_column(server_default=text("0"))
    model: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    last_inbound_at: Mapped[datetime | None]
    last_inbound_number: Mapped[str | None] = mapped_column(String(40))
    assistant_paused_at: Mapped[datetime | None]
    assistant_paused_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- Usage, credits, audit -------------------------------------------------------------------


class UsageRecord(Base):
    """What one piece of work cost us, before GST: the cost to serve, not what the workspace pays.

    A line names its journey (campaign and contact) and its step: the call attempt, the journey
    job, or both (an analysis belongs to the call it analyses). Sums per step, per journey and per
    campaign come from these columns. `quantity` and `unit` let a line be re-priced at other rates,
    and `price_version` names the price list that priced it. What the workspace is charged is in
    the credit ledger. The ids are not foreign keys, so cost history outlives an erased contact.
    """

    __tablename__ = "usage_records"
    __table_args__ = (
        Index(None, "workspace_id", "created_at"),
        Index(None, "campaign_id", "contact_id"),
        Index(None, "call_attempt_id"),
        Index(None, "journey_job_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    source_type: Mapped[str] = mapped_column(String(30))
    source_id: Mapped[uuid.UUID]
    campaign_id: Mapped[uuid.UUID | None]
    contact_id: Mapped[uuid.UUID | None]
    call_attempt_id: Mapped[uuid.UUID | None]
    journey_job_id: Mapped[uuid.UUID | None]
    kind: Mapped[str] = mapped_column(String(30))
    quantity: Mapped[Decimal]
    unit: Mapped[str | None] = mapped_column(String(20))
    input_tokens: Mapped[int | None]
    cached_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    model: Mapped[str | None] = mapped_column(String(100))
    cost_inr: Mapped[Decimal] = mapped_column(Numeric(16, 6))
    price_version: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = _created()


class CreditEntry(Base):
    """Prepaid credit ledger. The balance is the sum of deltas; rows are never edited.

    A charge carries the ref of what it pays for (call:<attempt id>, message:<id>), so the same
    thing is never charged twice.
    """

    __tablename__ = "credit_ledger"
    __table_args__ = (
        Index(None, "workspace_id", "created_at"),
        Index(
            "uq_credit_ledger_ref",
            "workspace_id",
            "ref",
            unique=True,
            postgresql_where=text("ref IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    delta_inr: Mapped[Decimal]
    reason: Mapped[str] = mapped_column(String(100))
    ref: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()


class AuditEvent(Base):
    """Append-only. The application role holds only INSERT and SELECT, and a trigger rejects changes."""

    __tablename__ = "audit_events"
    __table_args__ = (
        CheckConstraint(
            _one_of("actor_type", ("api_key", "user", "system", "agent", "platform")), name="actor_type"
        ),
        Index(None, "workspace_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    actor_type: Mapped[str] = mapped_column(String(20))
    actor_id: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    target_type: Mapped[str | None] = mapped_column(String(50))
    target_id: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(String(500))
    data: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = _created()


# --- The data-sharing API: change feed and webhooks ---------------------------------------------


class WebhookEndpoint(Base):
    """Where a workspace wants its events posted. The signing secret is encrypted with the
    workspace key; after a rotation the previous secret also signs until it expires."""

    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        CheckConstraint(_one_of("status", ("active", "disabled")), name="status"),
        CheckConstraint("cardinality(event_types) > 0", name="event_types"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    url: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(String(200))
    event_types: Mapped[list[str]] = mapped_column(ARRAY(String(40)))
    secret_ciphertext: Mapped[bytes]
    previous_secret_ciphertext: Mapped[bytes | None]
    previous_secret_expires_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    disabled_reason: Mapped[str | None] = mapped_column(String(200))
    consecutive_failures: Mapped[int] = mapped_column(server_default=text("0"))
    last_success_at: Mapped[datetime | None]
    last_failure_at: Mapped[datetime | None]
    created_by: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class DataEvent(Base):
    """One change to shared data, written by a database trigger in the changing transaction.

    It names the object, never its contents. `txid` is the writing transaction's id: readers page by
    (txid, id) and see only finished transactions, so a late commit cannot slip behind a cursor.
    The application role may only read these rows.
    """

    __tablename__ = "data_events"
    __table_args__ = (
        CheckConstraint(
            _one_of(
                "type",
                (
                    "contact.created",
                    "contact.updated",
                    "contact.opted_out",
                    "contact.erased",
                    "enrolment.updated",
                    "call.completed",
                    "call.updated",
                    "call.analysed",
                    "call.reviewed",
                    "visit.booked",
                    "visit.cancelled",
                ),
            ),
            name="type",
        ),
        Index(None, "workspace_id", "txid", "id"),
        Index(None, "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    workspace_id: Mapped[uuid.UUID] = _workspace()
    txid: Mapped[int] = mapped_column(BigInteger, server_default=text("pg_current_xact_id()::text::bigint"))
    type: Mapped[str] = mapped_column(String(40))
    object_type: Mapped[str] = mapped_column(String(20))
    object_id: Mapped[uuid.UUID]
    created_at: Mapped[datetime] = _created()


class WebhookDelivery(Base):
    """One event owed to one endpoint, retried with backoff until delivered or given up."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("endpoint_id", "event_id"),
        _tenant_fk(["endpoint_id"], "webhook_endpoints"),
        ForeignKeyConstraint(["event_id"], ["data_events.id"], ondelete="CASCADE"),
        CheckConstraint(
            _one_of("status", ("pending", "delivering", "delivered", "failed", "cancelled")), name="status"
        ),
        Index(None, "status", "next_attempt_at"),
        Index(None, "workspace_id", "endpoint_id", "created_at"),
        Index(None, "event_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    endpoint_id: Mapped[uuid.UUID]
    event_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), server_default="pending")
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.now())
    locked_until: Mapped[datetime | None]
    last_status_code: Mapped[int | None]
    last_error: Mapped[str | None] = mapped_column(String(300))
    delivered_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- The platform: its admins, its log, and the holds it places --------------------------------


class PlatformAdmin(Base):
    """An operator of the whole platform, signing in with a platform key (rlp_...).

    Not a workspace row: the application role reaches it only inside a platform session, and a key
    is looked up only through authenticate_platform_key()."""

    __tablename__ = "platform_admins"

    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(320))
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[bytes] = mapped_column(unique=True)
    allowed_cidrs: Mapped[list[str]] = mapped_column(ARRAY(String(50)), server_default=text("'{}'"))
    created_at: Mapped[datetime] = _created()
    created_by: Mapped[str | None] = mapped_column(String(100))
    revoked_at: Mapped[datetime | None]
    revoked_by: Mapped[str | None] = mapped_column(String(100))
    last_used_at: Mapped[datetime | None]


class PlatformAuditEvent(Base):
    """What platform admins did, across workspaces. Append-only, like audit_events."""

    __tablename__ = "platform_audit_events"
    __table_args__ = (
        Index(None, "created_at"),
        Index(None, "workspace_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    admin_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("platform_admins.id", ondelete="SET NULL"))
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(100))
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workspaces.id", ondelete="SET NULL"))
    target_type: Mapped[str | None] = mapped_column(String(50))
    target_id: Mapped[str | None] = mapped_column(String(100))
    reason: Mapped[str | None] = mapped_column(String(500))
    data: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    ip: Mapped[str | None] = mapped_column(String(50))
    created_at: Mapped[datetime] = _created()


class WorkspaceSuspension(Base):
    """A suspended workspace: its keys stop working (support keys excepted), nothing is dialled or
    sent for it. Reactivating deletes the row; both are in the platform's and the workspace's logs."""

    __tablename__ = "workspace_suspensions"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    reason: Mapped[str] = mapped_column(String(500))
    suspended_by: Mapped[str] = mapped_column(String(100))
    suspended_at: Mapped[datetime] = _created()


class PlatformControls(Base):
    """The platform-wide switches, in a single row (id 1)."""

    __tablename__ = "platform_controls"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(
        SmallInteger, primary_key=True, autoincrement=False, server_default=text("1")
    )
    calls_paused: Mapped[bool] = mapped_column(server_default=text("false"))
    whatsapp_paused: Mapped[bool] = mapped_column(server_default=text("false"))
    # Language-model traces to Langfuse, when the environment allows them (migration 0017).
    llm_tracing: Mapped[bool] = mapped_column(server_default=text("true"))
    reason: Mapped[str | None] = mapped_column(String(300))
    updated_at: Mapped[datetime] = _created()
    updated_by: Mapped[str | None] = mapped_column(String(100))
