"""Tables for every entity in the technical design.

Tenant safety comes from two mechanisms:
- Row-level security on workspace_id (set up in the migrations) confines every query the
  API makes to the caller's workspace.
- Child rows reference parents through composite (workspace_id, id) foreign keys, so a row
  can never point at another workspace's data, even though foreign-key checks bypass RLS.
"""

from __future__ import annotations

import uuid
from datetime import datetime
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


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (CheckConstraint(_one_of("role", ROLES), name="role"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    name: Mapped[str] = mapped_column(String(100))
    key_prefix: Mapped[str] = mapped_column(String(16))
    key_hash: Mapped[bytes] = mapped_column(unique=True)
    role: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = _created()
    revoked_at: Mapped[datetime | None]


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
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


# --- Contacts, consent and opt-outs ----------------------------------------------------------


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("workspace_id", "phone_hash"),
        UniqueConstraint("workspace_id", "id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    phone_ciphertext: Mapped[bytes]
    phone_hash: Mapped[bytes]
    phone_last4: Mapped[str] = mapped_column(String(4))
    name: Mapped[str] = mapped_column(String(200))
    language: Mapped[str | None] = mapped_column(String(10))
    subject_is_minor: Mapped[bool]
    enquiry_at: Mapped[datetime | None]
    enquiry_source: Mapped[str | None] = mapped_column(String(200))
    fields: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    dnd_categories: Mapped[list[str] | None] = mapped_column(ARRAY(String(40)))
    dnd_checked_at: Mapped[datetime | None]
    opted_out_at: Mapped[datetime | None]
    invalid_reason: Mapped[str | None] = mapped_column(String(100))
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
    final_outcome: Mapped[str | None] = mapped_column(String(40))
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
    approved_by: Mapped[str | None] = mapped_column(String(100))
    approved_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id"),
        _tenant_fk(["knowledge_set_id"], "knowledge_sets"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    knowledge_set_id: Mapped[uuid.UUID]
    filename: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str] = mapped_column(String(64))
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
        Index(None, "campaign_id", "created_at"),
        Index(None, "contact_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    campaign_id: Mapped[uuid.UUID]
    campaign_version_id: Mapped[uuid.UUID]
    contact_id: Mapped[uuid.UUID]
    caller_id_id: Mapped[uuid.UUID | None]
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
    cost_inr: Mapped[Decimal | None]
    recording_key: Mapped[str | None] = mapped_column(String(300))
    transcript_key: Mapped[str | None] = mapped_column(String(300))
    turn_latency: Mapped[dict[str, Any] | None]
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
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    call_attempt_id: Mapped[uuid.UUID]
    label: Mapped[str] = mapped_column(String(40))
    sub_label: Mapped[str] = mapped_column(String(40))
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    fields: Mapped[dict[str, Any]]
    summary: Mapped[str] = mapped_column(Text)
    next_action: Mapped[str] = mapped_column(String(40))
    validation_status: Mapped[str] = mapped_column(String(20))
    model_id: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(40))
    reviewed_by: Mapped[str | None] = mapped_column(String(100))
    reviewed_at: Mapped[datetime | None]
    review_label: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = _created()


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("workspace_id", "idempotency_key"),
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("channel", CHANNELS[1:]), name="channel"),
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
    template_name: Mapped[str] = mapped_column(String(100))
    provider_message_id: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), server_default="queued")
    cost_inr: Mapped[Decimal | None]
    idempotency_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        _tenant_fk(["contact_id"], "contacts"),
        CheckConstraint(_one_of("status", ("open", "acknowledged", "done", "cancelled")), name="status"),
        Index(None, "workspace_id", "status", "due_at"),
    )

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    contact_id: Mapped[uuid.UUID]
    campaign_id: Mapped[uuid.UUID | None]
    outcome_id: Mapped[uuid.UUID | None]
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reason: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), server_default="open")
    due_at: Mapped[datetime]
    acknowledged_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _created()


# --- Usage, credits, audit -------------------------------------------------------------------


class UsageRecord(Base):
    __tablename__ = "usage_records"
    __table_args__ = (Index(None, "workspace_id", "created_at"),)

    id: Mapped[uuid.UUID] = _id()
    workspace_id: Mapped[uuid.UUID] = _workspace()
    source_type: Mapped[str] = mapped_column(String(30))
    source_id: Mapped[uuid.UUID]
    kind: Mapped[str] = mapped_column(String(30))
    quantity: Mapped[Decimal]
    input_tokens: Mapped[int | None]
    cached_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    model: Mapped[str | None] = mapped_column(String(100))
    cost_inr: Mapped[Decimal]
    created_at: Mapped[datetime] = _created()


class CreditEntry(Base):
    """Prepaid credit ledger. The balance is the sum of deltas; rows are never edited."""

    __tablename__ = "credit_ledger"
    __table_args__ = (Index(None, "workspace_id", "created_at"),)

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
        CheckConstraint(_one_of("actor_type", ("api_key", "user", "system", "agent")), name="actor_type"),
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
