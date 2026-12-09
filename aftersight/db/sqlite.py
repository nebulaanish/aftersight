"""SQLite store: zero setup, for trying aftersight on one machine."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from aftersight import constants
from aftersight.db import sql


class SqliteStore(sql.SqlStore):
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

    def _execute(self, query: str, params: tuple | list = ()) -> None:
        with self._lock, self._conn:
            self._conn.execute(query, params)

    def _executemany(self, query: str, rows: list) -> None:
        with self._lock, self._conn:
            self._conn.executemany(query, rows)

    def _fetch(self, query: str, params: tuple | list = ()) -> list[tuple]:
        with self._lock:
            return self._conn.execute(query, params).fetchall()

    def _decode(self, value: Any) -> Any:
        return json.loads(value) if value is not None else None

    def setup(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(self._q(sql.SCHEMA_VERSION_TABLE))
            applied = {r[0] for r in self._conn.execute(self._q(sql.APPLIED))}
            for version, migration in enumerate(sql.MIGRATIONS, start=1):
                if version not in applied:
                    self._conn.executescript(self._q(migration))
                    self._conn.execute(self._q(sql.RECORD), (version,))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
