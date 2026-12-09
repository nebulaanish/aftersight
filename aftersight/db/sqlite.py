"""SQLite store: zero setup, for trying aftersight on one machine."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from aftersight import constants
from aftersight.db import sql
from aftersight.db.schemas import RUN_COLUMNS, RunRow
from aftersight.events.schemas import Event


class SqliteStore:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # One connection shared by the writer thread and readers, behind a lock.
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._lock = threading.Lock()
        self.setup()

    @classmethod
    def from_conn_string(cls, url: str) -> "SqliteStore":
        return cls(url[len(constants.SQLITE_PREFIX):])

    def _q(self, query: str) -> str:
        return query.format(t="", json="TEXT")

    def setup(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(self._q(sql.SCHEMA_VERSION_TABLE))
            applied = {r[0] for r in self._conn.execute(self._q(sql.APPLIED))}
            for version, migration in enumerate(sql.MIGRATIONS, start=1):
                if version not in applied:
                    self._conn.executescript(self._q(migration))
                    self._conn.execute(self._q(sql.RECORD), (version,))

    def upsert_run(self, row: RunRow) -> None:
        values = tuple(getattr(row, c) for c in RUN_COLUMNS)
        with self._lock, self._conn:
            self._conn.execute(self._q(sql.UPSERT_RUN), values)

    def insert_events(self, events: list[Event]) -> None:
        rows = [(e.run_id, e.seq, e.attempt, e.ts, e.type, e.name, e.parent_seq,
                 e.status, e.dur_ms, json.dumps(e.payload)) for e in events]
        with self._lock, self._conn:
            self._conn.executemany(self._q(sql.UPSERT_EVENT), rows)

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
        return [Event(*r[:9], payload=json.loads(r[9])) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
