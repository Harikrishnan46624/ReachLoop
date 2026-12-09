"""Contact memory: one timeline and the assistant's notes per contact, across WhatsApp and calls.

conversation_turns is the timeline (WhatsApp messages in and out, analysed calls), with the text
encrypted. contact_memories holds the WhatsApp assistant's encrypted notes, the state of the
person's service window and a per-contact pause. A new journey job kind, assistant_turn, runs the
assistant. Both tables are confined to their workspace by forced row-level security.

Revision ID: 7c4e2a9f1d35
Revises: 3b8d6f2a4c17
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7c4e2a9f1d35"
down_revision: str | None = "3b8d6f2a4c17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"
OLD_KINDS = "kind IN ('analyse_call', 'playbook_step', 'whatsapp_reply')"
NEW_KINDS = "kind IN ('analyse_call', 'playbook_step', 'whatsapp_reply', 'assistant_turn')"


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["workspace_id", "contact_id"],
        ["contacts.workspace_id", "contacts.id"],
        name=op.f(f"fk_{table}_workspace_id_contact_id_contacts"),
        ondelete="CASCADE",
    )


def _workspace_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["workspace_id"],
        ["workspaces.id"],
        name=op.f(f"fk_{table}_workspace_id_workspaces"),
        ondelete="CASCADE",
    )


def _isolate(table: str, privileges: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table}
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    op.execute(f"GRANT {privileges} ON {table} TO {APP_ROLE}")


def upgrade() -> None:
    op.create_table(
        "conversation_turns",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("contact_id", sa.UUID(), nullable=False),
        sa.Column("campaign_id", sa.UUID(), nullable=True),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("speaker", sa.String(length=20), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("content_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_ref", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("channel IN ('whatsapp', 'call')", name=op.f("ck_conversation_turns_channel")),
        sa.CheckConstraint(
            "speaker IN ('person', 'assistant', 'agent', 'counsellor', 'system')",
            name=op.f("ck_conversation_turns_speaker"),
        ),
        _workspace_fk("conversation_turns"),
        _tenant_fk("conversation_turns"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversation_turns")),
        sa.UniqueConstraint(
            "workspace_id", "source_ref", name=op.f("uq_conversation_turns_workspace_id_source_ref")
        ),
    )
    op.create_index(
        op.f("ix_conversation_turns_contact_id_at"), "conversation_turns", ["contact_id", "at"], unique=False
    )
    # The timeline is append-only for the application: it reads and adds, never edits.
    _isolate("conversation_turns", "SELECT, INSERT")

    op.create_table(
        "contact_memories",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("contact_id", sa.UUID(), nullable=False),
        sa.Column("memory_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("version", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=True),
        sa.Column("prompt_version", sa.String(length=40), nullable=True),
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_inbound_number", sa.String(length=40), nullable=True),
        sa.Column("assistant_paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assistant_paused_by", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        _workspace_fk("contact_memories"),
        _tenant_fk("contact_memories"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contact_memories")),
        sa.UniqueConstraint(
            "workspace_id", "contact_id", name=op.f("uq_contact_memories_workspace_id_contact_id")
        ),
    )
    _isolate("contact_memories", "SELECT, INSERT, UPDATE")

    op.drop_constraint(op.f("ck_journey_jobs_kind"), "journey_jobs", type_="check")
    op.create_check_constraint(op.f("ck_journey_jobs_kind"), "journey_jobs", NEW_KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM journey_jobs WHERE kind = 'assistant_turn'")
    op.drop_constraint(op.f("ck_journey_jobs_kind"), "journey_jobs", type_="check")
    op.create_check_constraint(op.f("ck_journey_jobs_kind"), "journey_jobs", OLD_KINDS)
    op.drop_table("contact_memories")
    op.drop_index(op.f("ix_conversation_turns_contact_id_at"), table_name="conversation_turns")
    op.drop_table("conversation_turns")
