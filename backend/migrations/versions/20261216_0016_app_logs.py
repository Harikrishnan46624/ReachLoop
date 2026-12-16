"""Application logs in the database: app_logs, one row per log line of the API, worker and dialler.

The table
    The columns hold what a search filters on: time, level, event, process, and the ids of the
    work a line belongs to (request, workspace, campaign, contact, call attempt, job). Everything
    else the line carries (its own fields, other ids, the error and its traceback) is in `fields`.
    `seq` counts each process's lines, so lines logged in the same clock tick keep their order (on
    Windows the clock moves in steps of about 15 ms). No foreign keys: a log line must never fail
    because what it names was deleted.

Partitions
    app_logs is partitioned by day (UTC): app_logs_20261216, ... Old days are dropped whole, which
    is instant, instead of deleted row by row. maintain_app_logs() creates the coming days and
    drops those past the retention; the worker calls it every hour. Rows for a day with no
    partition land in app_logs_default, which the same function prunes. A day whose rows are
    already in the default partition gets no partition of its own: its rows stay where they are.

Access
    Each process writes through write_app_logs(), a SECURITY DEFINER function, and holds no
    privilege on the table itself: a workspace's session can neither read nor change the logs.
    The operator reads them as the schema owner (`reachloop logs`). Row-level security is enabled
    with no policy for the application role, so a grant added by mistake still shows nothing.

Revision ID: c41e7a9d2f06
Revises: 7d3f0b8a2c15
Create Date: 2026-12-16
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c41e7a9d2f06"
down_revision: str | None = "7d3f0b8a2c15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "reachloop_app"
# Days kept until the worker first runs maintain_app_logs() with the configured retention.
INITIAL_RETENTION_DAYS = 30
DAYS_AHEAD = 7


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE app_logs (
          ts           timestamptz  NOT NULL,
          id           uuid         NOT NULL DEFAULT gen_random_uuid(),
          level        varchar(10)  NOT NULL,
          level_no     smallint     NOT NULL,
          logger       varchar(100) NOT NULL,
          event        varchar(100),
          msg          text         NOT NULL,
          process      varchar(20)  NOT NULL,
          host         varchar(100),
          pid          integer,
          seq          bigint,
          env          varchar(10),
          version      varchar(30),
          request_id   varchar(64),
          workspace_id uuid,
          campaign_id  uuid,
          contact_id   uuid,
          attempt_id   uuid,
          job_id       uuid,
          error_type   varchar(200),
          fields       jsonb        NOT NULL DEFAULT '{}'::jsonb,
          CONSTRAINT pk_app_logs PRIMARY KEY (ts, id)
        ) PARTITION BY RANGE (ts)
        """
    )
    op.execute("CREATE TABLE app_logs_default PARTITION OF app_logs DEFAULT")
    # Indexes on the parent are created on every partition, present and future.
    for name, definition in (
        ("ix_app_logs_workspace_id_ts", "(workspace_id, ts) WHERE workspace_id IS NOT NULL"),
        ("ix_app_logs_contact_id_ts", "(contact_id, ts) WHERE contact_id IS NOT NULL"),
        ("ix_app_logs_attempt_id_ts", "(attempt_id, ts) WHERE attempt_id IS NOT NULL"),
        ("ix_app_logs_campaign_id_ts", "(campaign_id, ts) WHERE campaign_id IS NOT NULL"),
        ("ix_app_logs_job_id", "(job_id) WHERE job_id IS NOT NULL"),
        ("ix_app_logs_request_id", "(request_id) WHERE request_id IS NOT NULL"),
        ("ix_app_logs_event_ts", "(event, ts)"),
        ("ix_app_logs_problems_ts", "(level_no, ts) WHERE level_no >= 30"),
    ):
        op.execute(f"CREATE INDEX {name} ON app_logs {definition}")
    op.execute("ALTER TABLE app_logs ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON app_logs FROM PUBLIC, {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION write_app_logs(p_rows jsonb) RETURNS integer
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
          v_count integer;
        BEGIN
          IF jsonb_typeof(p_rows) <> 'array' OR jsonb_array_length(p_rows) > 5000 THEN
            RAISE EXCEPTION 'write_app_logs takes an array of at most 5000 rows';
          END IF;
          INSERT INTO app_logs (ts, level, level_no, logger, event, msg, process, host, pid, seq, env,
                                version, request_id, workspace_id, campaign_id, contact_id,
                                attempt_id, job_id, error_type, fields)
          SELECT r.ts, left(r.level, 10), r.level_no, left(r.logger, 100), left(r.event, 100),
                 left(r.msg, 8000), left(r.process, 20), left(r.host, 100), r.pid, r.seq, left(r.env, 10),
                 left(r.version, 30), left(r.request_id, 64), r.workspace_id, r.campaign_id,
                 r.contact_id, r.attempt_id, r.job_id, left(r.error_type, 200),
                 coalesce(r.fields, '{}'::jsonb)
          FROM jsonb_to_recordset(p_rows) AS r(
            ts timestamptz, level text, level_no smallint, logger text, event text, msg text,
            process text, host text, pid integer, seq bigint, env text, version text, request_id text,
            workspace_id uuid, campaign_id uuid, contact_id uuid, attempt_id uuid, job_id uuid,
            error_type text, fields jsonb)
          WHERE r.ts IS NOT NULL;
          GET DIAGNOSTICS v_count = ROW_COUNT;
          RETURN v_count;
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION write_app_logs(jsonb) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION write_app_logs(jsonb) TO {APP_ROLE}")

    op.execute(
        """
        CREATE FUNCTION maintain_app_logs(p_retention_days integer, p_days_ahead integer DEFAULT 7)
        RETURNS jsonb
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
          v_today   date := (now() AT TIME ZONE 'UTC')::date;
          v_cutoff  date := v_today - greatest(p_retention_days, 1);
          v_day     date;
          v_name    text;
          v_missing date[];
          v_old     text[];
          v_created text[] := '{}';
          v_dropped text[] := '{}';
          v_pruned  bigint;
        BEGIN
          -- One caller at a time: every worker runs this, and two would race to create a partition.
          PERFORM pg_advisory_xact_lock(hashtext('maintain_app_logs'));

          -- What to do, from the catalog alone. A day whose lines already sit in the default
          -- partition is left there: a partition for it could not be created over them.
          SELECT coalesce(array_agg(d), '{}') INTO v_missing
          FROM (SELECT v_today + o AS d
                FROM generate_series(-1, least(greatest(p_days_ahead, 1), 31)) AS o) AS days
          WHERE to_regclass('public.app_logs_' || to_char(d, 'YYYYMMDD')) IS NULL
            AND NOT EXISTS (SELECT 1 FROM app_logs_default
                            WHERE ts >= (d::timestamp AT TIME ZONE 'UTC')
                              AND ts < ((d + 1)::timestamp AT TIME ZONE 'UTC'));
          SELECT coalesce(array_agg(c.relname::text), '{}') INTO v_old
          FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
          WHERE i.inhparent = 'public.app_logs'::regclass AND c.relname ~ '^app_logs_[0-9]{8}$'
            AND to_date(substr(c.relname, 10), 'YYYYMMDD') < v_cutoff;

          IF cardinality(v_missing) > 0 OR cardinality(v_old) > 0 THEN
            -- The parent first, as every reader and writer takes it first, so the partitions'
            -- locks below cannot deadlock with a query. Writers wait for the few milliseconds this
            -- takes; if the lock is not had in 5 seconds, the next hour's run tries again.
            PERFORM set_config('lock_timeout', '5s', true);
            LOCK TABLE public.app_logs IN ACCESS EXCLUSIVE MODE;
            FOREACH v_day IN ARRAY v_missing LOOP
              v_name := 'app_logs_' || to_char(v_day, 'YYYYMMDD');
              EXECUTE format(
                'CREATE TABLE public.%I PARTITION OF public.app_logs FOR VALUES FROM (%L) TO (%L)',
                v_name, (v_day::timestamp AT TIME ZONE 'UTC'), ((v_day + 1)::timestamp AT TIME ZONE 'UTC'));
              v_created := v_created || v_name;
            END LOOP;
            FOREACH v_name IN ARRAY v_old LOOP
              EXECUTE format('DROP TABLE public.%I', v_name);
              v_dropped := v_dropped || v_name;
            END LOOP;
          END IF;

          DELETE FROM app_logs_default WHERE ts < (v_cutoff::timestamp AT TIME ZONE 'UTC');
          GET DIAGNOSTICS v_pruned = ROW_COUNT;

          RETURN jsonb_build_object('created', to_jsonb(v_created), 'dropped', to_jsonb(v_dropped),
                                    'pruned_default_rows', v_pruned);
        END
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION maintain_app_logs(integer, integer) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION maintain_app_logs(integer, integer) TO {APP_ROLE}")
    op.execute(f"SELECT maintain_app_logs({INITIAL_RETENTION_DAYS}, {DAYS_AHEAD})")


def downgrade() -> None:
    op.execute("DROP FUNCTION maintain_app_logs(integer, integer)")
    op.execute("DROP FUNCTION write_app_logs(jsonb)")
    op.execute("DROP TABLE app_logs")  # its partitions go with it
