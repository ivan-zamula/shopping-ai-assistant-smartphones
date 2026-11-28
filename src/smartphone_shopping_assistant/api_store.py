"""PostgreSQL state and transitions for the single-worker HTTP service."""

from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

_PROCESS_LOCK = 729106481
_QUEUE_LOCK = 729106482


class StoreError(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


def _one(cursor):
    if cursor.rowcount != 1:
        raise RuntimeError("Unexpected API state transition")


class Store:
    def __init__(self, postgres, ttl_seconds, queue_size):
        self.postgres = postgres
        self.ttl_seconds = ttl_seconds
        self.queue_size = queue_size

    def connect(self, *, connect_timeout=None):
        postgres = self.postgres
        if connect_timeout is not None:
            postgres = postgres | {"connect_timeout": connect_timeout}
        return psycopg.connect(
            **postgres,
            row_factory=dict_row,
            autocommit=True,
            options="-c statement_timeout=5000 -c lock_timeout=5000",
        )

    @contextmanager
    def process(self):
        with self.connect() as conn:
            if not conn.execute(
                "SELECT pg_try_advisory_lock(%s) AS held", (_PROCESS_LOCK,)
            ).fetchone()["held"]:
                raise RuntimeError("An API process already holds the PostgreSQL worker lock")
            conn.execute(Path(__file__).with_name("api.sql").read_text(encoding="utf-8"))
            with self._queue_transaction(conn):
                jobs = conn.execute(
                    "SELECT id FROM public.ssa_jobs WHERE status IN ('queued', 'running')"
                ).fetchall()
                for job in jobs:
                    self._transition(conn, job["id"], "interrupted")
                self._cleanup(conn)
            yield conn

    def owns_worker_lock(self, backend_pid):
        with self.connect(connect_timeout=2) as conn:
            return conn.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM pg_locks
                       WHERE locktype = 'advisory' AND pid = %s AND granted
                         AND database = (
                             SELECT oid FROM pg_database WHERE datname = current_database()
                         )
                         AND classid = 0 AND objid = %s AND objsubid = 1
                         AND mode = 'ExclusiveLock'
                   ) AS held""",
                (backend_pid, _PROCESS_LOCK),
            ).fetchone()["held"]

    @contextmanager
    def _queue_transaction(self, conn):
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (_QUEUE_LOCK,))
            yield

    def create_session(self, token_hash):
        session_id = uuid4()
        with self.connect() as conn:
            _one(
                conn.execute(
                    """INSERT INTO public.ssa_sessions (id, token_hash, expires_at)
                       VALUES (%s, %s, clock_timestamp() + make_interval(secs => %s))""",
                    (session_id, token_hash, self.ttl_seconds),
                )
            )
        return session_id

    @staticmethod
    def _require_session(conn, session_id, token_hash):
        if not conn.execute(
            """SELECT id FROM public.ssa_sessions
               WHERE id = %s AND token_hash = %s AND expires_at > clock_timestamp()""",
            (session_id, token_hash),
        ).fetchone():
            raise StoreError(404, "not_found")

    @staticmethod
    def _require_idle(conn, session_id):
        if conn.execute(
            """SELECT id FROM public.ssa_jobs
               WHERE session_id = %s AND status IN ('queued', 'running')""",
            (session_id,),
        ).fetchone():
            raise StoreError(409, "session_busy")

    def delete_session(self, session_id, token_hash):
        with self.connect() as conn, self._queue_transaction(conn):
            self._require_session(conn, session_id, token_hash)
            self._require_idle(conn, session_id)
            _one(conn.execute("DELETE FROM public.ssa_sessions WHERE id = %s", (session_id,)))

    def submit(self, session_id, token_hash, client_request_id, payload):
        with self.connect() as conn, self._queue_transaction(conn):
            self._require_session(conn, session_id, token_hash)
            self._expire_queue(conn)
            previous = conn.execute(
                """SELECT id, payload FROM public.ssa_jobs
                   WHERE session_id = %s AND client_request_id = %s
                     AND (expires_at IS NULL OR expires_at > clock_timestamp())""",
                (session_id, client_request_id),
            ).fetchone()
            if previous:
                if previous["payload"] != payload:
                    raise StoreError(409, "idempotency_conflict")
                return previous["id"]
            self._require_idle(conn, session_id)
            waiting = conn.execute(
                "SELECT count(*) AS count FROM public.ssa_jobs WHERE status = 'queued'"
            ).fetchone()["count"]
            if waiting >= self.queue_size:
                raise StoreError(429, "queue_full")
            # An expired job may still await the next periodic cleanup.
            conn.execute(
                """DELETE FROM public.ssa_jobs
                   WHERE session_id = %s AND client_request_id = %s
                     AND expires_at <= clock_timestamp()""",
                (session_id, client_request_id),
            )
            job_id = uuid4()
            _one(
                conn.execute(
                    """WITH accepted AS (SELECT clock_timestamp() AS at)
                       INSERT INTO public.ssa_jobs
                           (id, session_id, client_request_id, payload,
                            status, submitted_at, deadline_at)
                       SELECT %s, %s, %s, %s, 'queued', at, at + interval '180 seconds'
                       FROM accepted""",
                    (job_id, session_id, client_request_id, Jsonb(payload)),
                )
            )
            self._touch_session(conn, session_id)
            self.event(conn, job_id, "status", {"status": "queued"})
            return job_id

    def _touch_session(self, conn, session_id, snapshot=None):
        _one(
            conn.execute(
                """UPDATE public.ssa_sessions
                   SET expires_at = clock_timestamp() + make_interval(secs => %s),
                       snapshot = COALESCE(%s, snapshot)
                   WHERE id = %s""",
                (self.ttl_seconds, Jsonb(snapshot) if snapshot is not None else None, session_id),
            )
        )

    def claim(self, conn):
        with self._queue_transaction(conn):
            self._expire_queue(conn)
            job = conn.execute(
                """UPDATE public.ssa_jobs AS j SET status = 'running'
                   FROM public.ssa_sessions AS s
                   WHERE s.id = j.session_id AND j.id = (
                       SELECT id FROM public.ssa_jobs WHERE status = 'queued'
                       AND deadline_at > clock_timestamp() ORDER BY submitted_at, id LIMIT 1
                   ) AND j.status = 'queued'
                   RETURNING j.id, j.payload, s.snapshot,
                       extract(epoch FROM j.deadline_at - clock_timestamp()) AS remaining""",
            ).fetchone()
            if job:
                self.event(conn, job["id"], "status", {"status": "running"})
            return job

    @staticmethod
    def event(conn, job_id, kind, data):
        _one(
            conn.execute(
                """INSERT INTO public.ssa_events (job_id, seq, kind, data)
                   SELECT %s, COALESCE(max(seq), 0) + 1, %s, %s
                   FROM public.ssa_events WHERE job_id = %s""",
                (job_id, kind, Jsonb(data), job_id),
            )
        )

    def finish(self, conn, job_id, *, result=None, error=None, snapshot=None):
        with self._queue_transaction(conn):
            self._transition(conn, job_id, error, result, snapshot)

    def _transition(self, conn, job_id, error, result=None, snapshot=None):
        job = conn.execute(
            """SELECT session_id, payload->>'language' AS language,
                      deadline_at <= clock_timestamp() AS expired
               FROM public.ssa_jobs WHERE id = %s AND status IN ('queued', 'running')""",
            (job_id,),
        ).fetchone()
        if job is None:
            raise RuntimeError("Expected an active API job")
        if job["expired"] and error != "interrupted":
            error = "deadline"
        status = "failed" if error else "completed"
        if error:
            result = snapshot = None
        error_data = {"code": error, "language": job["language"]} if error else None
        _one(
            conn.execute(
                """UPDATE public.ssa_jobs
                   SET status = %s, result = %s, error = %s,
                       expires_at = clock_timestamp() + make_interval(secs => %s)
                   WHERE id = %s AND status IN ('queued', 'running')""",
                (
                    status,
                    Jsonb(result) if result is not None else None,
                    Jsonb(error_data) if error_data else None,
                    self.ttl_seconds,
                    job_id,
                ),
            )
        )
        self._touch_session(conn, job["session_id"], snapshot)
        data = {"status": status}
        if error:
            data["code"] = error
        self.event(conn, job_id, "status", data)

    def _expire_queue(self, conn):
        jobs = conn.execute(
            """SELECT id FROM public.ssa_jobs
               WHERE status = 'queued' AND deadline_at <= clock_timestamp()"""
        ).fetchall()
        for job in jobs:
            self._transition(conn, job["id"], "deadline")

    def purge(self, conn):
        with self._queue_transaction(conn):
            self._cleanup(conn)

    @staticmethod
    def _cleanup(conn):
        conn.execute("DELETE FROM public.ssa_jobs WHERE expires_at <= clock_timestamp()")
        conn.execute(
            """DELETE FROM public.ssa_sessions AS s WHERE expires_at <= clock_timestamp()
               AND NOT EXISTS (
                   SELECT 1 FROM public.ssa_jobs AS j WHERE j.session_id = s.id
                   AND j.status IN ('queued', 'running')
               )"""
        )

    def read(self, job_id, token_hash, *, after=None):
        with self.connect() as conn:
            row = self._read(conn, job_id, token_hash, after)
            if row.pop("queue_expired"):
                with self._queue_transaction(conn):
                    # Recheck under the lock used by the worker's claim/finish transitions.
                    row = self._read(conn, job_id, token_hash, after)
                    if row.pop("queue_expired"):
                        self._transition(conn, job_id, "deadline")
                        row = self._read(conn, job_id, token_hash, after)
                        row.pop("queue_expired")
        return row

    @staticmethod
    def _read(conn, job_id, token_hash, after):
        # Job, ownership and event page share a snapshot, including the terminal event.
        row = conn.execute(
            """SELECT j.id AS request_id, j.status, j.result, j.error,
                      j.status = 'queued' AND j.deadline_at <= clock_timestamp() AS queue_expired,
                      CASE WHEN %s::int IS NOT NULL THEN (
                          SELECT coalesce(
                              jsonb_agg(to_jsonb(e) - 'job_id' ORDER BY e.seq), '[]'
                          )
                          FROM public.ssa_events AS e WHERE e.job_id = j.id AND e.seq > %s
                      ) END AS events
               FROM public.ssa_jobs AS j JOIN public.ssa_sessions AS s ON s.id = j.session_id
               WHERE j.id = %s AND s.token_hash = %s
                 AND s.expires_at > clock_timestamp()
                 AND (j.expires_at IS NULL OR j.expires_at > clock_timestamp())""",
            (after, after, job_id, token_hash),
        ).fetchone()
        if row is None:
            raise StoreError(404, "not_found")
        return row
