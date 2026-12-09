"""The background writer between every run's sink and the database.

`emit()` only puts the event on a bounded queue; one daemon thread per
process writes batches. A full queue or a database that stays down drops
events and counts them per run, it never blocks or raises in the host app.
"""

from __future__ import annotations

import atexit
import queue
import threading
import time
from collections import defaultdict
from dataclasses import replace

from aftersight import constants
from aftersight.db.schemas import RunRow, Store
from aftersight.events.schemas import Event
from aftersight.utils import log_error


class DbWriter:
    def __init__(self, store: Store, *, queue_max: int = constants.DB_QUEUE_MAX,
                 batch: int = constants.DB_BATCH_EVENTS,
                 interval: float = constants.DB_FLUSH_SEC,
                 retry_max_sec: float = constants.DB_RETRY_MAX_SEC):
        self.store = store
        self._queue: queue.Queue[Event | RunRow] = queue.Queue(maxsize=queue_max)
        self._batch, self._interval, self._retry_max = batch, interval, retry_max_sec
        self._drops: dict[str, int] = defaultdict(int)
        self._drops_lock = threading.Lock()
        self._last_warning = 0.0
        threading.Thread(target=self._loop, name="aftersight-db", daemon=True).start()

    def __call__(self, event: Event) -> None:
        # A copy: later writers (BlobWriter) change the payload in place, and the
        # database keeps the full text inline.
        self._put(replace(event, payload=dict(event.payload)), event.run_id)

    def submit_run(self, row: RunRow) -> None:
        self._put(row, row.run_id)

    def dropped(self, run_id: str) -> int:
        with self._drops_lock:
            return self._drops.get(run_id, 0)

    def flush(self, timeout: float = constants.DB_FINAL_FLUSH_SEC) -> bool:
        """Waits until everything queued so far is written or dropped."""
        with self._queue.all_tasks_done:
            return self._queue.all_tasks_done.wait_for(
                lambda: self._queue.unfinished_tasks == 0, timeout)

    def _put(self, item: Event | RunRow, run_id: str) -> None:
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._drop([run_id], "the database writer is behind")

    def _drop(self, run_ids: list[str], why: str) -> None:
        with self._drops_lock:
            for run_id in run_ids:
                self._drops[run_id] += 1
            now = time.monotonic()
            if now - self._last_warning < constants.DB_DROP_WARN_EVERY_SEC:
                return
            self._last_warning = now
        log_error(f"dropped {len(run_ids)} event(s): {why}")

    def _loop(self) -> None:
        while True:
            items = [self._queue.get()]
            while len(items) < self._batch:
                try:
                    items.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            try:
                self._write(items)
            finally:
                for _ in items:
                    self._queue.task_done()

    def _write(self, items: list[Event | RunRow]) -> None:
        """Writes in queue order, so a run's row lands before its end row."""
        delay, deadline = constants.DB_RETRY_START_SEC, time.monotonic() + self._retry_max
        while True:
            try:
                events: list[Event] = []
                for item in items:
                    if isinstance(item, RunRow):
                        if events:
                            self.store.insert_events(events)
                            events = []
                        self.store.upsert_run(item)
                    else:
                        events.append(item)
                if events:
                    self.store.insert_events(events)
                return
            except Exception as exc:  # noqa: BLE001 (a dead database must not kill the thread)
                if time.monotonic() + delay > deadline:
                    self._drop([i.run_id for i in items], f"{exc}. If the tables are "
                               'missing, run "aftersight db setup" against this database')
                    return
                time.sleep(delay)
                delay *= 2


_WRITERS: dict[str, DbWriter] = {}
_WRITERS_LOCK = threading.Lock()


def get_writer(url: str) -> DbWriter:
    """One writer per process per database, flushed at exit."""
    with _WRITERS_LOCK:
        if url not in _WRITERS:
            from aftersight.db.setup import open_store

            _WRITERS[url] = writer = DbWriter(open_store(url))
            atexit.register(writer.flush)
        return _WRITERS[url]
