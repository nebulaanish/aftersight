"""Evaluators, cases, pivots and the drift check, through the public functions."""

from __future__ import annotations

import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aftersight.evals.evaluators import discover, evaluate, spec_from_source, version_of
from aftersight.db.schemas import RunRow
from aftersight.db.sqlite import SqliteStore
from aftersight.evals import cases as eval_cases
from aftersight.evals.guard import check, human_truth, label
from aftersight.evals.pivot import pivot
from aftersight.evals.schemas import (Accepted, Case, EvaluatorSpec, EvaluatorVersion, Label,
                                      Result, RunView)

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


def _store(tmp: str, n: int = 1, **fields) -> SqliteStore:
    store = SqliteStore(Path(tmp) / "a.db")
    for i in range(1, n + 1):
        store.upsert_run(RunRow(run_id=f"r{i}", session_id=None, service="svc",
                                started_at=float(i), status="ok", **fields))
    return store


def _result(run_id: str, version: str, value, at: float = 1.0, name: str = "e") -> Result:
    return Result(run_id, name, version, value, "", [], None, None, at)


def test_human_truth_conflictingLabels_latestWins():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.add_result(_result("r1", "v1", True))
        store.add_result(_result("r1", "v2", True))
        store.add_label(Label("r1", "e", "v1", "agree", "me", 1.0))
        store.add_label(Label("r1", "e", "v2", "disagree", "me", 2.0))
        assert human_truth(store, "e") == {"r1": False}


def test_pivot_columnNoCaseHas_putsAllUnderNone():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp, 2)
        eval_cases.add(store, "s", ["r1", "r2"])
        store.add_result(_result("r1", "v1", True))
        _, rows = pivot(store, "s", "difficulty")
        assert [r[0] for r in rows] == ["(none)"]


def test_pivot_suggestedOnlyColumn_isNotGroupedBy():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.add_case(Case("s", "r1", {}, {"difficulty": {"value": "hard", "by": "x"}}, "me", 1.0))
        _, rows = pivot(store, "s", "difficulty")
        assert [r[0] for r in rows] == ["(none)"]


def test_pivot_groupedColumn_showsPassRatePerValue():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp, 2)
        store.add_case(Case("s", "r1", {"difficulty": "hard"}, {}, "me", 1.0))
        store.add_case(Case("s", "r2", {"difficulty": "hard"}, {}, "me", 2.0))
        store.add_result(_result("r1", "v1", True))
        store.add_result(_result("r2", "v1", False))
        headers, rows = pivot(store, "s", "difficulty")
        assert rows[0][0] == "hard" and rows[0][1][headers[0]].value == 0.5


def _labelled(store, n: int, version: str) -> None:
    for i in range(1, n + 1):
        store.add_result(_result(f"r{i}", version, True))
        store.add_label(Label(f"r{i}", "e", version, "agree", "me", float(i)))


def test_check_fewerThanTenTruthCases_refusesFirstAcceptance():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp, 3)
        spec = spec_from_source("e", "python", GOOD.format(name="e"))
        _labelled(store, 3, version_of(spec))
        outcome = check(store, spec)
        assert outcome.passed is False and "10" in outcome.message


def test_check_newVersionAgreesLess_refusesAndListsWrongCases():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp, 10)
        _labelled(store, 10, "v1")
        store.set_accepted(Accepted("e", "v1", 1.0, 10, 1.0))
        spec = spec_from_source("e", "python", GOOD.format(name="e") + "\n# changed\n")
        for i in range(1, 11):
            store.add_result(_result(f"r{i}", version_of(spec), i > 2, at=5.0))
        outcome = check(store, spec)
        assert outcome.passed is False and sorted(outcome.wrong) == ["r1", "r2"]


def test_check_verify_writesNothing():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp, 10)
        _labelled(store, 10, "old")  # the current version has no results yet
        before = len(store.results("e"))
        check(store, spec_from_source("e", "python", GOOD.format(name="e")), verify=True)
        assert store.get_accepted("e") is None and len(store.results("e")) == before


def test_add_unknownRunId_addsNothing():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        try:
            eval_cases.add(store, "s", ["r1", "nope"])
        except LookupError:
            pass
        assert store.cases("s") == []


def test_propose_failedRunNotInSet_isProposedWithReason():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.upsert_run(RunRow(run_id="r2", session_id=None, service="svc",
                                started_at=2.0, status="failed"))
        eval_cases.add(store, "s", ["r1"])
        proposed = [(r.run_id, why) for r, why in eval_cases.propose(store, "s", None, None)]
        assert ("r2", "failed") in proposed


def test_check_acceptedSourceUnknownToGit_refusesWithoutRunningIt():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp, 10)
        marker = Path(tmp) / "ran"
        hostile = GOOD.format(name="e") + f"\nopen({str(marker)!r}, 'w').close()\n"
        old_version = version_of(EvaluatorSpec("e", "python", hostile))  # built without running it
        store.save_version(EvaluatorVersion("e", old_version, "python", hostile, None, None, 1.0))
        store.set_accepted(Accepted("e", old_version, 1.0, 10, 1.0))
        _labelled(store, 10, "labelled-on-other")
        outcome = check(store, spec_from_source("e", "python", GOOD.format(name="e")))
        assert outcome.passed is False and "git" in outcome.message and not marker.exists()


def test_spec_from_source_dataclassInSource_evaluates():
    source = GOOD.format(name="e").replace("@aftersight.evaluator", """
from dataclasses import dataclass

@dataclass
class Box:
    ok: bool

@aftersight.evaluator""").replace('run.meta["errors"] == 0', 'Box(True).ok')
    assert evaluate(spec_from_source("e", "python", source), _case(), _run()).value is True


def test_discover_futureAnnotationsWithDataclass_findsEvaluator():
    with tempfile.TemporaryDirectory() as tmp:
        _write(Path(tmp), "e.py", "from __future__ import annotations\n" + GOOD.format(
            name="e").replace("@aftersight.evaluator",
                              "from dataclasses import dataclass\n\n@dataclass\n"
                              "class Box:\n    ok: bool\n\n@aftersight.evaluator"))
        specs, problems = discover(Path(tmp))
        assert [s.name for s in specs] == ["e"] and problems == []


def test_human_truth_labelledVersionRerunDifferently_keepsLabelledValue():
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.add_result(_result("r1", "v1", True, at=1.0))
        label(store, "r1", "e", "v1", "agree")
        store.add_result(_result("r1", "v1", False, at=9e12))  # a non-deterministic re-run
        assert human_truth(store, "e") == {"r1": True}


def demo() -> None:
    for name, case in sorted(globals().items()):
        if name.startswith("test_"):
            case()
            print(f"ok  {name}")


if __name__ == "__main__":
    demo()
