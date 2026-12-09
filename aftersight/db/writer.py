"""The background writer between every run's sink and the database.

`emit()` only puts the event on a bounded queue; one daemon thread per
process opens the store and writes batches. A full queue, an unreachable host
or a database that stays down drops events and counts them per run. It never
blocks or raises in the host app.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace

from aftersight import constants
from aftersight.db.schemas import RunRow, Store
from aftersight.events.schemas import Event
from aftersight.utils import log_error

Item = Event | RunRow | threading.Event  # an Event marker means "everything before me is done"


class DbWriter:
    def __init__(self, open_store: Callable[[], Store], *,
                 queue_max: int = constants.DB_QUEUE_MAX,
                 batch: int = constants.DB_BATCH_EVENTS,
                 retry_max_sec: float = constants.DB_RETRY_MAX_SEC):
        # Opened in the writer thread, never in start(): an unreachable host can
        # take minutes to time out, and the host app must not wait for it.
        self._open, self._store = open_store, None
        self._queue: queue.Queue[Item] = queue.Queue(maxsize=queue_max)
        self._batch, self._retry_max = batch, retry_max_sec
        self._drops: dict[str, int] = defaultdict(int)
        self._state = threading.Condition()
        self.healthy: bool | None = None  # unknown until the first write
        self._last_warning = 0.0
        threading.Thread(target=self._loop, name="aftersight-db", daemon=True).start()

    def __call__(self, event: Event) -> None:
        # Serialised here, on a copy: later writers (BlobWriter) change the payload
        # in place, and a value json cannot encode must cost only its own event.
        payload = json.loads(json.dumps(event.payload, default=str))
        self._put(replace(event, payload=payload), event.run_id)

    def submit_run(self, row: RunRow) -> None:
        self._put(row, row.run_id)

    def dropped(self, run_id: str) -> int:
        with self._state:
            return self._drops.get(run_id, 0)

    def flush_run(self, run_id: str, timeout: float = constants.DB_FINAL_FLUSH_SEC) -> bool:
        """At the end of a run: waits until everything queued so far is written,
        but only while the database is known to work. Unreachable or not yet
        reached, it returns False at once, so a request never waits on it."""
        return self._wait(timeout, lambda: self.healthy is True)

    def flush(self, timeout: float = constants.DB_FINAL_FLUSH_SEC) -> bool:
        """At process exit: also waits for a database not yet reached, so a
        short script's events are not lost. Not for one known to be down."""
        return self._wait(timeout, lambda: self.healthy is not False)

    def _wait(self, timeout: float, keep_waiting) -> bool:
        done = threading.Event()
        try:
            self._queue.put_nowait(done)
        except queue.Full:
            return False
        with self._state:
            self._state.wait_for(lambda: done.is_set() or not keep_waiting(), timeout)
        return done.is_set()

    def _put(self, item: Item, run_id: str) -> None:
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._drop([run_id], "the database writer is behind")

    def _drop(self, run_ids: list[str], why: str) -> None:
        with self._state:
            for run_id in run_ids:
                self._drops[run_id] += 1
            now = time.monotonic()
            if now - self._last_warning < constants.DB_DROP_WARN_EVERY_SEC:
                return
            self._last_warning = now
        log_error(f"dropped {len(run_ids)} event(s): {why}")

    def _set_healthy(self, healthy: bool) -> None:
        with self._state:
            self.healthy = healthy
            self._state.notify_all()

    def _loop(self) -> None:
        # Connect straight away, so the database's health is known by the time
        # a typical run ends and finalize() knows whether to wait for it.
        try:
            self._store = self._open()
            self._set_healthy(True)
        except Exception as exc:  # noqa: BLE001
            self._set_healthy(False)
            log_error(f"cannot reach the database yet, will keep trying: {exc}")
        while True:
            items = [self._queue.get()]
            while len(items) < self._batch:
                try:
                    items.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            data = [i for i in items if not isinstance(i, threading.Event)]
            if data:
                self._write(data)
            with self._state:
                for marker in items:
                    if isinstance(marker, threading.Event):
                        marker.set()
                self._state.notify_all()

    def _attempt(self, items: list[Event | RunRow]) -> None:
        """Writes in queue order, so a run's start row lands before its end row."""
        if self._store is None:
            self._store = self._open()
        events: list[Event] = []
        for item in items:
            if isinstance(item, RunRow):
                if events:
                    self._store.insert_events(events)
                    events = []
                self._store.upsert_run(item)
            else:
                events.append(item)
        if events:
            self._store.insert_events(events)

    def _reset(self) -> None:
        """Drops the connection, so the next attempt opens a fresh one. This is
        how a restarted or failed-over Postgres is survived."""
        store, self._store = self._store, None
        try:
            if store is not None:
                store.close()
        except Exception:  # noqa: BLE001
            pass

    def _write(self, items: list[Event | RunRow]) -> None:
        delay, deadline = constants.DB_RETRY_START_SEC, time.monotonic() + self._retry_max
        while True:
            try:
                self._attempt(items)
                self._set_healthy(True)
                return
            except Exception as exc:  # noqa: BLE001 (a dead database must not kill the thread)
                self._reset()
                error = exc
            # One item at a time: if any succeed the database is up, and the
            # ones that fail never will, so they are dropped instead of retried.
            if len(items) > 1:
                failed = []
                for item in items:
                    try:
                        self._attempt([item])
                    except Exception:  # noqa: BLE001
                        self._reset()
                        failed.append(item)
                if len(failed) < len(items):
                    self._set_healthy(True)
                    if failed:
                        self._drop([i.run_id for i in failed], f"the database refused them: {error}")
                    return
            self._set_healthy(False)
            if time.monotonic() + delay > deadline:
                self._drop([i.run_id for i in items], f"{error}. If the tables are "
                           'missing, run "aftersight db setup" against this database')
                return
            time.sleep(delay)
            delay *= 2


_WRITERS: dict[str, DbWriter] = {}
_WRITERS_LOCK = threading.Lock()


def get_writer(url: str) -> DbWriter:
    """One writer per process per database. Never connects."""
    with _WRITERS_LOCK:
        if url not in _WRITERS:
            from aftersight.db.setup import open_store

            _WRITERS[url] = DbWriter(lambda: open_store(url))
        return _WRITERS[url]


def flush_all() -> None:
    """Called at exit by the run API, after the open runs are finalized."""
    with _WRITERS_LOCK:
        writers = list(_WRITERS.values())
    for writer in writers:
        writer.flush()
