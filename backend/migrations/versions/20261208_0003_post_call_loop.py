"""Post-call loop: journey jobs, outcome review and analysis records, task and message details.

journey_jobs holds every durable step of a contact's journey (analysing a call, each playbook
step). Workers find due jobs across workspaces only through claim_journey_jobs(), which returns
ids and workspace ids and leases the jobs; each job then runs inside its own workspace, under
row-level security. RLS on journey_jobs is enabled but not forced, as on api_keys, so that the
function's owner can see every workspace's due jobs while the application role cannot.

Revision ID: 5b7e0c3a9d14
Revises: 9c2d41e7a8b0
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "5b7e0c3a9d14"
down_revision: str | None = "9c2d41e7a8b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"


def _tenant_fk(table: str, column: str, parent: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["workspace_id", column],
        [f"{parent}.workspace_id", f"{parent}.id"],
        name=op.f(f"fk_{table}_workspace_id_{column}_{parent}"),
        ondelete=ondelete,
    )


def upgrade() -> None:
    op.create_table(
        "journey_jobs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("contact_id", sa.UUID(), nullable=False),
        sa.Column("campaign_id", sa.UUID(), nullable=False),
        sa.Column("campaign_version_id", sa.UUID(), nullable=False),
        sa.Column("call_attempt_id", sa.UUID(), nullable=True),
        sa.Column("outcome_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column(
            "step",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="scheduled", nullable=False),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('analyse_call', 'playbook_step')", name=op.f("ck_journey_jobs_kind")),
        sa.CheckConstraint(
            "status IN ('scheduled', 'running', 'done', 'skipped', 'failed')",
            name=op.f("ck_journey_jobs_status"),
        ),
        _tenant_fk("journey_jobs", "call_attempt_id", "call_attempts", "CASCADE"),
        _tenant_fk("journey_jobs", "campaign_id", "campaigns", "CASCADE"),
        _tenant_fk("journey_jobs", "campaign_version_id", "campaign_versions", "RESTRICT"),
        _tenant_fk("journey_jobs", "contact_id", "contacts", "CASCADE"),
        _tenant_fk("journey_jobs", "outcome_id", "outcomes", "CASCADE"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_journey_jobs_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_journey_jobs")),
        sa.UniqueConstraint(
            "workspace_id", "idempotency_key", name=op.f("uq_journey_jobs_workspace_id_idempotency_key")
        ),
    )
    op.create_index(op.f("ix_journey_jobs_contact_id"), "journey_jobs", ["contact_id"], unique=False)
    op.create_index(
        "ix_journey_jobs_due",
        "journey_jobs",
        ["run_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('scheduled', 'running')"),
    )

    op.add_column("messages", sa.Column("template_language", sa.String(length=10), nullable=True))
    op.add_column("messages", sa.Column("error", sa.String(length=200), nullable=True))
    op.add_column("messages", sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("outcomes", sa.Column("language", sa.String(length=10), nullable=True))
    op.add_column(
        "outcomes",
        sa.Column(
            "analysis",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("outcomes", sa.Column("review", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("outcomes", sa.Column("actioned_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        op.f("ix_outcomes_workspace_id_validation_status_created_at"),
        "outcomes",
        ["workspace_id", "validation_status", "created_at"],
        unique=False,
    )

    op.add_column(
        "tasks", sa.Column("kind", sa.String(length=20), server_default="follow_up", nullable=False)
    )
    op.add_column("tasks", sa.Column("acknowledged_by", sa.String(length=100), nullable=True))
    op.add_column("tasks", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tasks", sa.Column("completed_by", sa.String(length=100), nullable=True))
    op.create_check_constraint(
        op.f("ck_tasks_kind"), "tasks", "kind IN ('follow_up', 'review', 'question', 'reply')"
    )
    op.create_foreign_key(
        op.f("fk_tasks_workspace_id_outcome_id_outcomes"),
        "tasks",
        "outcomes",
        ["workspace_id", "outcome_id"],
        ["workspace_id", "id"],
        ondelete="CASCADE",
    )

    # --- Tenant isolation for journey_jobs ----------------------------------------------------
    op.execute("ALTER TABLE journey_jobs ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON journey_jobs
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON journey_jobs TO {APP_ROLE}")

    # Lease due jobs to a worker. A job whose lease ran out (its worker died) is due again.
    # p_now comes from the caller so the schedule follows the application's clock.
    op.execute(
        """
        CREATE FUNCTION claim_journey_jobs(p_now timestamptz, p_limit integer, p_lease_seconds integer)
        RETURNS TABLE (job_id uuid, job_workspace_id uuid)
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          UPDATE journey_jobs AS j
             SET status = 'running',
                 attempts = j.attempts + 1,
                 locked_until = p_now + make_interval(secs => p_lease_seconds),
                 updated_at = now()
           WHERE j.id IN (
                 SELECT q.id FROM journey_jobs AS q
                  WHERE (q.status = 'scheduled' AND q.run_at <= p_now)
                     OR (q.status = 'running' AND q.locked_until < p_now)
                  ORDER BY q.run_at
                  LIMIT greatest(least(p_limit, 100), 0)
                  FOR UPDATE SKIP LOCKED)
          RETURNING j.id, j.workspace_id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION claim_journey_jobs(timestamptz, integer, integer) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION claim_journey_jobs(timestamptz, integer, integer) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS claim_journey_jobs(timestamptz, integer, integer)")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON journey_jobs")

    op.drop_constraint(op.f("fk_tasks_workspace_id_outcome_id_outcomes"), "tasks", type_="foreignkey")
    op.drop_constraint(op.f("ck_tasks_kind"), "tasks", type_="check")
    op.drop_column("tasks", "completed_by")
    op.drop_column("tasks", "completed_at")
    op.drop_column("tasks", "acknowledged_by")
    op.drop_column("tasks", "kind")
    op.drop_index(op.f("ix_outcomes_workspace_id_validation_status_created_at"), table_name="outcomes")
    op.drop_column("outcomes", "actioned_at")
    op.drop_column("outcomes", "review")
    op.drop_column("outcomes", "analysis")
    op.drop_column("outcomes", "language")
    op.drop_column("messages", "sent_at")
    op.drop_column("messages", "error")
    op.drop_column("messages", "template_language")
    op.drop_index(
        "ix_journey_jobs_due",
        table_name="journey_jobs",
        postgresql_where=sa.text("status IN ('scheduled', 'running')"),
    )
    op.drop_index(op.f("ix_journey_jobs_contact_id"), table_name="journey_jobs")
    op.drop_table("journey_jobs")
