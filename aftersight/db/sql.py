"""The SQL both stores share, written once with `?` placeholders.

`{t}` is the table prefix ("" in SQLite, "aftersight." in Postgres) and
`{json}` the JSON column type. Each store supplies four primitives (`_q`,
`_execute`, `_executemany`, `_fetch`) plus `_decode` for JSON columns, and
`SqlStore` builds every store method on them.
"""

from __future__ import annotations

import json
from dataclasses import fields
from typing import Any

from aftersight.db.schemas import RUN_COLUMNS, RunRow
from aftersight.evals.schemas import Accepted, Case, EvaluatorVersion, Label, Result
from aftersight.events.schemas import Event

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
    """
    CREATE TABLE IF NOT EXISTS {t}cases (
        set_name TEXT NOT NULL,
        run_id TEXT NOT NULL,
        columns {json} NOT NULL,
        suggested {json} NOT NULL,
        added_by TEXT NOT NULL,
        added_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (set_name, run_id)
    );
    CREATE TABLE IF NOT EXISTS {t}case_rejections (
        set_name TEXT NOT NULL,
        run_id TEXT NOT NULL,
        PRIMARY KEY (set_name, run_id)
    );
    CREATE TABLE IF NOT EXISTS {t}evaluator_versions (
        name TEXT NOT NULL,
        version TEXT NOT NULL,
        kind TEXT NOT NULL,
        source TEXT NOT NULL,
        via TEXT,
        model TEXT,
        created_at DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (name, version)
    );
    CREATE TABLE IF NOT EXISTS {t}results (
        run_id TEXT NOT NULL,
        evaluator TEXT NOT NULL,
        version TEXT NOT NULL,
        value {json},
        reason TEXT NOT NULL,
        evidence {json} NOT NULL,
        error TEXT,
        cut_at_seq INTEGER,
        created_at DOUBLE PRECISION NOT NULL
    );
    CREATE INDEX IF NOT EXISTS results_evaluator ON {t}results (evaluator, created_at);
    CREATE TABLE IF NOT EXISTS {t}labels (
        run_id TEXT NOT NULL,
        evaluator TEXT NOT NULL,
        version TEXT NOT NULL,
        verdict TEXT NOT NULL,
        author TEXT NOT NULL,
        created_at DOUBLE PRECISION NOT NULL,
        value {json}
    );
    CREATE TABLE IF NOT EXISTS {t}accepted (
        evaluator TEXT PRIMARY KEY,
        version TEXT NOT NULL,
        agreement DOUBLE PRECISION NOT NULL,
        n INTEGER NOT NULL,
        accepted_at DOUBLE PRECISION NOT NULL
    );
    """,
]

SCHEMA_VERSION_TABLE = "CREATE TABLE IF NOT EXISTS {t}schema_version (version INTEGER PRIMARY KEY)"
APPLIED = "SELECT version FROM {t}schema_version"
RECORD = "INSERT INTO {t}schema_version (version) VALUES (?)"

EVENT_COLUMNS = ("run_id", "seq", "attempt", "ts", "type", "name", "parent_seq",
                 "status", "dur_ms", "payload")


def _cols(cls) -> tuple[str, ...]:
    return tuple(f.name for f in fields(cls))


def _insert(table: str, columns: tuple[str, ...], conflict: str = "") -> str:
    return (f"INSERT INTO {{t}}{table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)}){conflict}")


def _update_all(key: tuple[str, ...], columns: tuple[str, ...], keep=()) -> str:
    sets = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in key + tuple(keep))
    return f" ON CONFLICT ({', '.join(key)}) DO UPDATE SET {sets}"


def _select(table: str, columns: tuple[str, ...]) -> str:
    return f"SELECT {', '.join(columns)} FROM {{t}}{table}"


# started_at is kept: a resumed session's later attempt must not move it.
UPSERT_RUN = _insert("runs", RUN_COLUMNS, _update_all(("run_id",), RUN_COLUMNS, keep=("started_at",)))
UPSERT_EVENT = _insert("events", EVENT_COLUMNS, _update_all(("run_id", "seq"), EVENT_COLUMNS))
CASE_COLUMNS, VERSION_COLUMNS = _cols(Case), _cols(EvaluatorVersion)
RESULT_COLUMNS, LABEL_COLUMNS, ACCEPTED_COLUMNS = _cols(Result), _cols(Label), _cols(Accepted)


def list_runs_query(status: str | None, since: float | None,
                    service: str | None, limit: int) -> tuple[str, list]:
    where, params = [], []
    for column, op, value in (("status", "=", status), ("started_at", ">=", since),
                              ("service", "=", service)):
        if value is not None:
            where.append(f"{column} {op} ?")
            params.append(value)
    query = _select("runs", RUN_COLUMNS) + (f" WHERE {' AND '.join(where)}" if where else "")
    return query + " ORDER BY started_at DESC LIMIT ?", params + [limit]


