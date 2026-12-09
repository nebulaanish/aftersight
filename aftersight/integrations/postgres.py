"""Postgres store: the shared database a team points every service at.

Everything lives in the `aftersight` schema, so it never touches the rest of
the database. `setup()` creates it; the recorder never calls it, because the
user a production app connects as often may not create schemas.
"""

from __future__ import annotations

import threading
from typing import Any

from aftersight import constants
from aftersight.db import sql

try:
    import psycopg
    _AVAILABLE = True
except ImportError:  # pragma: no cover
    _AVAILABLE = False

INSTALL_HINT = 'Postgres support needs: pip install "aftersight[postgres]"'


class PostgresStore(sql.SqlStore):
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

    def _execute(self, query: str, params: tuple | list = ()) -> None:
        with self._lock:
            self._conn.execute(query, params)

    def _executemany(self, query: str, rows: list) -> None:
        with self._lock, self._conn.transaction(), self._conn.cursor() as cur:
            cur.executemany(query, rows)

    def _fetch(self, query: str, params: tuple | list = ()) -> list[tuple]:
        with self._lock:
            return self._conn.execute(query, params).fetchall()

    def _decode(self, value: Any) -> Any:
        return value  # psycopg decodes json columns already

    def close(self) -> None:
        with self._lock:
            self._conn.close()
