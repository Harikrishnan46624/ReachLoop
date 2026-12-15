"""Journey costs: every usage line names its journey and step, its unit and its price version.

Adds campaign, contact, call attempt and journey job ids to usage_records, so cost sums per step,
per journey and per campaign without joining through each source table. cost_inr widens to six
places: a short embedding query or a cached prompt costs a fraction of a paisa. Existing lines are
backfilled from their call attempts, messages and journey jobs.

usage_records keeps its row-level security and its SELECT, INSERT grant.

Revision ID: b3d9e6f1a2c7
Revises: 7e1f2a4c6b90
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3d9e6f1a2c7"
down_revision: str | None = "7e1f2a4c6b90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("usage_records", sa.Column("campaign_id", sa.UUID(), nullable=True))
    op.add_column("usage_records", sa.Column("contact_id", sa.UUID(), nullable=True))
    op.add_column("usage_records", sa.Column("call_attempt_id", sa.UUID(), nullable=True))
    op.add_column("usage_records", sa.Column("journey_job_id", sa.UUID(), nullable=True))
    op.add_column("usage_records", sa.Column("unit", sa.String(length=20), nullable=True))
    op.add_column("usage_records", sa.Column("price_version", sa.String(length=60), nullable=True))
    op.alter_column(
        "usage_records",
        "cost_inr",
        existing_type=sa.Numeric(precision=14, scale=4),
        type_=sa.Numeric(precision=16, scale=6),
        existing_nullable=False,
    )
    op.create_index(
        op.f("ix_usage_records_campaign_id_contact_id"),
        "usage_records",
        ["campaign_id", "contact_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_usage_records_call_attempt_id"), "usage_records", ["call_attempt_id"], unique=False
    )
    op.create_index(
        op.f("ix_usage_records_journey_job_id"), "usage_records", ["journey_job_id"], unique=False
    )

    # --- Backfill ------------------------------------------------------------------------------
    # Lines from a call: the call itself, and its analysis.
    op.execute(
        """
        UPDATE usage_records AS u
           SET call_attempt_id = a.id, campaign_id = a.campaign_id, contact_id = a.contact_id
          FROM call_attempts AS a
         WHERE u.source_type = 'call_attempt' AND a.id = u.source_id AND a.workspace_id = u.workspace_id
        """
    )
    op.execute(
        """
        UPDATE usage_records AS u
           SET journey_job_id = j.id
          FROM journey_jobs AS j
         WHERE u.kind = 'llm:call_analysis' AND j.kind = 'analyse_call'
           AND j.call_attempt_id = u.source_id AND j.workspace_id = u.workspace_id
        """
    )
    # Messages: the playbook step that sent them, found by the send's idempotency key.
    op.execute(
        """
        UPDATE usage_records AS u
           SET campaign_id = m.campaign_id, contact_id = m.contact_id,
               journey_job_id = j.id, call_attempt_id = j.call_attempt_id
          FROM messages AS m
          LEFT JOIN journey_jobs AS j
            ON j.workspace_id = m.workspace_id AND 'whatsapp:' || j.idempotency_key = m.idempotency_key
         WHERE u.source_type = 'message' AND m.id = u.source_id AND m.workspace_id = u.workspace_id
        """
    )
    # Analysis lines counted requests, not tokens; every model line now counts tokens.
    op.execute(
        """
        UPDATE usage_records
           SET quantity = COALESCE(input_tokens, 0) + COALESCE(output_tokens, 0)
         WHERE kind = 'llm:call_analysis'
        """
    )
    op.execute(
        """
        UPDATE usage_records
           SET unit = CASE
                 WHEN kind LIKE 'llm:%' THEN 'token'
                 WHEN kind = 'voice:stt' THEN 'second'
                 WHEN kind = 'voice:tts' THEN 'character'
                 WHEN kind LIKE 'whatsapp:%' THEN 'message'
               END
         WHERE unit IS NULL
        """
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_usage_records_journey_job_id"), table_name="usage_records")
    op.drop_index(op.f("ix_usage_records_call_attempt_id"), table_name="usage_records")
    op.drop_index(op.f("ix_usage_records_campaign_id_contact_id"), table_name="usage_records")
    op.alter_column(
        "usage_records",
        "cost_inr",
        existing_type=sa.Numeric(precision=16, scale=6),
        type_=sa.Numeric(precision=14, scale=4),
        existing_nullable=False,
    )
    op.drop_column("usage_records", "price_version")
    op.drop_column("usage_records", "unit")
    op.drop_column("usage_records", "journey_job_id")
    op.drop_column("usage_records", "call_attempt_id")
    op.drop_column("usage_records", "contact_id")
    op.drop_column("usage_records", "campaign_id")
