"""Open the PostgreSQL session and own the locks, migrations, and job run records."""

from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..integrations import ApiError


class DatabaseSession:
    """Shared PostgreSQL connection, advisory locks, and job accounting."""

    def __init__(self, parameters):
        self.conn = psycopg.connect(**parameters, autocommit=True, row_factory=dict_row)
        schema = self.execute("SELECT current_schema() AS name").fetchone()["name"]
        self.lock_prefix = f"channelscout:{schema}:"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.conn.close()

    def execute(self, query, values=()):
        return self.conn.execute(query, values)

    def lock_transaction(self, name):
        self.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))", (self.lock_prefix + name,)
        )

    def migrate(self, paths):
        with self.conn.transaction():
            self.lock_transaction("migrate")
            self.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)"
            )
            for path in sorted(paths):
                if not self.execute(
                    "SELECT 1 FROM schema_migrations WHERE name=%s", (path.name,)
                ).fetchone():
                    self.execute(path.read_text(encoding="utf-8"))
                    self.execute(
                        "INSERT INTO schema_migrations VALUES (%s)", (path.name,)
                    )

    @contextmanager
    def job(self, name):
        key = self.lock_prefix + name
        locked = self.execute(
            "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked", (key,)
        ).fetchone()["locked"]
        if not locked:
            raise ApiError("scheduler", "job_already_running")
        run_id = uuid4()
        report = {}
        status = "ok"
        try:
            self.execute(
                """UPDATE job_runs SET finished_at=now(),status='interrupted',
                   report=jsonb_build_object('error','previous_worker_lost')
                   WHERE job=%s AND status='running'""",
                (name,),
            )
            self.execute(
                "INSERT INTO job_runs (id, job, status) VALUES (%s,%s,'running')",
                (run_id, name),
            )
            yield report
            if report.get("deferred") or report.get("errors"):
                status = "partial"
        except BaseException as error:
            status = "failed"
            report["error"] = (
                error.code if isinstance(error, ApiError) else type(error).__name__
            )
            raise
        finally:
            try:
                self.execute(
                    "UPDATE job_runs SET finished_at=now(),status=%s,report=%s WHERE id=%s",
                    (status, Jsonb(report), run_id),
                )
            finally:
                self.execute("SELECT pg_advisory_unlock(hashtext(%s))", (key,))

    def reserve(self, bucket, limit):
        day = (
            datetime.now(timezone.utc)
            .astimezone(ZoneInfo("America/Los_Angeles"))
            .date()
        )
        if limit <= 0:
            raise ApiError("youtube", "daily_quota")
        result = self.execute(
            """INSERT INTO api_budget (quota_day,bucket,used) VALUES (%s,%s,1)
               ON CONFLICT (quota_day,bucket) DO UPDATE SET used=api_budget.used+1
               WHERE api_budget.used < %s RETURNING used""",
            (day, bucket, limit),
        ).fetchone()
        if not result:
            raise ApiError("youtube", "daily_quota")

    def pending_runs(self, limit):
        return self.execute(
            "SELECT * FROM job_runs WHERE finished_at IS NOT NULL AND NOT sheet_synced AND job<>'sync-sheets' ORDER BY started_at LIMIT %s",
            (limit,),
        ).fetchall()
