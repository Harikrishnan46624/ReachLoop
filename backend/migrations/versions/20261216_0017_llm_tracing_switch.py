"""The platform admin's switch for language-model tracing (Langfuse).

platform_controls gains llm_tracing, on by default. The environment still decides whether a process
can trace at all (REACHLOOP_LANGFUSE_ENABLED, the base URL and keys); this switch lets a platform
admin turn tracing off and on again from the console without a restart. Every process reads it
through platform_tracing_on(), a SECURITY DEFINER function like platform_holds(), because a
workspace transaction cannot read platform_controls itself.

Revision ID: 9b4e2f7a1c38
Revises: c41e7a9d2f06
Create Date: 2026-12-16
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9b4e2f7a1c38"
down_revision: str | None = "c41e7a9d2f06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"


def upgrade() -> None:
    op.add_column(
        "platform_controls",
        sa.Column("llm_tracing", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.execute(
        """
        CREATE FUNCTION platform_tracing_on() RETURNS boolean
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$ SELECT coalesce((SELECT c.llm_tracing FROM platform_controls c WHERE c.id = 1), true) $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION platform_tracing_on() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION platform_tracing_on() TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION platform_tracing_on()")
    op.drop_column("platform_controls", "llm_tracing")
