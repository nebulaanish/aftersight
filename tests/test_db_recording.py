"""Runs recorded into the database when one is configured."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aftersight
from aftersight import cli, constants
from aftersight.db.setup import open_store
from aftersight.db.writer import get_writer
from aftersight.run import api
from aftersight.writers.trace import read_events


def _record(tmp: str):
    api._run.set(None)
    url = f"sqlite:///{tmp}/a.db"
    run = aftersight.start(root=tmp, quiet=True, db=url, task="t")
    with aftersight.span("step"):
        pass
    run.finalize("ok")
    get_writer(url).flush()  # what process exit does; finalize may not wait
    return run, open_store(url)


def test_finalize_withSqliteDb_storesRunRowWithFinalStatus():
    with tempfile.TemporaryDirectory() as tmp:
        run, store = _record(tmp)
        assert store.get_run(run.run_id).status == "ok"


def test_finalize_withSqliteDb_storesSameEventsAsTraceFile():
    with tempfile.TemporaryDirectory() as tmp:
        run, store = _record(tmp)
        stored = [e.seq for e in store.read_events(run.run_id)]
        assert stored == [e.seq for e in read_events(Path(run.dir))]


def test_open_store_unknownScheme_raisesNamingAcceptedForms():
    try:
        open_store("mysql://x")
    except ValueError as exc:
        assert "postgresql://" in str(exc) and "sqlite:///" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_db_setup_noUrl_exitsTwo():
    saved = os.environ.pop(constants.ENV_DB, None)
    try:
        assert cli.main(["db", "setup"]) == 2
    finally:
        if saved is not None:
            os.environ[constants.ENV_DB] = saved


def test_log_error_afterStartHooksLogging_stillReachesStderr():
    from aftersight.utils import log_error
    with tempfile.TemporaryDirectory() as tmp:
        api._run.set(None)
        with aftersight.start(root=tmp, quiet=True):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                log_error("database writer did not finish")
        assert "database writer did not finish" in err.getvalue()


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
