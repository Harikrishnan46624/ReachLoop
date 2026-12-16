"""Growth and savings: visits to admissions, counsellors, lead scores, lead sources, A/B and first touch.

Visit attendance
    visit_bookings.status gains attended and no_show, with who marked it, when and how. A reminder's
    "I'll be there" tap sets confirmed_at; the after-visit rating is kept in feedback.

Admissions
    admission_records is the append-only history of the stages a family reached (applied, fee_paid,
    joined, lost). A mistake is voided, never edited: the application role may update only
    voided_at and voided_by. contacts.admission_stage is a cached copy of the latest live record.

Counsellors and lead scores
    counsellors are the people who work leads. A contact can belong to one; a task created without a
    counsellor takes the contact's (trigger tasks_inherit_counsellor), so every follow-up for a family
    reaches the same person. contacts gain a rule-based lead score, tier and its reasons.

Lead sources
    lead_sources take enquiries from website forms (a bearer token) and Meta lead ads (a page id).
    Both are looked up before any workspace is known, through the SECURITY DEFINER functions
    lead_source_by_token and lead_sources_for_meta_page, so row-level security on lead_sources is
    enabled but not forced. lead_intakes records each lead once, keyed on its external id.

Campaign contacts
    first_touch_at: when the campaign's WhatsApp first touch went out, before any call.
    variant: the A/B variant of the campaign's experiment the contact was given.

Merge note: on dev this revision follows 0014 (data-sharing API); re-point down_revision there.

Revision ID: 8f2d6b4c1e57
Revises: 2b8e4d6f1a93
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "8f2d6b4c1e57"
down_revision: str | None = "2b8e4d6f1a93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"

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
MARKED_VIA = ("console", "import", "api")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(f"'{v}'" for v in values)})"


def _tenant_table(table: str, *, force: bool = True) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    if force:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table}
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )


def upgrade() -> None:
    # --- Counsellors -------------------------------------------------------------------------
    op.create_table(
        "counsellors",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("api_key_id", sa.Uuid(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_counsellors_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"],
            ["api_keys.id"],
            name=op.f("fk_counsellors_api_key_id_api_keys"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_counsellors")),
        sa.UniqueConstraint("workspace_id", "id", name=op.f("uq_counsellors_workspace_id_id")),
        sa.UniqueConstraint("workspace_id", "name", name=op.f("uq_counsellors_workspace_id_name")),
    )
    _tenant_table("counsellors")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON counsellors TO {APP_ROLE}")

    # --- Contacts: admission stage, lead score, counsellor ------------------------------------
    op.add_column("contacts", sa.Column("admission_stage", sa.String(20), nullable=True))
    op.add_column("contacts", sa.Column("admission_stage_on", sa.Date(), nullable=True))
    op.add_column("contacts", sa.Column("lead_score", sa.SmallInteger(), nullable=True))
    op.add_column("contacts", sa.Column("lead_tier", sa.String(10), nullable=True))
    op.add_column("contacts", sa.Column("lead_score_reasons", postgresql.JSONB(), nullable=True))
    op.add_column("contacts", sa.Column("lead_scored_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("contacts", sa.Column("counsellor_id", sa.Uuid(), nullable=True))
    op.create_check_constraint(
        op.f("ck_contacts_admission_stage"), "contacts", _in("admission_stage", ADMISSION_STAGES)
    )
    op.create_check_constraint(
        op.f("ck_contacts_lead_tier"), "contacts", _in("lead_tier", ("hot", "warm", "cold"))
    )
    op.create_check_constraint(
        op.f("ck_contacts_lead_score"), "contacts", "lead_score >= 0 AND lead_score <= 100"
    )
    op.create_foreign_key(
        op.f("fk_contacts_workspace_id_counsellor_id_counsellors"),
        "contacts",
        "counsellors",
        ["workspace_id", "counsellor_id"],
        ["workspace_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_index(op.f("ix_contacts_workspace_id_lead_score"), "contacts", ["workspace_id", "lead_score"])

    # --- Tasks: the counsellor who owns them --------------------------------------------------
    op.add_column("tasks", sa.Column("counsellor_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_tasks_workspace_id_counsellor_id_counsellors"),
        "tasks",
        "counsellors",
        ["workspace_id", "counsellor_id"],
        ["workspace_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_index(op.f("ix_tasks_counsellor_id_status"), "tasks", ["counsellor_id", "status"])
    op.execute(
        """
        CREATE FUNCTION tasks_inherit_counsellor() RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $$
        BEGIN
          IF NEW.counsellor_id IS NULL THEN
            SELECT c.counsellor_id INTO NEW.counsellor_id
            FROM contacts AS c
            WHERE c.workspace_id = NEW.workspace_id AND c.id = NEW.contact_id;
          END IF;
          RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER tasks_inherit_counsellor BEFORE INSERT ON tasks "
        "FOR EACH ROW EXECUTE FUNCTION tasks_inherit_counsellor()"
    )

    # --- Campaign contacts: first touch and A/B variant ---------------------------------------
    op.add_column("campaign_contacts", sa.Column("first_touch_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("campaign_contacts", sa.Column("variant", sa.String(24), nullable=True))

    # --- Visit attendance, confirmation and feedback ------------------------------------------
    op.drop_constraint(op.f("ck_visit_bookings_status"), "visit_bookings", type_="check")
    op.create_check_constraint(
        op.f("ck_visit_bookings_status"),
        "visit_bookings",
        _in("status", ("booked", "cancelled", "attended", "no_show")),
    )
    op.add_column(
        "visit_bookings", sa.Column("attendance_marked_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("visit_bookings", sa.Column("attendance_marked_by", sa.String(100), nullable=True))
    op.add_column("visit_bookings", sa.Column("attendance_marked_via", sa.String(10), nullable=True))
    op.add_column("visit_bookings", sa.Column("actual_visitors", sa.Integer(), nullable=True))
    op.add_column("visit_bookings", sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("visit_bookings", sa.Column("feedback", sa.String(10), nullable=True))
    op.create_check_constraint(
        op.f("ck_visit_bookings_attendance_marked_via"),
        "visit_bookings",
        _in("attendance_marked_via", MARKED_VIA),
    )
    op.create_check_constraint(
        op.f("ck_visit_bookings_feedback"), "visit_bookings", _in("feedback", ("great", "okay", "poor"))
    )
    op.create_check_constraint(
        op.f("ck_visit_bookings_actual_visitors"),
        "visit_bookings",
        "actual_visitors >= 0 AND actual_visitors <= 20",
    )

    # --- Admission records --------------------------------------------------------------------
    op.create_table(
        "admission_records",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("contact_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(20), nullable=False),
        sa.Column("lost_reason", sa.String(40), nullable=True),
        sa.Column("occurred_on", sa.Date(), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("recorded_by", sa.String(100), nullable=False),
        sa.Column("external_ref", sa.String(100), nullable=True),
        sa.Column("attributed_campaign_id", sa.Uuid(), nullable=True),
        sa.Column("attribution_rule", sa.String(10), nullable=False),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_by", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("stage", ADMISSION_STAGES), name=op.f("ck_admission_records_stage")),
        sa.CheckConstraint(_in("lost_reason", LOST_REASONS), name=op.f("ck_admission_records_lost_reason")),
        sa.CheckConstraint(
            "(stage = 'lost') = (lost_reason IS NOT NULL)",
            name=op.f("ck_admission_records_lost_reason_needed"),
        ),
        sa.CheckConstraint(_in("source", MARKED_VIA), name=op.f("ck_admission_records_source")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_admission_records_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "contact_id"],
            ["contacts.workspace_id", "contacts.id"],
            name=op.f("fk_admission_records_workspace_id_contact_id_contacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admission_records")),
    )
    op.create_index(
        op.f("ix_admission_records_contact_id_stage_occurred_on"),
        "admission_records",
        ["contact_id", "stage", "occurred_on"],
    )
    op.create_index(
        op.f("ix_admission_records_workspace_id_occurred_on"),
        "admission_records",
        ["workspace_id", "occurred_on"],
    )
    op.create_index(
        op.f("ix_admission_records_attributed_campaign_id"), "admission_records", ["attributed_campaign_id"]
    )
    _tenant_table("admission_records")
    # Append-only: a record is voided, never edited or deleted (erasure removes it with the contact).
    op.execute(f"GRANT SELECT, INSERT ON admission_records TO {APP_ROLE}")
    op.execute(f"GRANT UPDATE (voided_at, voided_by) ON admission_records TO {APP_ROLE}")

    # --- Lead sources and intakes -------------------------------------------------------------
    op.create_table(
        "lead_sources",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("campaign_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("token_prefix", sa.String(16), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("meta_page_id", sa.String(40), nullable=True),
        sa.Column(
            "meta_form_ids", postgresql.ARRAY(sa.String(40)), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("meta_access_token_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column("lead_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_lead_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("kind", ("webhook", "meta_lead_ads")), name=op.f("ck_lead_sources_kind")),
        sa.CheckConstraint(_in("status", ("active", "disabled")), name=op.f("ck_lead_sources_status")),
        sa.CheckConstraint(
            "kind <> 'meta_lead_ads' OR meta_page_id IS NOT NULL", name=op.f("ck_lead_sources_meta_page")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_lead_sources_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "campaign_id"],
            ["campaigns.workspace_id", "campaigns.id"],
            name=op.f("fk_lead_sources_workspace_id_campaign_id_campaigns"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lead_sources")),
        sa.UniqueConstraint("workspace_id", "id", name=op.f("uq_lead_sources_workspace_id_id")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_lead_sources_token_hash")),
    )
    op.create_index(op.f("ix_lead_sources_meta_page_id"), "lead_sources", ["meta_page_id"])
    _tenant_table("lead_sources", force=False)
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON lead_sources TO {APP_ROLE}")

    op.create_table(
        "lead_intakes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("external_id", sa.String(100), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.String(200), nullable=True),
        sa.Column("contact_id", sa.Uuid(), nullable=True),
        sa.Column("import_id", sa.Uuid(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            _in("status", ("accepted", "rejected", "failed")), name=op.f("ck_lead_intakes_status")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_lead_intakes_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_id"],
            ["lead_sources.workspace_id", "lead_sources.id"],
            name=op.f("fk_lead_intakes_workspace_id_source_id_lead_sources"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "contact_id"],
            ["contacts.workspace_id", "contacts.id"],
            name=op.f("fk_lead_intakes_workspace_id_contact_id_contacts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lead_intakes")),
        sa.UniqueConstraint("source_id", "external_id", name=op.f("uq_lead_intakes_source_id_external_id")),
    )
    op.create_index(
        op.f("ix_lead_intakes_workspace_id_received_at"), "lead_intakes", ["workspace_id", "received_at"]
    )
    _tenant_table("lead_intakes")
    op.execute(f"GRANT SELECT, INSERT ON lead_intakes TO {APP_ROLE}")

    for definition in (
        """
        CREATE FUNCTION lead_source_by_token(p_token_hash bytea)
        RETURNS TABLE (source_id uuid, workspace_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT s.id, s.workspace_id FROM lead_sources AS s
          WHERE s.token_hash = p_token_hash AND s.status = 'active'
        $$
        """,
        """
        CREATE FUNCTION lead_sources_for_meta_page(p_page_id text)
        RETURNS TABLE (source_id uuid, workspace_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT s.id, s.workspace_id FROM lead_sources AS s
          WHERE s.meta_page_id = p_page_id AND s.kind = 'meta_lead_ads' AND s.status = 'active'
        $$
        """,
    ):
        op.execute(definition)
    for signature in ("lead_source_by_token(bytea)", "lead_sources_for_meta_page(text)"):
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS lead_sources_for_meta_page(text)")
    op.execute("DROP FUNCTION IF EXISTS lead_source_by_token(bytea)")
    for table in ("lead_intakes", "lead_sources", "admission_records"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_table("lead_intakes")
    op.drop_table("lead_sources")
    op.drop_table("admission_records")

    for name in ("actual_visitors", "feedback", "attendance_marked_via", "status"):
        op.drop_constraint(op.f(f"ck_visit_bookings_{name}"), "visit_bookings", type_="check")
    op.execute("UPDATE visit_bookings SET status = 'booked' WHERE status IN ('attended', 'no_show')")
    op.create_check_constraint(
        op.f("ck_visit_bookings_status"), "visit_bookings", _in("status", ("booked", "cancelled"))
    )
    for column in (
        "feedback",
        "confirmed_at",
        "actual_visitors",
        "attendance_marked_via",
        "attendance_marked_by",
        "attendance_marked_at",
    ):
        op.drop_column("visit_bookings", column)

    op.drop_column("campaign_contacts", "variant")
    op.drop_column("campaign_contacts", "first_touch_at")

    op.execute("DROP TRIGGER IF EXISTS tasks_inherit_counsellor ON tasks")
    op.execute("DROP FUNCTION IF EXISTS tasks_inherit_counsellor()")
    op.drop_index(op.f("ix_tasks_counsellor_id_status"), table_name="tasks")
    op.drop_constraint(op.f("fk_tasks_workspace_id_counsellor_id_counsellors"), "tasks", type_="foreignkey")
    op.drop_column("tasks", "counsellor_id")

    op.drop_index(op.f("ix_contacts_workspace_id_lead_score"), table_name="contacts")
    op.drop_constraint(
        op.f("fk_contacts_workspace_id_counsellor_id_counsellors"), "contacts", type_="foreignkey"
    )
    for name in ("lead_score", "lead_tier", "admission_stage"):
        op.drop_constraint(op.f(f"ck_contacts_{name}"), "contacts", type_="check")
    for column in (
        "counsellor_id",
        "lead_scored_at",
        "lead_score_reasons",
        "lead_tier",
        "lead_score",
        "admission_stage_on",
        "admission_stage",
    ):
        op.drop_column("contacts", column)

    op.execute("DROP POLICY IF EXISTS tenant_isolation ON counsellors")
    op.drop_table("counsellors")
