"""Incoming calls: a phone number people call, answered by a campaign's agent.

inbound_lines maps a number to the workspace and campaign that answer it. A number answers for
one workspace only (unique number). The campaign that answers is a copy of the workspace's
campaign, "[inbound] <name>", archived so the dialler never dials it; its contacts are the
people who called.

inbound_line_workspace(number) finds the workspace a call to the number belongs to, before any
workspace is known. It is SECURITY DEFINER, so row-level security on inbound_lines is enabled but
not forced, as on whatsapp_accounts.

call_attempts.direction says whether we called the person (outbound) or they called us (inbound).

Revision ID: 5e1a7c3b9d42
Revises: 7c4e2a9f1d35
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5e1a7c3b9d42"
down_revision: str | None = "7c4e2a9f1d35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"
FUNCTION = "inbound_line_workspace(text)"


def upgrade() -> None:
    op.add_column(
        "call_attempts",
        sa.Column("direction", sa.String(length=10), server_default="outbound", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_call_attempts_direction"), "call_attempts", "direction IN ('outbound', 'inbound')"
    )

    op.create_table(
        "inbound_lines",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("number_e164", sa.String(length=20), nullable=False),
        sa.Column("source_campaign_id", sa.UUID(), nullable=False),
        sa.Column("answer_campaign_id", sa.UUID(), nullable=False),
        sa.Column("enabled_by", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_inbound_lines_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "source_campaign_id"],
            ["campaigns.workspace_id", "campaigns.id"],
            name=op.f("fk_inbound_lines_workspace_id_source_campaign_id_campaigns"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "answer_campaign_id"],
            ["campaigns.workspace_id", "campaigns.id"],
            name=op.f("fk_inbound_lines_workspace_id_answer_campaign_id_campaigns"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inbound_lines")),
        sa.UniqueConstraint("number_e164", name=op.f("uq_inbound_lines_number_e164")),
    )
    op.execute("ALTER TABLE inbound_lines ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON inbound_lines
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON inbound_lines TO {APP_ROLE}")

    # A call names only the number dialled; this finds its workspace and nothing else.
    op.execute(
        """
        CREATE FUNCTION inbound_line_workspace(p_number text) RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT l.workspace_id FROM inbound_lines AS l WHERE l.number_e164 = p_number
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON inbound_lines")
    op.drop_table("inbound_lines")
    op.drop_constraint(op.f("ck_call_attempts_direction"), "call_attempts", type_="check")
    op.drop_column("call_attempts", "direction")
