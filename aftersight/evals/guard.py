"""The drift guard: an evaluator change must agree with people at least as
well as the version already accepted, on the same human labels."""

from __future__ import annotations

import time

from aftersight import constants
from aftersight.db.schemas import Store
from aftersight.evals.cases import author
from aftersight.evals.evaluators import evaluate, spec_from_source, version_of
from aftersight.evals.pivot import latest
from aftersight.evals.run import load_run, save_version
from aftersight.evals.schemas import Accepted, Case, CheckResult, EvaluatorSpec, Label


def label(store: Store, run_id: str, evaluator: str, version: str, verdict: str) -> None:
    if verdict not in ("agree", "disagree"):
        raise ValueError("a label is agree or disagree")
    store.add_label(Label(run_id, evaluator, version, verdict, author(), time.time()))


def human_truth(store: Store, evaluator: str) -> dict[str, bool]:
    """Per run, the latest label turned into pass/fail: agree keeps the labelled
    result's value, disagree flips it. Whichever version or author it was on."""
    results = latest(store.results(evaluator))
    truth: dict[str, bool] = {}
    for item in store.labels(evaluator):
        result = results.get((item.run_id, evaluator, item.version))
        if result is None or not isinstance(result.value, bool):
            continue
        truth[item.run_id] = result.value if item.verdict == "agree" else not result.value
    return truth


def agreement(store: Store, evaluator: str, version: str) -> tuple[float | None, int]:
    truth = human_truth(store, evaluator)
    results = latest(store.results(evaluator))
    matched = [results[(rid, evaluator, version)].value == expected
               for rid, expected in truth.items() if (rid, evaluator, version) in results]
    return (sum(matched) / len(matched) if matched else None), len(matched)


def _score(store: Store, spec: EvaluatorSpec, version: str, truth: dict[str, bool],
           judge) -> tuple[float, list[str]]:
    """Share of truth cases this version gets right, producing missing results
    by running it. An evaluator error counts as wrong."""
    results = latest(store.results(spec.name))
    wrong = []
    for run_id, expected in truth.items():
        result = results.get((run_id, spec.name, version))
        if result is None:
            result = evaluate(spec, Case("", run_id, {}, {}, "", 0.0),
                              load_run(store, run_id), judge)
            result.version = version
            store.add_result(result)
        if result.value != expected:
            wrong.append(run_id)
    return 1 - len(wrong) / len(truth), wrong


def check(store: Store, spec: EvaluatorSpec, judge=None, verify: bool = False) -> CheckResult:
    if any(r.value is not None and not isinstance(r.value, bool)
           for r in store.results(spec.name)):
        return CheckResult(False, "check needs a pass/fail evaluator", "", None, None, None, 0)
    via, model = (judge.via, judge.model) if spec.kind == "judge" and judge else (None, None)
    current = version_of(spec, via, model)
    if not verify:
        save_version(store, spec, judge)
    truth = human_truth(store, spec.name)
    accepted = store.get_accepted(spec.name)
    if not truth or (accepted is None and len(truth) < constants.EVAL_MIN_TRUTH):
        return CheckResult(False, f"needs at least {constants.EVAL_MIN_TRUTH} labelled cases "
                           f"before accepting a first version, has {len(truth)}",
                           current, None, None, None, len(truth))
    current_score, wrong = _score(store, spec, current, truth, judge)
    accepted_score = None
    if accepted is not None and accepted.version != current:
        stored = store.get_version(spec.name, accepted.version)
        if stored is None:
            return CheckResult(False, f"accepted version {accepted.version} is not stored",
                               current, accepted.version, current_score, None, len(truth), wrong)
        old_judge = judge
        if stored.kind == "judge":
            from aftersight.evals.judge import get_judge
            old_judge = get_judge(stored.via, stored.model if stored.model != "default" else None)
        accepted_score, _ = _score(store, spec_from_source(spec.name, stored.kind, stored.source),
                                   accepted.version, truth, old_judge)
    passed = accepted_score is None or current_score >= accepted_score
    if passed and not verify:
        store.set_accepted(Accepted(spec.name, current, current_score, len(truth), time.time()))
    against = "" if accepted_score is None else f" vs {accepted_score:.0%} for {accepted.version}"
    verb = ("accepted" if not verify else "would be accepted") if passed else "refused"
    return CheckResult(passed, f"{spec.name}@{current} {verb}: {current_score:.0%} agreement "
                       f"on {len(truth)} labelled cases{against}", current,
                       accepted.version if accepted else None, current_score, accepted_score,
                       len(truth), wrong)
