"""Tenant isolation: row-level security, least-privilege grants and append-only tables.

The API connects as reachloop_app and sets app.workspace_id at the start of each
transaction. Every policy compares workspace_id with that setting, so a query that forgets
a filter still cannot read or write another workspace's rows; with no workspace set it sees
nothing at all.

audit_events and campaign_versions are append-only for every role, including the owner.
Deleting a whole workspace therefore goes through a privileged runbook, not the API.

Revision ID: 9c2d41e7a8b0
Revises: 3f81e099b51d
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "9c2d41e7a8b0"
down_revision: str | None = "3f81e099b51d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"

# Table -> privileges the application role gets. Anything not listed is not granted.
TENANT_TABLES: dict[str, str] = {
    "memberships": "SELECT, INSERT, UPDATE, DELETE",
    "caller_ids": "SELECT, INSERT, UPDATE",
    "whatsapp_templates": "SELECT, INSERT, UPDATE",
    "contacts": "SELECT, INSERT, UPDATE, DELETE",
    "consent_records": "SELECT, INSERT",  # proofs are never edited
    "opt_outs": "SELECT, INSERT, UPDATE",  # never deleted: the hash outlives erasure
    "campaigns": "SELECT, INSERT, UPDATE",
    "campaign_versions": "SELECT, INSERT",
    "contact_imports": "SELECT, INSERT, UPDATE",
    "campaign_contacts": "SELECT, INSERT, UPDATE, DELETE",
    "knowledge_sets": "SELECT, INSERT, UPDATE",
    "knowledge_documents": "SELECT, INSERT, UPDATE, DELETE",
    "knowledge_chunks": "SELECT, INSERT, UPDATE, DELETE",
    "call_attempts": "SELECT, INSERT, UPDATE",
    "outcomes": "SELECT, INSERT, UPDATE",
    "messages": "SELECT, INSERT, UPDATE",
    "tasks": "SELECT, INSERT, UPDATE",
    "usage_records": "SELECT, INSERT",
    "credit_ledger": "SELECT, INSERT",
    "audit_events": "SELECT, INSERT",
}

APPEND_ONLY = ("audit_events", "campaign_versions")


def upgrade() -> None:
    op.execute(
        f"""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            CREATE ROLE {APP_ROLE} NOLOGIN NOBYPASSRLS;
          END IF;
        END $$;
        """
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION current_workspace_id() RETURNS uuid
        LANGUAGE sql STABLE
        AS $$ SELECT nullif(current_setting('app.workspace_id', true), '')::uuid $$
        """
    )

    for table, privileges in TENANT_TABLES.items():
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

    # A workspace sees and edits only itself; creating one is an admin operation.
    op.execute("ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE workspaces FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON workspaces
          USING (id = current_workspace_id()) WITH CHECK (id = current_workspace_id())
        """
    )
    op.execute(f"GRANT SELECT, UPDATE ON workspaces TO {APP_ROLE}")

    # Users belong to several workspaces; one is visible through a membership in the current one.
    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE users FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY member_of_workspace ON users USING (
          EXISTS (SELECT 1 FROM memberships m
                  WHERE m.user_id = users.id AND m.workspace_id = current_workspace_id())
        )
        """
    )
    op.execute(f"GRANT SELECT ON users TO {APP_ROLE}")

    # API keys are looked up before the workspace is known, only through this function.
    # RLS is enabled but not forced, so the function's owner can read the table.
    op.execute("ALTER TABLE api_keys ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON api_keys
          USING (workspace_id = current_workspace_id())
          WITH CHECK (workspace_id = current_workspace_id())
        """
    )
    op.execute(f"GRANT SELECT, UPDATE ON api_keys TO {APP_ROLE}")
    op.execute(
        """
        CREATE FUNCTION authenticate_api_key(p_key_hash bytea)
        RETURNS TABLE (api_key_id uuid, workspace_id uuid, role text)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT k.id, k.workspace_id, k.role::text
          FROM api_keys k
          WHERE k.key_hash = p_key_hash AND k.revoked_at IS NULL
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION authenticate_api_key(bytea) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION authenticate_api_key(bytea) TO {APP_ROLE}")

    # Platform DND results hold only phone hashes and categories; every workspace reads them.
    op.execute(f"GRANT SELECT ON dnd_registry TO {APP_ROLE}")

    op.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION forbid_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
        END $$
        """
    )
    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
        )


def downgrade() -> None:
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS forbid_change()")
    op.execute("DROP FUNCTION IF EXISTS authenticate_api_key(bytea)")
    op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {APP_ROLE}")
    op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {APP_ROLE}")
    for table in [*TENANT_TABLES, "workspaces", "api_keys"]:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS member_of_workspace ON users")
    op.execute("ALTER TABLE users NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE users DISABLE ROW LEVEL SECURITY")
    op.execute("DROP FUNCTION IF EXISTS current_workspace_id()")
