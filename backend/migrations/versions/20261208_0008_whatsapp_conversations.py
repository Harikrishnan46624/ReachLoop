"""WhatsApp conversations: interactive replies inside the service window.

messages.kind tells a playbook template ("template") from a free reply to a person's own message
("session"); existing rows are templates. Session replies are sent by a new journey job kind,
whatsapp_reply. Visits booked on WhatsApp reuse visit_bookings with no call attempt.

Revision ID: 5e7a1c3d9b26
Revises: 9d2f5b7c1e84
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5e7a1c3d9b26"
down_revision: str | None = "9d2f5b7c1e84"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "messages", sa.Column("kind", sa.String(length=20), server_default="template", nullable=False)
    )
    op.create_check_constraint(op.f("ck_messages_kind"), "messages", "kind IN ('template', 'session')")
    op.drop_constraint(op.f("ck_journey_jobs_kind"), "journey_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_journey_jobs_kind"),
        "journey_jobs",
        "kind IN ('analyse_call', 'playbook_step', 'whatsapp_reply')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM journey_jobs WHERE kind = 'whatsapp_reply'")
    op.drop_constraint(op.f("ck_journey_jobs_kind"), "journey_jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_journey_jobs_kind"), "journey_jobs", "kind IN ('analyse_call', 'playbook_step')"
    )
    op.execute("DELETE FROM messages WHERE kind = 'session'")
    op.drop_constraint(op.f("ck_messages_kind"), "messages", type_="check")
    op.drop_column("messages", "kind")
