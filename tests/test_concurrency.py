"""Runs that are open at the same time, as in a server handling two requests."""

from __future__ import annotations

import logging
import sys
import tempfile
import gc
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from opentelemetry import trace

import aftersight
from aftersight.run import api
from aftersight.db.setup import open_store
from aftersight.db.writer import get_writer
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


def _pool_request(i: int, tmp: Path, barrier: threading.Barrier, dirs: dict,
                  pool: ThreadPoolExecutor) -> None:
    api._run.set(None)
    with aftersight.start(root=tmp, quiet=True, session_id=f"p{i}") as run:
        dirs[i] = Path(run.dir)
        barrier.wait()
        if i == 0:
            with trace.get_tracer("t").start_as_current_span("parent-0") as parent:
                # A pool thread has no run in its context, only the OTel parent.
                ctx = trace.set_span_in_context(parent)
                pool.submit(lambda: trace.get_tracer("t").start_span("child-0", ctx).end()).result()
                pool.submit(lambda: logging.getLogger("t").warning("poollog-0")).result()
        barrier.wait()


def test_span_inPoolThreadWhileTwoRunsOpen_neverLandsInTheOtherRun():
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as pool:
        barrier, dirs = threading.Barrier(2), {}
        threads = [threading.Thread(target=_pool_request,
                                    args=(i, Path(tmp), barrier, dirs, pool)) for i in (0, 1)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        other = list(read_events(dirs[1]))
        seen = {e.name for e in other} | {e.payload.get("message") for e in other}
        assert "child-0" not in seen and "poollog-0" not in seen
        assert "child-0" in {e.name for e in read_events(dirs[0])}


def test_span_inPoolThreadWithOneRunOpen_attachesToThatRun():
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as pool:
        api._run.set(None)
        with aftersight.start(root=tmp, quiet=True) as run:
            def step():
                with aftersight.span("pooled"):
                    pass
            pool.submit(step).result()
        assert "pooled" in {e.name for e in read_events(Path(run.dir))}
        assert len(list((Path(tmp) / "runs").iterdir())) == 1


def test_start_manySequentialRuns_areReleasedAfterwards():
    with tempfile.TemporaryDirectory() as tmp:
        refs = []
        for _ in range(20):
            api._run.set(None)
            with aftersight.start(root=tmp, quiet=True, keep_runs=0) as run:
                trace.get_tracer("t").start_span("never-ended")  # abandoned
                refs.append(weakref.ref(run))
            del run
        api._run.set(None)  # this thread's context keeps its last run until the next start()
        gc.collect()
        assert sum(ref() is not None for ref in refs) == 0


def test_start_calledRepeatedly_wrapsExcepthookOnce():
    with tempfile.TemporaryDirectory() as tmp:
        api._run.set(None)
        with aftersight.start(root=tmp, quiet=True):
            pass
        hook = sys.excepthook
        for _ in range(3):
            api._run.set(None)
            with aftersight.start(root=tmp, quiet=True):
                pass
        assert sys.excepthook is hook


def test_span_endingAfterItsRunFinished_isNotRecorded():
    with tempfile.TemporaryDirectory() as tmp:
        api._run.set(None)
        url = f"sqlite:///{tmp}/a.db"
        with aftersight.start(root=tmp, quiet=True, db=url) as run:
            late = trace.get_tracer("t").start_span("outlives-run")
        late.end()
        get_writer(url).flush()
        assert open_store(url).read_events(run.run_id)[-1].type == "run.end"


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
