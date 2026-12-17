"""A retry asked for from the Calls page.

campaign_contacts gains retry_requested_at: when someone on the team asked for one more call to a
person whose last call was not answered. The dialler calls them next, even past the campaign's
attempt limit, and clears it once that call has a result. Every legal check still applies.

Revision ID: 3c7a9e1d5b20
Revises: 8f2d6b4c1e57
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3c7a9e1d5b20"
down_revision: str | None = "8f2d6b4c1e57"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("campaign_contacts", sa.Column("retry_requested_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("campaign_contacts", "retry_requested_at")
