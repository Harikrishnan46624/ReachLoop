"""A workspace may connect a WhatsApp Business number of its own; otherwise it uses the platform's.

whatsapp_accounts holds the numbers workspaces connected. A workspace has at most one active
number (a partial unique index); a number it disconnects or replaces stays on record as
'disconnected', with its access token erased, so replies and STOP sent to it still reach the
workspace. A phone number id belongs to one workspace only.

whatsapp_account_workspace(phone number id) finds the workspace a webhook for a connected number
belongs to. It is SECURITY DEFINER, so row-level security on whatsapp_accounts is enabled but
not forced, as on whatsapp_sends. Sends from the platform's number are still routed through
whatsapp_sends.

Revision ID: 9d2f5b7c1e84
Revises: 4a8c2e6d0f13
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9d2f5b7c1e84"
down_revision: str | None = "4a8c2e6d0f13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"
FUNCTION = "whatsapp_account_workspace(text)"


def upgrade() -> None:
    op.create_table(
        "whatsapp_accounts",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("phone_number_id", sa.String(length=40), nullable=False),
        sa.Column("waba_id", sa.String(length=40), nullable=False),
        sa.Column("display_number", sa.String(length=20), nullable=False),
        sa.Column("access_token_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="active", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('active', 'disconnected')", name=op.f("ck_whatsapp_accounts_status")),
        sa.CheckConstraint(
            "status = 'disconnected' OR access_token_ciphertext IS NOT NULL",
            name=op.f("ck_whatsapp_accounts_active_has_token"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_whatsapp_accounts_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_whatsapp_accounts")),
        sa.UniqueConstraint("phone_number_id", name=op.f("uq_whatsapp_accounts_phone_number_id")),
    )
    op.create_index(
        "uq_whatsapp_accounts_active_workspace",
        "whatsapp_accounts",
        ["workspace_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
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

    # Webhooks name the provider's phone number id; this finds its workspace and nothing else.
    # A disconnected number still routes, so a STOP sent to it is honoured.
    op.execute(
        """
        CREATE FUNCTION whatsapp_account_workspace(p_phone_number_id text) RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT a.workspace_id FROM whatsapp_accounts AS a WHERE a.phone_number_id = p_phone_number_id
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON whatsapp_accounts")
    op.drop_index("uq_whatsapp_accounts_active_workspace", table_name="whatsapp_accounts")
    op.drop_table("whatsapp_accounts")
