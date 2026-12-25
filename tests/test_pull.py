"""Pulling a run from the database back into plain files."""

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
from aftersight.pull import pull_run
from aftersight.run import api


def _recorded(tmp: str):
    api._run.set(None)
    url = f"sqlite:///{tmp}/a.db"
    run = aftersight.start(root=f"{tmp}/local", quiet=True, db=url)
    with aftersight.span("step"):
        aftersight.log("hello")
    run.finalize("ok")
    get_writer(url).flush()  # what process exit does; finalize may not wait
    _recorded.local_dir = Path(run.dir)
    return run.run_id, open_store(url), url


def _cli(args: list[str]) -> tuple[int, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = cli.main(args)
    return code, err.getvalue()


def test_pull_run_recordedRun_traceMatchesLocalRecording():
    with tempfile.TemporaryDirectory() as tmp:
        run_id, store, _ = _recorded(tmp)
        pulled = pull_run(store, run_id, Path(tmp) / "pulled")
        assert (pulled / "trace.jsonl").read_text() == \
            (_recorded.local_dir / "trace.jsonl").read_text()


def test_pull_run_recordedRun_writesOutline():
    with tempfile.TemporaryDirectory() as tmp:
        run_id, store, _ = _recorded(tmp)
        pulled = pull_run(store, run_id, Path(tmp) / "pulled")
        assert (pulled / "outline.md").read_text().startswith(f"# run {run_id} · ok")


def test_pull_unknownRunId_exitsTwoNamingTheId():
    with tempfile.TemporaryDirectory() as tmp:
        _, _, url = _recorded(tmp)
        code, err = _cli(["pull", "nope", "--db", url, "--root", f"{tmp}/pulled"])
        assert code == 2 and "nope" in err


def test_pull_noDbConfigured_exitsTwo():
    saved = os.environ.pop(constants.ENV_DB, None)
    try:
        code, err = _cli(["pull", "anything"])
        assert code == 2 and constants.ENV_DB in err
    finally:
        if saved is not None:
            os.environ[constants.ENV_DB] = saved


def test_pull_run_overLocalRecording_leavesItIntact():
    with tempfile.TemporaryDirectory() as tmp:
        run_id, store, _ = _recorded(tmp)
        kept = _recorded.local_dir / "artifacts" / "report.txt"
        kept.write_text("mine")
        try:
            pull_run(store, run_id, Path(tmp) / "local")
        except FileExistsError:
            pass
        assert kept.read_text() == "mine"


def test_pull_run_pathLikeRunId_raisesValueError():
    with tempfile.TemporaryDirectory() as tmp:
        _, store, _ = _recorded(tmp)
        try:
            pull_run(store, "../..", Path(tmp) / "pulled")
        except ValueError:
            return
        raise AssertionError("expected ValueError")


def test_pull_unreachableDatabase_exitsTwo():
    code, err = _cli(["pull", "x", "--db", "postgresql://u:p@127.0.0.1:1/db"])
    assert code == 2 and "aftersight:" in err


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
