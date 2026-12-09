"""Judge backends, tested through a fake `claude` on PATH: no live calls."""

from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aftersight import constants
from aftersight.evals.judge import ClaudeJudge, JudgeError, get_judge, verdict
from aftersight.evals.schemas import RunView
from aftersight.events.schemas import Event


@contextmanager
def _path_with(reply: str | None):
    """PATH holding only a fake `claude` that answers `reply` (None: no claude),
    and no API key, so nothing real can be reached."""
    saved = {k: os.environ.get(k) for k in ("PATH", constants.ENV_JUDGE_API_KEY)}
    with tempfile.TemporaryDirectory() as tmp:
        if reply is not None:
            script = Path(tmp) / "claude"
            script.write_text(f"#!{sys.executable}\nimport sys, json\nsys.stdin.read()\n"
                              f"print(json.dumps({{'result': {json.dumps(reply)}}}))\n")
            script.chmod(script.stat().st_mode | stat.S_IEXEC)
        os.environ["PATH"] = tmp
        os.environ.pop(constants.ENV_JUDGE_API_KEY, None)
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _run(text: str = "wrote hello.txt") -> RunView:
    return RunView(events=[Event(run_id="r1", seq=1, attempt=1, ts=1.0, type="log",
                                 payload={"message": text})], meta={})


def test_verdict_fencedJsonReply_parsesPassAndEvidence():
    reply = 'Sure.\n```json\n{"pass": false, "reason": "no write", "evidence": [15]}\n```'
    with _path_with(reply):
        assert verdict(ClaudeJudge(), "check", "t", _run())[:3] == (False, "no write", [15])


def test_verdict_proseOnlyReply_raisesJudgeError():
    with _path_with("I think it passed."):
        try:
            verdict(ClaudeJudge(), "check", "t", _run())
        except JudgeError as exc:
            assert "without JSON" in str(exc)
            return
    raise AssertionError("expected JudgeError")


def test_get_judge_nothingAvailable_namesTheFixes():
    with _path_with(None):
        try:
            get_judge(None)
        except JudgeError as exc:
            assert "claude" in str(exc) and constants.ENV_JUDGE_API_KEY in str(exc)
            return
    raise AssertionError("expected JudgeError")


def test_verdict_hugeTranscript_cutsAndReportsSeq():
    events = [Event(run_id="r1", seq=i, attempt=1, ts=float(i), type="log",
                    payload={"message": "x" * 2000}) for i in range(1, 200)]
    with _path_with('{"pass": true, "reason": "ok", "evidence": []}'):
        assert verdict(ClaudeJudge(), "check", "t", RunView(events=events, meta={}))[3] is not None


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
