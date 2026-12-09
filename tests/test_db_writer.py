"""The background database writer must never slow down or break the host app."""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aftersight
from aftersight.db import writer as writer_module
from aftersight.db.schemas import RunRow
from aftersight.db.sqlite import SqliteStore
from aftersight.db.writer import DbWriter
from aftersight.events.schemas import Event
from aftersight.run import api
from aftersight.writers.trace import read_events


def _event(seq: int, run_id: str = "r1") -> Event:
    return Event(run_id=run_id, seq=seq, attempt=1, ts=1.0, type="log", payload={})


class _BlockedStore:
    """Every write waits until released, like a database that stopped answering."""

    def __init__(self):
        self.entered, self.release = threading.Event(), threading.Event()

    def upsert_run(self, row): self.insert_events([])

    def insert_events(self, events):
        self.entered.set()
        self.release.wait()

    def close(self): pass


class _RaisingStore:
    def upsert_run(self, row): raise ConnectionError("database is down")
    def insert_events(self, events): raise ConnectionError("database is down")
    def close(self): pass


def test_call_storeBlocked_returnsWithoutWaiting():
    store = _BlockedStore()
    writer = DbWriter(store)
    try:
        writer(_event(1))  # would hang here if emit waited on the database
        assert writer.dropped("r1") == 0
    finally:
        store.release.set()


def test_call_queueFull_countsDrops():
    store = _BlockedStore()
    writer = DbWriter(store, queue_max=2, batch=1)
    try:
        writer(_event(1))
        store.entered.wait()  # the thread now holds event 1 inside the blocked store
        for seq in range(2, 7):
            writer(_event(seq))
        assert writer.dropped("r1") == 3
    finally:
        store.release.set()


def test_emit_storeRaises_neverRaisesAndFilesComplete():
    with tempfile.TemporaryDirectory() as tmp:
        url = "sqlite:///raising-store-for-test"
        writer_module._WRITERS[url] = DbWriter(_RaisingStore(), retry_max_sec=0)
        api._run.set(None)
        run = aftersight.start(root=tmp, quiet=True, db=url)
        for name in ("a", "b", "c"):
            with aftersight.span(name):
                pass
        run.finalize("ok")
        types = [e.type for e in read_events(Path(run.dir))]
        assert types[0] == "run.start" and types[-1] == "run.end" and len(types) == 8


def test_flush_pendingEvents_allStoredWithinTimeout():
    with tempfile.TemporaryDirectory() as tmp:
        store = SqliteStore(Path(tmp) / "a.db")
        writer = DbWriter(store)
        writer.submit_run(RunRow(run_id="r1", session_id=None, service="s", started_at=1.0))
        for seq in range(1, 1201):
            writer(_event(seq))
        assert writer.flush(5.0) is True
        assert len(store.read_events("r1")) == 1200


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
