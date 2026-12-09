"""The SQL both stores share, written once with `?` placeholders.

`{t}` is the table prefix ("" in SQLite, "aftersight." in Postgres) and
`{json}` the payload column type. Postgres swaps `?` for `%s`.
"""

from __future__ import annotations

from aftersight.db.schemas import RUN_COLUMNS

# Append only: a migration that has shipped is never edited.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS {t}runs (
        run_id TEXT PRIMARY KEY,
        session_id TEXT,
        service TEXT,
        started_at DOUBLE PRECISION NOT NULL,
        ended_at DOUBLE PRECISION,
        status TEXT NOT NULL,
        framework TEXT,
        model TEXT,
        task TEXT,
        cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
        llm_calls INTEGER NOT NULL DEFAULT 0,
        tool_calls INTEGER NOT NULL DEFAULT 0,
        errors INTEGER NOT NULL DEFAULT 0,
        dropped_events INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS runs_started ON {t}runs (started_at);
    CREATE TABLE IF NOT EXISTS {t}events (
        run_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        attempt INTEGER NOT NULL,
        ts DOUBLE PRECISION NOT NULL,
        type TEXT NOT NULL,
        name TEXT,
        parent_seq INTEGER,
        status TEXT,
        dur_ms INTEGER,
        payload {json} NOT NULL,
        PRIMARY KEY (run_id, seq)
    );
    """,
]

SCHEMA_VERSION_TABLE = "CREATE TABLE IF NOT EXISTS {t}schema_version (version INTEGER PRIMARY KEY)"
APPLIED = "SELECT version FROM {t}schema_version"
RECORD = "INSERT INTO {t}schema_version (version) VALUES (?)"

UPSERT_RUN = (
    f"INSERT INTO {{t}}runs ({', '.join(RUN_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in RUN_COLUMNS)}) "
    f"ON CONFLICT (run_id) DO UPDATE SET "
    # started_at is kept: a resumed session's later attempt must not move it.
    + ", ".join(f"{c} = excluded.{c}" for c in RUN_COLUMNS
                if c not in ("run_id", "started_at"))
)
EVENT_COLUMNS = ("run_id", "seq", "attempt", "ts", "type", "name", "parent_seq",
                 "status", "dur_ms", "payload")
UPSERT_EVENT = (
    f"INSERT INTO {{t}}events ({', '.join(EVENT_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in EVENT_COLUMNS)}) "
    f"ON CONFLICT (run_id, seq) DO UPDATE SET "
    + ", ".join(f"{c} = excluded.{c}" for c in EVENT_COLUMNS[2:])
)
GET_RUN = f"SELECT {', '.join(RUN_COLUMNS)} FROM {{t}}runs WHERE run_id = ?"
LIST_RUNS = f"SELECT {', '.join(RUN_COLUMNS)} FROM {{t}}runs"
READ_EVENTS = (f"SELECT {', '.join(EVENT_COLUMNS)} FROM {{t}}events "
               "WHERE run_id = ? ORDER BY seq")


def list_runs_query(status: str | None, since: float | None,
                    service: str | None, limit: int) -> tuple[str, list]:
    where, params = [], []
    for column, op, value in (("status", "=", status), ("started_at", ">=", since),
                              ("service", "=", service)):
        if value is not None:
            where.append(f"{column} {op} ?")
            params.append(value)
    query = LIST_RUNS + (f" WHERE {' AND '.join(where)}" if where else "")
    return query + " ORDER BY started_at DESC LIMIT ?", params + [limit]
