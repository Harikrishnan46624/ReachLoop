"""Mark call attempts closed by a sweep, so a late result can still be recorded.

A call whose result has not arrived ten minutes after its hard stop is closed as a platform
failure by the dialler (or, for inbound and test calls, by the next call on the same copy).
call_attempts.swept_at records when that happened. Sarvam's result can still arrive after the
sweep while the call token is valid: it then replaces the sweep's placeholder instead of being
refused, so the transcript and the person's answer are kept.

Revision ID: 2b8e4d6f1a93
Revises: 9d3f5b1e7a28
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2b8e4d6f1a93"
down_revision: str | None = "9d3f5b1e7a28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("call_attempts", sa.Column("swept_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("call_attempts", "swept_at")
