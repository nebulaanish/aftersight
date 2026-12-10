"""The `aftersight eval` commands, end to end against a SQLite store."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_judge import _path_with

from aftersight import cli
from aftersight.db.schemas import RunRow
from aftersight.db.setup import open_store
from aftersight.evals.schemas import Result

JUDGE = "---\nname: claimed_success\nmodel: sonnet\n---\nFail if the agent claimed work it did not do.\n"


def _cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


def _db(tmp: str, n: int = 2) -> str:
    url = f"sqlite:///{tmp}/a.db"
    store = open_store(url)
    for i in range(1, n + 1):
        store.upsert_run(RunRow(run_id=f"r{i}", session_id=None, service="svc",
                                started_at=float(i), status="ok", task="write hello.txt"))
    store.close()
    return url


def test_eval_add_unknownRun_exitsTwoNamingIt():
    with tempfile.TemporaryDirectory() as tmp:
        code, _, err = _cli("eval", "add", "smoke", "nope", "--db", _db(tmp))
        assert code == 2 and "nope" in err


def test_eval_run_withFakeClaude_printsOneLinePerCase():
    with tempfile.TemporaryDirectory() as tmp:
        url = _db(tmp)
        (Path(tmp) / "evals").mkdir()
        (Path(tmp) / "evals" / "claimed.md").write_text(JUDGE)
        _cli("eval", "add", "smoke", "r1", "r2", "--db", url)
        with _path_with('{"pass": false, "reason": "no write event", "evidence": [3]}'):
            code, out, _ = _cli("eval", "run", "smoke", "--via", "claude", "--db", url,
                                "--dir", f"{tmp}/evals")
        assert code == 0 and sum(" fail " in line for line in out.splitlines()) == 2


def test_eval_check_refused_exitsOne():
    with tempfile.TemporaryDirectory() as tmp:
        url = _db(tmp, 3)
        (Path(tmp) / "evals").mkdir()
        (Path(tmp) / "evals" / "claimed.md").write_text(JUDGE)
        with _path_with('{"pass": true, "reason": "ok", "evidence": []}'):
            code, out, _ = _cli("eval", "check", "claimed_success", "--via", "claude",
                                "--db", url, "--dir", f"{tmp}/evals")
        assert code == 1 and "labelled cases" in out


def test_eval_pivot_printsHeaderWithEvaluatorVersion():
    with tempfile.TemporaryDirectory() as tmp:
        url = _db(tmp)
        _cli("eval", "add", "smoke", "r1", "--db", url)
        store = open_store(url)
        store.add_result(Result("r1", "e", "abcd1234", True, "", [], None, None, 1.0))
        store.close()
        code, out, _ = _cli("eval", "pivot", "smoke", "--by", "difficulty", "--db", url)
        assert code == 0 and "e@abcd1234" in out.splitlines()[0]


def test_eval_run_judgeFilesNamingDifferentBackends_eachUsesItsOwn():
    with tempfile.TemporaryDirectory() as tmp:
        url = _db(tmp, 1)
        (Path(tmp) / "evals").mkdir()
        (Path(tmp) / "evals" / "a.md").write_text("---\nname: a\nvia: claude\nmodel: m\n---\nCheck.\n")
        (Path(tmp) / "evals" / "b.md").write_text("---\nname: b\nvia: codex\nmodel: m\n---\nCheck.\n")
        _cli("eval", "add", "smoke", "r1", "--db", url)
        codex = ("out = sys.argv[sys.argv.index('-o') + 1]\n"
                 "open(out, 'w').write('{\"pass\": true, \"reason\": \"\", \"evidence\": []}')")
        with _path_with('{"pass": true, "reason": "", "evidence": []}'), \
                _extra_on_path("codex", codex):
            _cli("eval", "run", "smoke", "--db", url, "--dir", f"{tmp}/evals")
        store = open_store(url)
        vias = {r.evaluator: store.get_version(r.evaluator, r.version).via for r in store.results()}
        assert vias == {"a": "claude", "b": "codex"}


@contextlib.contextmanager
def _extra_on_path(name: str, body: str):
    """Adds one more fake executable to the PATH _path_with set up."""
    directory = Path(os.environ["PATH"].split(os.pathsep)[0])
    path = directory / name
    path.write_text(f"#!{sys.executable}\nimport sys, json\nsys.stdin.read()\n{body}\n")
    path.chmod(0o755)
    yield


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
