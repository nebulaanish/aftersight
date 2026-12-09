"""Store behaviour, run against SQLite always and Postgres when
AFTERSIGHT_TEST_PG names a database."""

from __future__ import annotations

import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aftersight.db.schemas import RunRow
from aftersight.db.sqlite import SqliteStore
from aftersight.events.schemas import Event


@contextmanager
def _stores():
    """Fresh, empty stores. Postgres is wiped by dropping its schema first."""
    with tempfile.TemporaryDirectory() as tmp:
        stores = [SqliteStore(Path(tmp) / "a.db")]
        url = os.environ.get("AFTERSIGHT_TEST_PG")
        if url:
            from aftersight.integrations.postgres import PostgresStore
            pg = PostgresStore.from_conn_string(url)
            pg.drop_schema()
            pg.setup()
            stores.append(pg)
        try:
            yield stores
        finally:
            for store in stores:
                store.close()


def _run(run_id: str, started: float = 1.0, **fields) -> RunRow:
    return RunRow(run_id=run_id, session_id=None, service="svc", started_at=started, **fields)


def _event(seq: int, **payload) -> Event:
    return Event(run_id="r1", seq=seq, attempt=1, ts=1.0, type="run.start", payload=payload)


def test_insert_events_sameSeqTwice_keepsOneRow():
    with _stores() as stores:
        for store in stores:
            store.upsert_run(_run("r1"))
            store.insert_events([_event(1, k="v")])
            store.insert_events([_event(1, k="v")])
            assert [e.seq for e in store.read_events("r1")] == [1]


def test_read_events_afterInsert_roundTripsPayload():
    with _stores() as stores:
        for store in stores:
            store.upsert_run(_run("r1"))
            store.insert_events([_event(1, text="héllo", n=3)])
            assert store.read_events("r1")[0].payload == {"text": "héllo", "n": 3}


def test_list_runs_statusFilter_returnsOnlyMatchingNewestFirst():
    with _stores() as stores:
        for store in stores:
            store.upsert_run(_run("r1", 1.0, status="ok"))
            store.upsert_run(_run("r2", 2.0, status="failed"))
            store.upsert_run(_run("r3", 3.0, status="failed"))
            assert [r.run_id for r in store.list_runs(status="failed")] == ["r3", "r2"]


def test_setup_calledTwice_isIdempotent():
    with _stores() as stores:
        for store in stores:
            store.setup()
            store.setup()
            assert store.get_run("missing") is None


def test_upsert_run_existingId_updatesEndFields():
    with _stores() as stores:
        for store in stores:
            store.upsert_run(_run("r1"))
            store.upsert_run(_run("r1", status="ok", ended_at=5.0))
            assert store.get_run("r1").status == "ok"


def test_upsert_run_resumedLater_keepsFirstStartedAt():
    with _stores() as stores:
        for store in stores:
            store.upsert_run(_run("r1", 1.0))
            store.upsert_run(_run("r1", 9.0))
            assert store.get_run("r1").started_at == 1.0


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