class SqlStore:
    """Every store method, on the primitives each store supplies."""

    def _q(self, query: str) -> str: raise NotImplementedError
    def _execute(self, query: str, params: tuple | list = ()) -> None: raise NotImplementedError
    def _executemany(self, query: str, rows: list) -> None: raise NotImplementedError
    def _fetch(self, query: str, params: tuple | list = ()) -> list[tuple]: raise NotImplementedError
    def _decode(self, value: Any) -> Any: raise NotImplementedError

    # runs and events

    def upsert_run(self, row: RunRow) -> None:
        self._execute(self._q(UPSERT_RUN), tuple(getattr(row, c) for c in RUN_COLUMNS))

    def insert_events(self, events: list[Event]) -> None:
        self._executemany(self._q(UPSERT_EVENT), [
            (e.run_id, e.seq, e.attempt, e.ts, e.type, e.name, e.parent_seq,
             e.status, e.dur_ms, json.dumps(e.payload)) for e in events])

    def get_run(self, run_id: str) -> RunRow | None:
        rows = self._fetch(self._q(_select("runs", RUN_COLUMNS) + " WHERE run_id = ?"), (run_id,))
        return RunRow(*rows[0]) if rows else None

    def list_runs(self, *, status: str | None = None, since: float | None = None,
                  service: str | None = None, limit: int = 100) -> list[RunRow]:
        query, params = list_runs_query(status, since, service, limit)
        return [RunRow(*r) for r in self._fetch(self._q(query), params)]

    def read_events(self, run_id: str) -> list[Event]:
        rows = self._fetch(self._q(_select("events", EVENT_COLUMNS) +
                                   " WHERE run_id = ? ORDER BY seq"), (run_id,))
        return [Event(*r[:9], payload=self._decode(r[9])) for r in rows]

    # cases

    def _case_row(self, case: Case) -> tuple:
        return (case.set_name, case.run_id, json.dumps(case.columns),
                json.dumps(case.suggested), case.added_by, case.added_at)

    def add_case(self, case: Case) -> None:
        self._execute(self._q(_insert("cases", CASE_COLUMNS, " ON CONFLICT DO NOTHING")),
                      self._case_row(case))

    def update_case(self, case: Case) -> None:
        self._execute(self._q("UPDATE {t}cases SET columns = ?, suggested = ? "
                              "WHERE set_name = ? AND run_id = ?"),
                      (json.dumps(case.columns), json.dumps(case.suggested),
                       case.set_name, case.run_id))

    def cases(self, set_name: str) -> list[Case]:
        rows = self._fetch(self._q(_select("cases", CASE_COLUMNS) +
                                   " WHERE set_name = ? ORDER BY added_at, run_id"), (set_name,))
        return [Case(r[0], r[1], self._decode(r[2]), self._decode(r[3]), r[4], r[5]) for r in rows]

    def list_sets(self) -> list[str]:
        return [r[0] for r in self._fetch(self._q(
            "SELECT DISTINCT set_name FROM {t}cases ORDER BY set_name"))]

    def reject_case(self, set_name: str, run_id: str) -> None:
        self._execute(self._q(_insert("case_rejections", ("set_name", "run_id"),
                                      " ON CONFLICT DO NOTHING")), (set_name, run_id))

    def rejected(self, set_name: str) -> set[str]:
        return {r[0] for r in self._fetch(self._q(
            "SELECT run_id FROM {t}case_rejections WHERE set_name = ?"), (set_name,))}

    # evaluator versions, results, labels, acceptance

    def save_version(self, version: EvaluatorVersion) -> None:
        self._execute(self._q(_insert("evaluator_versions", VERSION_COLUMNS,
                                      " ON CONFLICT DO NOTHING")),
                      tuple(getattr(version, c) for c in VERSION_COLUMNS))

    def get_version(self, name: str, version: str) -> EvaluatorVersion | None:
        rows = self._fetch(self._q(_select("evaluator_versions", VERSION_COLUMNS) +
                                   " WHERE name = ? AND version = ?"), (name, version))
        return EvaluatorVersion(*rows[0]) if rows else None

    def add_result(self, result: Result) -> None:
        values = [getattr(result, c) for c in RESULT_COLUMNS]
        values[3], values[5] = json.dumps(result.value), json.dumps(result.evidence)
        self._execute(self._q(_insert("results", RESULT_COLUMNS)), tuple(values))

    def results(self, evaluator: str | None = None) -> list[Result]:
        query = _select("results", RESULT_COLUMNS)
        params: tuple = ()
        if evaluator is not None:
            query, params = query + " WHERE evaluator = ?", (evaluator,)
        rows = self._fetch(self._q(query + " ORDER BY created_at"), params)
        return [Result(r[0], r[1], r[2], self._decode(r[3]), r[4], self._decode(r[5]),
                       r[6], r[7], r[8]) for r in rows]

    def add_label(self, label: Label) -> None:
        values = [getattr(label, c) for c in LABEL_COLUMNS]
        values[-1] = json.dumps(label.value)
        self._execute(self._q(_insert("labels", LABEL_COLUMNS)), tuple(values))

    def labels(self, evaluator: str) -> list[Label]:
        rows = self._fetch(self._q(_select("labels", LABEL_COLUMNS) +
                                   " WHERE evaluator = ? ORDER BY created_at"), (evaluator,))
        return [Label(*r[:-1], value=self._decode(r[-1])) for r in rows]

    def set_accepted(self, accepted: Accepted) -> None:
        self._execute(self._q(_insert("accepted", ACCEPTED_COLUMNS,
                                      _update_all(("evaluator",), ACCEPTED_COLUMNS))),
                      tuple(getattr(accepted, c) for c in ACCEPTED_COLUMNS))

    def get_accepted(self, evaluator: str) -> Accepted | None:
        rows = self._fetch(self._q(_select("accepted", ACCEPTED_COLUMNS) +
                                   " WHERE evaluator = ?"), (evaluator,))
        return Accepted(*rows[0]) if rows else None
