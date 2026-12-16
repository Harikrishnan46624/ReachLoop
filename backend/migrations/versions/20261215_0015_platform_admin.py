"""The platform administrator: one operator who runs every workspace.

Platform keys
    platform_admins holds the operators' keys (rlp_...), apart from every workspace's keys. A key is
    looked up only through authenticate_platform_key(), may be held to an IP allowlist, and never
    opens a workspace's own routes: a workspace key never opens the platform's.

Platform sessions
    The API marks a transaction as the platform's by setting app.platform = 'on'. A platform_read
    policy then lets it SELECT across workspaces, on the tables the platform screens count and sum;
    a workspace transaction never sets it, so its policies are unchanged. A platform change to one
    workspace still runs with app.workspace_id set, so its tenant_isolation WITH CHECK confines the
    write, and it is recorded in that workspace's own audit log (actor_type 'platform') as well as
    in platform_audit_events, which is append-only like audit_events.

Support access
    An operator opens a workspace through a short-lived owner key of that workspace, marked with
    api_keys.platform_admin_id. The workspace sees the key in its log; the key expires on its own.

Holds
    workspace_suspensions holds the suspended workspaces: their keys stop signing in (support keys
    excepted), the dialler starts no call and the worker sends nothing for them. platform_controls
    is one row with two platform-wide switches, calls_paused and whatsapp_paused. dialler_runs()
    and platform_holds() report both to the dialler and the worker. Both tables have row-level
    security enabled but not forced, so these SECURITY DEFINER functions can read them.

Revision ID: 7d3f0b8a2c15
Revises: 6a1c9e3f5b72
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7d3f0b8a2c15"
down_revision: str | None = "6a1c9e3f5b72"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"

# Tables a platform session may read across workspaces. Reads only: every write stays per workspace.
PLATFORM_READ = (
    "workspaces",
    "api_keys",
    "credit_ledger",
    "usage_records",
    "campaigns",
    "campaign_runs",
    "contacts",
    "call_attempts",
    "journey_jobs",
    "messages",
    "webhook_endpoints",
)

ACTOR_TYPES_BEFORE = ("api_key", "user", "system", "agent")
ACTOR_TYPES = (*ACTOR_TYPES_BEFORE, "platform")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(f"'{v}'" for v in values)})"


def _platform_only(table: str) -> None:
    op.execute(
        f"CREATE POLICY platform_only ON {table} USING (platform_session()) WITH CHECK (platform_session())"
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION platform_session() RETURNS boolean
        LANGUAGE sql STABLE
        AS $$ SELECT coalesce(current_setting('app.platform', true), '') = 'on' $$
        """
    )

    # --- Platform admins ----------------------------------------------------------------------
    op.create_table(
        "platform_admins",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("key_prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.LargeBinary(), nullable=False),
        sa.Column(
            "allowed_cidrs", postgresql.ARRAY(sa.String(50)), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(100), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.String(100), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_platform_admins")),
        sa.UniqueConstraint("key_hash", name=op.f("uq_platform_admins_key_hash")),
    )
    op.execute("ALTER TABLE platform_admins ENABLE ROW LEVEL SECURITY")
    _platform_only("platform_admins")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON platform_admins TO {APP_ROLE}")
    op.execute(
        """
        CREATE FUNCTION authenticate_platform_key(p_key_hash bytea)
        RETURNS TABLE (admin_id uuid, name text, allowed_cidrs text[], last_used_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT a.id, a.name::text, a.allowed_cidrs::text[], a.last_used_at
          FROM platform_admins a
          WHERE a.key_hash = p_key_hash AND a.revoked_at IS NULL
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION authenticate_platform_key(bytea) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION authenticate_platform_key(bytea) TO {APP_ROLE}")

    # --- The platform's own log ---------------------------------------------------------------
    op.create_table(
        "platform_audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("admin_id", sa.Uuid(), nullable=True),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=True),
        sa.Column("target_type", sa.String(50), nullable=True),
        sa.Column("target_id", sa.String(100), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("ip", sa.String(50), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["platform_admins.id"],
            name=op.f("fk_platform_audit_events_admin_id_platform_admins"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_platform_audit_events_workspace_id_workspaces"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_platform_audit_events")),
    )
    op.create_index(op.f("ix_platform_audit_events_created_at"), "platform_audit_events", ["created_at"])
    op.create_index(
        op.f("ix_platform_audit_events_workspace_id_created_at"),
        "platform_audit_events",
        ["workspace_id", "created_at"],
    )
    op.execute("ALTER TABLE platform_audit_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE platform_audit_events FORCE ROW LEVEL SECURITY")
    _platform_only("platform_audit_events")
    op.execute(f"GRANT SELECT, INSERT ON platform_audit_events TO {APP_ROLE}")
    op.execute(f"GRANT USAGE ON SEQUENCE platform_audit_events_id_seq TO {APP_ROLE}")
    # A deleted workspace sets workspace_id to NULL through its foreign key; nothing else may change a row.
    op.execute(
        """
        CREATE FUNCTION platform_audit_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'UPDATE'
             AND NEW.workspace_id IS NULL AND OLD.workspace_id IS NOT NULL
             AND (to_jsonb(NEW) - 'workspace_id') = (to_jsonb(OLD) - 'workspace_id') THEN
            RETURN NEW;
          END IF;
          IF TG_OP = 'UPDATE'
             AND NEW.admin_id IS NULL AND OLD.admin_id IS NOT NULL
             AND (to_jsonb(NEW) - 'admin_id') = (to_jsonb(OLD) - 'admin_id') THEN
            RETURN NEW;
          END IF;
          RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'insufficient_privilege';
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER platform_audit_events_append_only BEFORE UPDATE OR DELETE ON platform_audit_events "
        "FOR EACH ROW EXECUTE FUNCTION platform_audit_guard()"
    )
    op.execute(
        "CREATE TRIGGER platform_audit_events_no_truncate BEFORE TRUNCATE ON platform_audit_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
    )

    # Workspace logs now also record what an operator did inside a workspace.
    op.drop_constraint(op.f("ck_audit_events_actor_type"), "audit_events", type_="check")
    op.create_check_constraint(
        op.f("ck_audit_events_actor_type"), "audit_events", _in("actor_type", ACTOR_TYPES)
    )

    # --- Holds: suspended workspaces and the platform-wide switches ---------------------------
    op.create_table(
        "workspace_suspensions",
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("suspended_by", sa.String(100), nullable=False),
        sa.Column(
            "suspended_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_workspace_suspensions_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("workspace_id", name=op.f("pk_workspace_suspensions")),
    )
    op.execute("ALTER TABLE workspace_suspensions ENABLE ROW LEVEL SECURITY")
    _platform_only("workspace_suspensions")
    # A workspace may read its own suspension (a support session shows it), never change it.
    op.execute(
        "CREATE POLICY tenant_read ON workspace_suspensions FOR SELECT "
        "USING (workspace_id = current_workspace_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, DELETE ON workspace_suspensions TO {APP_ROLE}")

    op.create_table(
        "platform_controls",
        sa.Column("id", sa.SmallInteger(), server_default=sa.text("1"), autoincrement=False, nullable=False),
        sa.Column("calls_paused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("whatsapp_paused", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("reason", sa.String(300), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_by", sa.String(100), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_platform_controls_singleton")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_platform_controls")),
    )
    op.execute("INSERT INTO platform_controls (id) VALUES (1)")
    op.execute("ALTER TABLE platform_controls ENABLE ROW LEVEL SECURITY")
    _platform_only("platform_controls")
    op.execute(f"GRANT SELECT, UPDATE ON platform_controls TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION platform_holds(p_workspace_id uuid)
        RETURNS TABLE (suspended boolean, calls_paused boolean, whatsapp_paused boolean)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT EXISTS (SELECT 1 FROM workspace_suspensions s WHERE s.workspace_id = p_workspace_id),
                 coalesce((SELECT c.calls_paused FROM platform_controls c WHERE c.id = 1), false),
                 coalesce((SELECT c.whatsapp_paused FROM platform_controls c WHERE c.id = 1), false)
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION platform_holds(uuid) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION platform_holds(uuid) TO {APP_ROLE}")

    op.execute("DROP FUNCTION IF EXISTS dialler_runs()")
    op.execute(
        """
        CREATE FUNCTION dialler_runs()
        RETURNS TABLE (run_id uuid, run_workspace_id uuid, run_campaign_id uuid, run_status text,
                       run_held boolean)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT r.id, r.workspace_id, r.campaign_id, r.status::text,
                 EXISTS (SELECT 1 FROM workspace_suspensions s WHERE s.workspace_id = r.workspace_id)
                 OR coalesce((SELECT c.calls_paused FROM platform_controls c WHERE c.id = 1), false)
            FROM campaign_runs AS r
           WHERE r.status IN ('running', 'paused')
           ORDER BY r.started_at
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION dialler_runs() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION dialler_runs() TO {APP_ROLE}")

    # --- Support keys and sign-in ---------------------------------------------------------------
    op.add_column("api_keys", sa.Column("platform_admin_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_api_keys_platform_admin_id_platform_admins"),
        "api_keys",
        "platform_admins",
        ["platform_admin_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute("DROP FUNCTION IF EXISTS authenticate_api_key(bytea)")
    op.execute(
        """
        CREATE FUNCTION authenticate_api_key(p_key_hash bytea)
        RETURNS TABLE (api_key_id uuid, workspace_id uuid, role text, kind text, scopes text[],
                       allowed_cidrs text[], expires_at timestamptz, last_used_at timestamptz,
                       suspended boolean, support boolean)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT k.id, k.workspace_id, k.role::text, k.kind::text, k.scopes::text[],
                 k.allowed_cidrs::text[], k.expires_at, k.last_used_at,
                 EXISTS (SELECT 1 FROM workspace_suspensions s WHERE s.workspace_id = k.workspace_id),
                 k.platform_admin_id IS NOT NULL
          FROM api_keys k
          WHERE k.key_hash = p_key_hash
            AND k.revoked_at IS NULL
            AND (k.expires_at IS NULL OR k.expires_at > now())
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION authenticate_api_key(bytea) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION authenticate_api_key(bytea) TO {APP_ROLE}")

    # --- Cross-workspace reads, and creating workspaces from the console ----------------------
    for table in PLATFORM_READ:
        op.execute(f"CREATE POLICY platform_read ON {table} FOR SELECT USING (platform_session())")
    # The insert still passes tenant_isolation's WITH CHECK: the new workspace's id is set first.
    op.execute(f"GRANT INSERT ON workspaces TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE INSERT ON workspaces FROM {APP_ROLE}")
    for table in PLATFORM_READ:
        op.execute(f"DROP POLICY IF EXISTS platform_read ON {table}")

    op.execute("DROP FUNCTION IF EXISTS authenticate_api_key(bytea)")
    op.execute(
        """
        CREATE FUNCTION authenticate_api_key(p_key_hash bytea)
        RETURNS TABLE (api_key_id uuid, workspace_id uuid, role text, kind text, scopes text[],
                       allowed_cidrs text[], expires_at timestamptz, last_used_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT k.id, k.workspace_id, k.role::text, k.kind::text, k.scopes::text[],
                 k.allowed_cidrs::text[], k.expires_at, k.last_used_at
          FROM api_keys k
          WHERE k.key_hash = p_key_hash
            AND k.revoked_at IS NULL
            AND (k.expires_at IS NULL OR k.expires_at > now())
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION authenticate_api_key(bytea) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION authenticate_api_key(bytea) TO {APP_ROLE}")
    op.drop_constraint(op.f("fk_api_keys_platform_admin_id_platform_admins"), "api_keys", type_="foreignkey")
    op.drop_column("api_keys", "platform_admin_id")

    op.execute("DROP FUNCTION IF EXISTS dialler_runs()")
    op.execute(
        """
        CREATE FUNCTION dialler_runs()
        RETURNS TABLE (run_id uuid, run_workspace_id uuid, run_campaign_id uuid, run_status text)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT r.id, r.workspace_id, r.campaign_id, r.status::text
            FROM campaign_runs AS r
           WHERE r.status IN ('running', 'paused')
           ORDER BY r.started_at
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION dialler_runs() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION dialler_runs() TO {APP_ROLE}")
    op.execute("DROP FUNCTION IF EXISTS platform_holds(uuid)")
    op.drop_table("platform_controls")
    op.drop_table("workspace_suspensions")

    # Rows an operator wrote stay; the narrower check applies to new rows only.
    op.drop_constraint(op.f("ck_audit_events_actor_type"), "audit_events", type_="check")
    op.execute(
        "ALTER TABLE audit_events ADD CONSTRAINT ck_audit_events_actor_type "
        f"CHECK ({_in('actor_type', ACTOR_TYPES_BEFORE)}) NOT VALID"
    )

    op.drop_table("platform_audit_events")
    op.execute("DROP FUNCTION IF EXISTS platform_audit_guard()")
    op.execute("DROP FUNCTION IF EXISTS authenticate_platform_key(bytea)")
    op.drop_table("platform_admins")
    op.execute("DROP FUNCTION IF EXISTS platform_session()")
