"""One platform WhatsApp number for every workspace.

Workspaces no longer connect a number of their own, so whatsapp_accounts and its lookup
whatsapp_account_workspace go. Every message sent from the platform number is recorded in
whatsapp_sends with the workspace that sent it and the recipient's phone hash, because a webhook
names only the provider's message id and the sender's phone:

- whatsapp_message_workspace(message id) finds the workspace that sent a message, for delivery
  statuses and for replies that quote a message;
- whatsapp_recipient_workspaces(phone hash) lists the workspaces that have messaged a person,
  most recent first, for other replies and for STOP.

Both are SECURITY DEFINER functions, so row-level security on whatsapp_sends is enabled but not
forced, as on campaign_runs. The application role may insert rows for its own workspace only.

Revision ID: 4a8c2e6d0f13
Revises: b3d9e6f1a2c7
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "4a8c2e6d0f13"
down_revision: str | None = "b3d9e6f1a2c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"
FUNCTIONS = ("whatsapp_message_workspace(text)", "whatsapp_recipient_workspaces(bytea)")


def upgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS whatsapp_account_workspace(text)")
    op.drop_table("whatsapp_accounts")

    op.create_table(
        "whatsapp_sends",
        sa.Column("provider_message_id", sa.String(length=200), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("phone_hash", sa.LargeBinary(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_whatsapp_sends_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("provider_message_id", name=op.f("pk_whatsapp_sends")),
    )
    op.create_index(
        op.f("ix_whatsapp_sends_phone_hash_sent_at"),
        "whatsapp_sends",
        ["phone_hash", "sent_at"],
        unique=False,
    )
    op.execute("ALTER TABLE whatsapp_sends ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON whatsapp_sends
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    op.execute(f"GRANT SELECT, INSERT ON whatsapp_sends TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION whatsapp_message_workspace(p_message_id text) RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT s.workspace_id FROM whatsapp_sends AS s WHERE s.provider_message_id = p_message_id
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION whatsapp_recipient_workspaces(p_phone_hash bytea)
        RETURNS TABLE (recipient_workspace_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT s.workspace_id FROM whatsapp_sends AS s
           WHERE s.phone_hash = p_phone_hash
           GROUP BY s.workspace_id
           ORDER BY max(s.sent_at) DESC
        $$
        """
    )
    for signature in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {APP_ROLE}")


def downgrade() -> None:
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {signature}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON whatsapp_sends")
    op.drop_index(op.f("ix_whatsapp_sends_phone_hash_sent_at"), table_name="whatsapp_sends")
    op.drop_table("whatsapp_sends")

    # The per-workspace accounts table as revision 7e1f2a4c6b90 made it, empty.
    op.create_table(
        "whatsapp_accounts",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("phone_number_id", sa.String(length=40), nullable=False),
        sa.Column("waba_id", sa.String(length=40), nullable=False),
        sa.Column("display_number", sa.String(length=20), nullable=False),
        sa.Column("access_token_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('active', 'disabled')", name=op.f("ck_whatsapp_accounts_status")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_whatsapp_accounts_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_whatsapp_accounts")),
        sa.UniqueConstraint("phone_number_id", name=op.f("uq_whatsapp_accounts_phone_number_id")),
        sa.UniqueConstraint("workspace_id", name=op.f("uq_whatsapp_accounts_workspace_id")),
    )
    op.execute("ALTER TABLE whatsapp_accounts ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON whatsapp_accounts
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON whatsapp_accounts TO {APP_ROLE}")
    op.execute(
        """
        CREATE FUNCTION whatsapp_account_workspace(p_phone_number_id text) RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT a.workspace_id FROM whatsapp_accounts AS a
           WHERE a.phone_number_id = p_phone_number_id AND a.status = 'active'
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION whatsapp_account_workspace(text) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION whatsapp_account_workspace(text) TO {APP_ROLE}")
