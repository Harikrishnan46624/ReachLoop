"""The data-sharing API: scoped data keys, a change feed, and signed webhooks.

Data keys
    api_keys gains `kind`. A console key ("console") signs in to the web console, as before. A data
    key ("data") reads only /v1/data/*, and carries its scopes, a purpose, a required expiry, an
    optional IP allowlist and its last-used time. authenticate_api_key() now refuses expired keys
    and returns the new columns, so each route family can refuse the other kind. Owners and admins
    create data keys in the console, so the application role may now INSERT into api_keys; row-level
    security still confines the insert to the caller's workspace.

The change feed (data_events)
    Triggers on contacts, campaign_contacts, call_attempts, outcomes and visit_bookings write an
    event in the same transaction as the change, so no code path can change shared data without one.
    An event holds the object's type and id, never personal data: a reader fetches the object with
    its own key, so its scopes apply. Each event records its transaction id (txid). Readers page by
    (txid, id) and only see events from transactions older than every one still running, so an
    event that commits late can never fall behind a reader's cursor.

Webhooks
    webhook_endpoints holds each workspace's receivers; the signing secret is encrypted with the
    workspace key. The same trigger fans each event out to the subscribed endpoints as
    webhook_deliveries, which workers lease across workspaces with claim_webhook_deliveries(), as
    journey jobs are leased. Old events and finished deliveries are removed by
    prune_data_events().

The trigger function and the claim and prune functions are SECURITY DEFINER, so row-level security
on the three new tables is enabled but not forced (as on journey_jobs): their owner writes and
leases rows across workspaces, while the application role sees only its own workspace's rows.

Revision ID: 6a1c9e3f5b72
Revises: 2b8e4d6f1a93
Create Date: 2026-12-15
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "6a1c9e3f5b72"
down_revision: str | None = "2b8e4d6f1a93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"

# The event types the triggers write. Kept in step with reachloop.services.data_events.EVENT_TYPES.
EVENT_TYPES = (
    "contact.created",
    "contact.updated",
    "contact.opted_out",
    "contact.erased",
    "enrolment.updated",
    "call.completed",
    "call.updated",
    "call.analysed",
    "call.reviewed",
    "visit.booked",
    "visit.cancelled",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(f"'{v}'" for v in values)})"


def upgrade() -> None:
    # --- Data keys --------------------------------------------------------------------------
    op.add_column("api_keys", sa.Column("kind", sa.String(10), nullable=False, server_default="console"))
    op.add_column(
        "api_keys",
        sa.Column("scopes", postgresql.ARRAY(sa.String(40)), nullable=False, server_default=sa.text("'{}'")),
    )
    op.add_column("api_keys", sa.Column("purpose", sa.String(300), nullable=True))
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "api_keys",
        sa.Column(
            "allowed_cidrs", postgresql.ARRAY(sa.String(50)), nullable=False, server_default=sa.text("'{}'")
        ),
    )
    op.add_column("api_keys", sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("api_keys", sa.Column("created_by", sa.String(100), nullable=True))
    op.add_column("api_keys", sa.Column("revoked_by", sa.String(100), nullable=True))
    op.create_check_constraint(op.f("ck_api_keys_kind"), "api_keys", _in("kind", ("console", "data")))
    # A data key always says what it is for, what it may read, and when it stops working.
    op.create_check_constraint(
        op.f("ck_api_keys_data_key"),
        "api_keys",
        "kind <> 'data' OR (cardinality(scopes) > 0 AND purpose IS NOT NULL AND expires_at IS NOT NULL)",
    )
    op.create_index(op.f("ix_api_keys_workspace_id_kind"), "api_keys", ["workspace_id", "kind"])
    op.execute(f"GRANT INSERT ON api_keys TO {APP_ROLE}")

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

    # --- Webhook endpoints ------------------------------------------------------------------
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("description", sa.String(200), nullable=True),
        sa.Column("event_types", postgresql.ARRAY(sa.String(40)), nullable=False),
        sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("previous_secret_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("previous_secret_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column("disabled_reason", sa.String(200), nullable=True),
        sa.Column("consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("status", ("active", "disabled")), name=op.f("ck_webhook_endpoints_status")),
        sa.CheckConstraint("cardinality(event_types) > 0", name=op.f("ck_webhook_endpoints_event_types")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_webhook_endpoints_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_endpoints")),
        sa.UniqueConstraint("workspace_id", "id", name=op.f("uq_webhook_endpoints_workspace_id_id")),
    )

    # --- The change feed --------------------------------------------------------------------
    op.create_table(
        "data_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        # The writing transaction's id (xid8 as bigint): readers page by (txid, id).
        sa.Column(
            "txid",
            sa.BigInteger(),
            server_default=sa.text("pg_current_xact_id()::text::bigint"),
            nullable=False,
        ),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("object_type", sa.String(20), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("type", EVENT_TYPES), name=op.f("ck_data_events_type")),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_data_events_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_events")),
    )
    op.create_index(
        op.f("ix_data_events_workspace_id_txid_id"), "data_events", ["workspace_id", "txid", "id"]
    )
    op.create_index(op.f("ix_data_events_created_at"), "data_events", ["created_at"])

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(20), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "next_attempt_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            _in("status", ("pending", "delivering", "delivered", "failed", "cancelled")),
            name=op.f("ck_webhook_deliveries_status"),
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_webhook_deliveries_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id", "endpoint_id"],
            ["webhook_endpoints.workspace_id", "webhook_endpoints.id"],
            name=op.f("fk_webhook_deliveries_workspace_id_endpoint_id_webhook_endpoints"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["data_events.id"],
            name=op.f("fk_webhook_deliveries_event_id_data_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_deliveries")),
        sa.UniqueConstraint(
            "endpoint_id", "event_id", name=op.f("uq_webhook_deliveries_endpoint_id_event_id")
        ),
    )
    op.create_index(
        op.f("ix_webhook_deliveries_status_next_attempt_at"),
        "webhook_deliveries",
        ["status", "next_attempt_at"],
    )
    op.create_index(
        op.f("ix_webhook_deliveries_workspace_id_endpoint_id_created_at"),
        "webhook_deliveries",
        ["workspace_id", "endpoint_id", "created_at"],
    )
    op.create_index(op.f("ix_webhook_deliveries_event_id"), "webhook_deliveries", ["event_id"])

    for table, privileges in (
        ("webhook_endpoints", "SELECT, INSERT, UPDATE, DELETE"),
        ("data_events", "SELECT"),
        ("webhook_deliveries", "SELECT, UPDATE"),
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {table}
              USING (workspace_id = current_workspace_id())
              WITH CHECK (workspace_id = current_workspace_id())
            """
        )
        op.execute(f"GRANT {privileges} ON {table} TO {APP_ROLE}")

    # One event and its fan-out. Runs as the owner: a change made with no workspace context (a
    # sweep, a runbook erasure) still records its event, and endpoints of every workspace are seen.
    op.execute(
        """
        CREATE FUNCTION emit_data_event(p_workspace_id uuid, p_type text, p_object_type text, p_object_id uuid)
        RETURNS void
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
          v_event_id bigint;
        BEGIN
          INSERT INTO data_events (workspace_id, type, object_type, object_id)
          VALUES (p_workspace_id, p_type, p_object_type, p_object_id)
          RETURNING id INTO v_event_id;

          INSERT INTO webhook_deliveries (workspace_id, endpoint_id, event_id)
          SELECT e.workspace_id, e.id, v_event_id
            FROM webhook_endpoints e
           WHERE e.workspace_id = p_workspace_id
             AND e.status = 'active'
             AND (p_type = ANY (e.event_types) OR '*' = ANY (e.event_types));
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION emit_data_event(uuid, text, text, uuid) FROM PUBLIC")

    # Which changes are events. Only columns the data API returns count: an internal bookkeeping
    # update (a DND check, a band rotation) is not news to a reader. SECURITY DEFINER so that it
    # may call emit_data_event(), which the application role may not call itself: a direct call
    # could name any workspace.
    op.execute(
        """
        CREATE FUNCTION data_event_trigger() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        BEGIN
          IF TG_TABLE_NAME = 'contacts' THEN
            IF TG_OP = 'INSERT' THEN
              PERFORM emit_data_event(NEW.workspace_id, 'contact.created', 'contact', NEW.id);
            ELSIF TG_OP = 'DELETE' THEN
              PERFORM emit_data_event(OLD.workspace_id, 'contact.erased', 'contact', OLD.id);
            ELSIF OLD.opted_out_at IS NULL AND NEW.opted_out_at IS NOT NULL THEN
              PERFORM emit_data_event(NEW.workspace_id, 'contact.opted_out', 'contact', NEW.id);
            ELSIF (OLD.name, OLD.language, OLD.subject_is_minor, OLD.enquiry_at, OLD.enquiry_source,
                   OLD.fields, OLD.opted_out_at, OLD.invalid_reason, OLD.phone_hash)
                  IS DISTINCT FROM
                  (NEW.name, NEW.language, NEW.subject_is_minor, NEW.enquiry_at, NEW.enquiry_source,
                   NEW.fields, NEW.opted_out_at, NEW.invalid_reason, NEW.phone_hash) THEN
              PERFORM emit_data_event(NEW.workspace_id, 'contact.updated', 'contact', NEW.id);
            END IF;

          ELSIF TG_TABLE_NAME = 'campaign_contacts' THEN
            IF TG_OP = 'UPDATE'
               AND (OLD.status, OLD.final_outcome, OLD.callback_at)
                   IS DISTINCT FROM (NEW.status, NEW.final_outcome, NEW.callback_at) THEN
              PERFORM emit_data_event(NEW.workspace_id, 'enrolment.updated', 'enrolment', NEW.id);
            END IF;

          ELSIF TG_TABLE_NAME = 'call_attempts' THEN
            IF TG_OP = 'INSERT' THEN
              IF NEW.system_outcome IS NOT NULL THEN
                PERFORM emit_data_event(NEW.workspace_id, 'call.completed', 'call', NEW.id);
              END IF;
            ELSIF OLD.system_outcome IS NULL AND NEW.system_outcome IS NOT NULL THEN
              PERFORM emit_data_event(NEW.workspace_id, 'call.completed', 'call', NEW.id);
            ELSIF NEW.system_outcome IS NOT NULL
                  AND (OLD.system_outcome, OLD.ended_at, OLD.duration_seconds)
                      IS DISTINCT FROM (NEW.system_outcome, NEW.ended_at, NEW.duration_seconds) THEN
              -- A late result replacing a sweep's placeholder.
              PERFORM emit_data_event(NEW.workspace_id, 'call.updated', 'call', NEW.id);
            END IF;

          ELSIF TG_TABLE_NAME = 'outcomes' THEN
            IF TG_OP = 'INSERT' THEN
              PERFORM emit_data_event(NEW.workspace_id, 'call.analysed', 'call', NEW.call_attempt_id);
            ELSIF OLD.reviewed_at IS DISTINCT FROM NEW.reviewed_at THEN
              PERFORM emit_data_event(NEW.workspace_id, 'call.reviewed', 'call', NEW.call_attempt_id);
            END IF;

          ELSIF TG_TABLE_NAME = 'visit_bookings' THEN
            IF TG_OP = 'INSERT' AND NEW.status = 'booked' THEN
              PERFORM emit_data_event(NEW.workspace_id, 'visit.booked', 'visit', NEW.id);
            ELSIF TG_OP = 'UPDATE' AND OLD.status <> 'cancelled' AND NEW.status = 'cancelled' THEN
              PERFORM emit_data_event(NEW.workspace_id, 'visit.cancelled', 'visit', NEW.id);
            END IF;
          END IF;
          RETURN NULL;
        END $$
        """
    )
    for table, operations in (
        ("contacts", "INSERT OR UPDATE OR DELETE"),
        ("campaign_contacts", "UPDATE"),
        ("call_attempts", "INSERT OR UPDATE"),
        ("outcomes", "INSERT OR UPDATE"),
        ("visit_bookings", "INSERT OR UPDATE"),
    ):
        op.execute(
            f"CREATE TRIGGER {table}_data_events AFTER {operations} ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION data_event_trigger()"
        )

    # Lease due deliveries to a worker, across workspaces, as claim_journey_jobs() does for jobs.
    op.execute(
        """
        CREATE FUNCTION claim_webhook_deliveries(p_now timestamptz, p_limit integer, p_lease_seconds integer)
        RETURNS TABLE (delivery_id uuid, delivery_workspace_id uuid)
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          UPDATE webhook_deliveries AS d
             SET status = 'delivering',
                 attempts = d.attempts + 1,
                 locked_until = p_now + make_interval(secs => p_lease_seconds),
                 updated_at = now()
           WHERE d.id IN (
                 SELECT q.id FROM webhook_deliveries AS q
                  WHERE (q.status = 'pending' AND q.next_attempt_at <= p_now)
                     OR (q.status = 'delivering' AND q.locked_until < p_now)
                  ORDER BY q.next_attempt_at
                  LIMIT greatest(least(p_limit, 100), 0)
                  FOR UPDATE SKIP LOCKED)
          RETURNING d.id, d.workspace_id
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION claim_webhook_deliveries(timestamptz, integer, integer) FROM PUBLIC")
    op.execute(
        f"GRANT EXECUTE ON FUNCTION claim_webhook_deliveries(timestamptz, integer, integer) TO {APP_ROLE}"
    )

    # Retention: events older than the cut-off go, with their deliveries (ON DELETE CASCADE).
    op.execute(
        """
        CREATE FUNCTION prune_data_events(p_before timestamptz, p_limit integer)
        RETURNS integer
        LANGUAGE sql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          WITH gone AS (
            DELETE FROM data_events
             WHERE id IN (SELECT id FROM data_events WHERE created_at < p_before
                          ORDER BY id LIMIT greatest(least(p_limit, 50000), 0))
            RETURNING 1)
          SELECT count(*)::integer FROM gone
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION prune_data_events(timestamptz, integer) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION prune_data_events(timestamptz, integer) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS prune_data_events(timestamptz, integer)")
    op.execute("DROP FUNCTION IF EXISTS claim_webhook_deliveries(timestamptz, integer, integer)")
    for table in ("contacts", "campaign_contacts", "call_attempts", "outcomes", "visit_bookings"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_data_events ON {table}")
    op.execute("DROP FUNCTION IF EXISTS data_event_trigger()")
    op.execute("DROP FUNCTION IF EXISTS emit_data_event(uuid, text, text, uuid)")
    op.drop_table("webhook_deliveries")
    op.drop_table("data_events")
    op.drop_table("webhook_endpoints")

    op.execute("DROP FUNCTION IF EXISTS authenticate_api_key(bytea)")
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
    op.execute(f"REVOKE INSERT ON api_keys FROM {APP_ROLE}")
    op.drop_index(op.f("ix_api_keys_workspace_id_kind"), table_name="api_keys")
    op.drop_constraint(op.f("ck_api_keys_data_key"), "api_keys", type_="check")
    op.drop_constraint(op.f("ck_api_keys_kind"), "api_keys", type_="check")
    for column in (
        "revoked_by",
        "created_by",
        "last_used_at",
        "allowed_cidrs",
        "expires_at",
        "purpose",
        "scopes",
        "kind",
    ):
        op.drop_column("api_keys", column)
