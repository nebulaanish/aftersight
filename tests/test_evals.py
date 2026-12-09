"""Evaluators, cases, pivots and the drift check, through the public functions."""

from __future__ import annotations

import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aftersight.evals.evaluators import discover, evaluate, spec_from_source, version_of
from aftersight.evals.schemas import RunView
from aftersight.evals.schemas import Case

GOOD = '''
import aftersight
from aftersight import Score

@aftersight.evaluator
def {name}(case, run):
    return Score(run.meta["errors"] == 0)
'''


def _write(directory: Path, name: str, text: str) -> None:
    (directory / name).write_text(textwrap.dedent(text))


def _case() -> Case:
    return Case("s", "r1", {}, {}, "me", 1.0)


def _run() -> RunView:
    return RunView(events=[], meta={"errors": 0})


def test_discover_pythonEvaluator_findsDecoratedFunction():
    with tempfile.TemporaryDirectory() as tmp:
        _write(Path(tmp), "no_errors.py", GOOD.format(name="no_errors"))
        specs, problems = discover(Path(tmp))
        assert [s.name for s in specs] == ["no_errors"] and problems == []


def test_discover_syntaxError_reportsFileAndKeepsOthers():
    with tempfile.TemporaryDirectory() as tmp:
        _write(Path(tmp), "broken.py", "def (\n")
        _write(Path(tmp), "good.py", GOOD.format(name="good"))
        specs, problems = discover(Path(tmp))
        assert [s.name for s in specs] == ["good"] and "broken.py" in problems[0]


def test_discover_judgeFile_readsNameAndInstruction():
    with tempfile.TemporaryDirectory() as tmp:
        _write(Path(tmp), "x.md", "---\nname: claimed_success\nvia: claude\n---\nFail if it lied.\n")
        spec = discover(Path(tmp))[0][0]
        assert (spec.name, spec.kind, spec.instruction) == ("claimed_success", "judge", "Fail if it lied.")


def test_version_of_judgeWithOtherModel_changes():
    spec = spec_from_source("j", "judge", "---\nname: j\n---\nCheck it.\n")
    assert version_of(spec, "api", "m1") != version_of(spec, "api", "m2")


def test_evaluate_pythonRaises_recordsErrorResult():
    spec = spec_from_source("boom", "python", GOOD.format(name="boom").replace(
        'run.meta["errors"] == 0', "1 / 0"))
    result = evaluate(spec, _case(), _run())
    assert result.value is None and "ZeroDivisionError" in result.error


def test_evaluate_pythonEvaluator_returnsItsScore():
    spec = spec_from_source("no_errors", "python", GOOD.format(name="no_errors"))
    assert evaluate(spec, _case(), _run()).value is True


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
