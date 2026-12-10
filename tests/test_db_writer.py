"""The background database writer must never slow down or break the host app."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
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
    writer = DbWriter(lambda: store)
    try:
        writer(_event(1))  # would hang here if emit waited on the database
        assert writer.dropped("r1") == 0
    finally:
        store.release.set()


def test_call_queueFull_countsDrops():
    store = _BlockedStore()
    writer = DbWriter(lambda: store, queue_max=2, batch=1)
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
        writer_module._WRITERS[url] = DbWriter(_RaisingStore, retry_max_sec=0)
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
        writer = DbWriter(lambda: store)
        writer.submit_run(RunRow(run_id="r1", session_id=None, service="s", started_at=1.0))
        for seq in range(1, 1201):
            writer(_event(seq))
        assert writer.flush(5.0) is True
        assert len(store.read_events("r1")) == 1200


class _FlakyStore:
    """Loses its connection on the first write, like a restarted Postgres."""

    def __init__(self, real):
        self.real, self.lost, self.stored = real, False, threading.Event()

    def upsert_run(self, row): self.real.upsert_run(row)

    def insert_events(self, events):
        if not self.lost:
            self.lost = True
            raise ConnectionError("the connection is lost")
        self.real.insert_events(events)
        self.stored.set()

    def close(self): pass


class _PoisonStore:
    """Rejects one event for good, like a value the database cannot store."""

    def __init__(self, real):
        self.real, self.gate = real, threading.Event()

    def upsert_run(self, row):
        self.gate.wait()  # holds the thread so the test can queue one full batch
        self.real.upsert_run(row)

    def insert_events(self, events):
        if any(e.seq == 5 for e in events):
            raise ValueError("cannot store event 5")
        self.real.insert_events(events)

    def close(self): pass


def test_init_storeOpenHangs_returnsImmediately():
    hang = threading.Event()
    writer = DbWriter(lambda: hang.wait() or _BlockedStore())  # an unreachable host
    try:
        writer(_event(1))
        assert writer.dropped("r1") == 0
    finally:
        hang.set()


def test_write_connectionLostOnce_reopensAndStores():
    with tempfile.TemporaryDirectory() as tmp:
        real = SqliteStore(Path(tmp) / "a.db")
        flaky = _FlakyStore(real)
        writer = DbWriter(lambda: flaky)  # the same object, reopened after the loss
        writer(_event(1))
        assert flaky.stored.wait(10.0)
        assert [e.seq for e in real.read_events("r1")] == [1]


def test_write_oneBadEventInBatch_storesTheRestAndDropsOne():
    with tempfile.TemporaryDirectory() as tmp:
        real = SqliteStore(Path(tmp) / "a.db")
        store = _PoisonStore(real)
        writer = DbWriter(lambda: store, retry_max_sec=60)
        writer.submit_run(RunRow(run_id="r1", session_id=None, service="s", started_at=1.0))
        for seq in range(1, 11):
            writer(_event(seq))
        store.gate.set()
        assert writer.flush(10.0) is True
        assert len(real.read_events("r1")) == 9 and writer.dropped("r1") == 1


def test_call_unserializablePayload_storesItAsText():
    with tempfile.TemporaryDirectory() as tmp:
        real = SqliteStore(Path(tmp) / "a.db")
        writer = DbWriter(lambda: real)
        writer(Event(run_id="r1", seq=1, attempt=1, ts=1.0, type="log",
                     payload={"arg": object()}))
        writer.flush(5.0)
        assert isinstance(real.read_events("r1")[0].payload["arg"], str)


def test_flush_run_databaseDown_returnsWithoutWaiting():
    writer = DbWriter(_RaisingStore, retry_max_sec=60)
    writer(_event(1))
    began = time.monotonic()
    assert writer.flush_run("r1", 30.0) is False
    assert time.monotonic() - began < 1.0


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
