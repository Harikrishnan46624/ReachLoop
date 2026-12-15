"""Optional contact name: a contact list needs only the number and the student's name.

A contact imported without a parent or guardian name keeps name NULL; the agent then speaks the
opening line written for an unknown name. Downgrading fills those rows with an empty string.

Revision ID: 3b8d6f2a4c17
Revises: 5e7a1c3d9b26
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "3b8d6f2a4c17"
down_revision: str | None = "5e7a1c3d9b26"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("contacts", "name", existing_type=sa.String(length=200), nullable=True)


def downgrade() -> None:
    op.execute("UPDATE contacts SET name = '' WHERE name IS NULL")
    op.alter_column("contacts", "name", existing_type=sa.String(length=200), nullable=False)
