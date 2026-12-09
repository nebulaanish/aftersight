"""`open_store(url)`: the one place a database URL becomes a store."""

from __future__ import annotations

from aftersight import constants
from aftersight.db.schemas import Store


def open_store(url: str) -> Store:
    if url.startswith(constants.SQLITE_PREFIX):
        from aftersight.db.sqlite import SqliteStore
        return SqliteStore.from_conn_string(url)
    if url.startswith(constants.POSTGRES_PREFIXES):
        from aftersight.integrations.postgres import PostgresStore
        return PostgresStore.from_conn_string(url)
    raise ValueError(f"unsupported database URL; use postgresql://… or "
                     f"{constants.SQLITE_PREFIX}path/to/file.db")
