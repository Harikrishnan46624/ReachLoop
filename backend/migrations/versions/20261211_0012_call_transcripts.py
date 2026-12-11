"""Call transcripts in the database instead of JSON files in object storage.

call_transcripts holds one row per call that connected: the whole transcript (turns and tool log)
as JSON encrypted with the workspace key, plus its times and counts in clear for listing,
filtering and measuring calls. The application only reads and adds rows; a transcript is written
once at hang-up. Rows go with their call attempt. Forced row-level security confines the table
to its workspace.

call_attempts.transcript_key, the object key of the old JSON file, is dropped. Transcripts
already written as files are copied in with `python -m reachloop.cli import-transcripts`, which
reads them from REACHLOOP_OBJECT_DIR; the files themselves are left in place.

Downgrading drops the table, and with it every transcript written since this revision.

Revision ID: 9d3f5b1e7a28
Revises: 5e1a7c3b9d42
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "9d3f5b1e7a28"
down_revision: str | None = "5e1a7c3b9d42"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"


def upgrade() -> None:
    op.create_table(
        "call_transcripts",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("call_attempt_id", sa.UUID(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("opening_language", sa.String(length=10), nullable=False),
        sa.Column("end_reason", sa.String(length=100), nullable=True),
        sa.Column("turn_count", sa.Integer(), nullable=False),
        sa.Column("caller_words", sa.Integer(), nullable=False),
        sa.Column("tool_call_count", sa.Integer(), nullable=False),
        sa.Column("tools_used", postgresql.ARRAY(sa.String(length=40)), nullable=False),
        sa.Column("content_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_call_transcripts_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "call_attempt_id"],
            ["call_attempts.workspace_id", "call_attempts.id"],
            name=op.f("fk_call_transcripts_workspace_id_call_attempt_id_call_attempts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_call_transcripts")),
        sa.UniqueConstraint("call_attempt_id", name=op.f("uq_call_transcripts_call_attempt_id")),
    )
    op.create_index(
        op.f("ix_call_transcripts_workspace_id_started_at"),
        "call_transcripts",
        ["workspace_id", "started_at"],
        unique=False,
    )
    op.execute("ALTER TABLE call_transcripts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE call_transcripts FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON call_transcripts
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    # Written once at hang-up and never edited by the application.
    op.execute(f"GRANT SELECT, INSERT ON call_transcripts TO {APP_ROLE}")

    op.drop_column("call_attempts", "transcript_key")


def downgrade() -> None:
    op.add_column("call_attempts", sa.Column("transcript_key", sa.String(length=300), nullable=True))
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON call_transcripts")
    op.drop_index(op.f("ix_call_transcripts_workspace_id_started_at"), table_name="call_transcripts")
    op.drop_table("call_transcripts")
