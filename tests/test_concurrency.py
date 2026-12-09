"""Runs that are open at the same time, as in a server handling two requests."""

from __future__ import annotations

import logging
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opentelemetry import trace

import aftersight
from aftersight.run import api
from aftersight.writers.trace import read_events


def _request(i: int, tmp: Path, barrier: threading.Barrier, dirs: dict) -> None:
    api._run.set(None)
    with aftersight.start(root=tmp, quiet=True, session_id=f"s{i}") as run:
        dirs[i] = Path(run.dir)
        barrier.wait()
        with trace.get_tracer("t").start_as_current_span(f"span-{i}"):
            pass
        logging.getLogger("t").warning(f"log-{i}")
        barrier.wait()


def test_start_twoThreadsWithOwnRuns_eachTraceHoldsOnlyItsOwnSpans():
    with tempfile.TemporaryDirectory() as tmp:
        barrier, dirs = threading.Barrier(2), {}
        threads = [threading.Thread(target=_request, args=(i, Path(tmp), barrier, dirs))
                   for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        events = list(read_events(dirs[0]))
        seen = {e.name for e in events} | {e.payload.get("message") for e in events}
        assert "span-0" in seen and "log-0" in seen
        assert "span-1" not in seen and "log-1" not in seen


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
