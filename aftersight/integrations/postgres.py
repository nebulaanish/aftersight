"""Postgres store: the shared database a team points every service at.

Everything lives in the `aftersight` schema, so it never touches the rest of
the database. `setup()` creates it; the recorder never calls it, because the
user a production app connects as often may not create schemas.
"""

from __future__ import annotations

import json
import threading

from aftersight import constants
from aftersight.db import sql
from aftersight.db.schemas import RUN_COLUMNS, RunRow
from aftersight.events.schemas import Event

try:
    import psycopg
    _AVAILABLE = True
except ImportError:  # pragma: no cover
    _AVAILABLE = False

INSTALL_HINT = 'Postgres support needs: pip install "aftersight[postgres]"'


class PostgresStore:
    def __init__(self, conninfo: str):
        if not _AVAILABLE:
            raise ImportError(INSTALL_HINT)
        # Bounded connect, and keepalives so a half-open connection is noticed
        # instead of hanging the writer thread.
        self._conn = psycopg.connect(conninfo, autocommit=True, connect_timeout=5,
                                     keepalives=1, keepalives_idle=30)
        self._lock = threading.Lock()

    @classmethod
    def from_conn_string(cls, url: str) -> "PostgresStore":
        return cls(url)

    def _q(self, query: str) -> str:
        # json, not jsonb: it keeps key order, so a pulled run matches the local one.
        return query.format(t=f"{constants.DB_SCHEMA}.", json="JSON").replace("?", "%s")

    def setup(self) -> None:
        with self._lock, self._conn.transaction():
            self._conn.execute(f"CREATE SCHEMA IF NOT EXISTS {constants.DB_SCHEMA}")
            self._conn.execute(self._q(sql.SCHEMA_VERSION_TABLE))
            applied = {r[0] for r in self._conn.execute(self._q(sql.APPLIED))}
            for version, migration in enumerate(sql.MIGRATIONS, start=1):
                if version not in applied:
                    # Index names are schema-local in Postgres, so the shared DDL works as is.
                    for statement in filter(str.strip, self._q(migration).split(";")):
                        self._conn.execute(statement)
                    self._conn.execute(self._q(sql.RECORD), (version,))

    def drop_schema(self) -> None:
        """Removes every aftersight table. For tests and teardown only."""
        with self._lock:
            self._conn.execute(f"DROP SCHEMA IF EXISTS {constants.DB_SCHEMA} CASCADE")

    def upsert_run(self, row: RunRow) -> None:
        with self._lock:
            self._conn.execute(self._q(sql.UPSERT_RUN),
                               tuple(getattr(row, c) for c in RUN_COLUMNS))

    def insert_events(self, events: list[Event]) -> None:
        rows = [(e.run_id, e.seq, e.attempt, e.ts, e.type, e.name, e.parent_seq,
                 e.status, e.dur_ms, json.dumps(e.payload)) for e in events]
        with self._lock, self._conn.transaction(), self._conn.cursor() as cur:
            cur.executemany(self._q(sql.UPSERT_EVENT), rows)

    def get_run(self, run_id: str) -> RunRow | None:
        with self._lock:
            row = self._conn.execute(self._q(sql.GET_RUN), (run_id,)).fetchone()
        return RunRow(*row) if row else None

    def list_runs(self, *, status: str | None = None, since: float | None = None,
                  service: str | None = None, limit: int = 100) -> list[RunRow]:
        query, params = sql.list_runs_query(status, since, service, limit)
        with self._lock:
            rows = self._conn.execute(self._q(query), params).fetchall()
        return [RunRow(*r) for r in rows]

    def read_events(self, run_id: str) -> list[Event]:
        with self._lock:
            rows = self._conn.execute(self._q(sql.READ_EVENTS), (run_id,)).fetchall()
        # psycopg decodes jsonb to Python objects already.
        return [Event(*r[:9], payload=r[9]) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
