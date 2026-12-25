"""The drift guard: an evaluator change must agree with people at least as
well as the version already accepted, on the same human labels."""

from __future__ import annotations

import subprocess
import time

from aftersight import constants
from aftersight.db.schemas import Store
from aftersight.evals.cases import author
from aftersight.evals.evaluators import evaluate, spec_from_source, version_of
from aftersight.evals.pivot import latest
from aftersight.evals.run import load_run, save_version
from aftersight.evals.schemas import Accepted, Case, CheckResult, EvaluatorSpec, Label


def label(store: Store, run_id: str, evaluator: str, version: str, verdict: str) -> None:
    """Records the verdict labelled with the label, so a later re-run of the same
    version (judges are not deterministic) cannot change the human truth."""
    if verdict not in ("agree", "disagree"):
        raise ValueError("a label is agree or disagree")
    result = latest(store.results(evaluator)).get((run_id, evaluator, version))
    if result is None:
        raise LookupError(f"{evaluator}@{version} has no result for {run_id}")
    store.add_label(Label(run_id, evaluator, version, verdict, author(), time.time(),
                          value=result.value if isinstance(result.value, bool) else None))


def human_truth(store: Store, evaluator: str) -> dict[str, bool]:
    """Per run, the latest label turned into pass/fail: agree keeps the labelled
    result's value, disagree flips it. Whichever version or author it was on."""
    results = latest(store.results(evaluator))
    truth: dict[str, bool] = {}
    for item in store.labels(evaluator):
        value = item.value
        if value is None:  # labelled before values were recorded on labels
            result = results.get((item.run_id, evaluator, item.version))
            value = result.value if result is not None else None
        if not isinstance(value, bool):
            continue
        truth[item.run_id] = value if item.verdict == "agree" else not value
    return truth


def agreement(store: Store, evaluator: str, version: str) -> tuple[float | None, int]:
    truth = human_truth(store, evaluator)
    results = latest(store.results(evaluator))
    matched = [results[(rid, evaluator, version)].value == expected
               for rid, expected in truth.items() if (rid, evaluator, version) in results]
    return (sum(matched) / len(matched) if matched else None), len(matched)


def _missing(store: Store, name: str, version: str, truth: dict[str, bool]) -> list[str]:
    results = latest(store.results(name))
    return [rid for rid in truth if (rid, name, version) not in results]


def _score(store: Store, make_spec, name: str, version: str, truth: dict[str, bool],
           judge, verify: bool) -> tuple[float, list[str]]:
    """Share of truth cases this version gets right. Missing results are produced
    by running it (`make_spec` is only called then), and stored unless verifying.
    An evaluator error counts as wrong."""
    results = latest(store.results(name))
    spec, wrong = None, []
    for run_id, expected in truth.items():
        result = results.get((run_id, name, version))
        if result is None:
            spec = spec or make_spec()
            result = evaluate(spec, Case("", run_id, {}, {}, "", 0.0),
                              load_run(store, run_id), judge)
            result.version = version
            if not verify:
                store.add_result(result)
        if result.value != expected:
            wrong.append(run_id)
    return 1 - len(wrong) / len(truth), wrong


def _known_to_git(source: str) -> bool:
    """Whether this exact text is a file in some commit of the local repo. Stored
    Python source comes from a shared database, so anyone who can write to it
    could otherwise run code on every machine that runs `eval check`."""
    try:
        sha = subprocess.run(["git", "hash-object", "--stdin"], input=source,
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return bool(sha) and subprocess.run(["git", "cat-file", "-e", sha],
                                            capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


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
    current_score, wrong = _score(store, lambda: spec, spec.name, current, truth, judge, verify)
    accepted_score = None
    if accepted is not None and accepted.version != current:
        stored = store.get_version(spec.name, accepted.version)
        refuse = None
        if stored is None:
            refuse = f"accepted version {accepted.version} is not stored"
        elif version_of(EvaluatorSpec(spec.name, stored.kind, stored.source),
                        stored.via, stored.model) != accepted.version:
            refuse = f"stored source of {accepted.version} does not match its version"
        elif stored.kind == "python" and _missing(store, spec.name, accepted.version, truth) \
                and not _known_to_git(stored.source):
            refuse = (f"{spec.name}@{accepted.version} needs re-running, but its source is not in "
                      "this git repo, so it will not be run: check out a commit that has it and "
                      "run `aftersight eval run` there")
        if refuse:
            return CheckResult(False, refuse, current, accepted.version, current_score,
                               None, len(truth), wrong)
        old_judge = judge
        if stored.kind == "judge" and _missing(store, spec.name, accepted.version, truth):
            from aftersight.evals.judge import get_judge
            old_judge = get_judge(stored.via, stored.model)
        accepted_score, _ = _score(
            store, lambda: spec_from_source(spec.name, stored.kind, stored.source),
            spec.name, accepted.version, truth, old_judge, verify)
    passed = accepted_score is None or current_score >= accepted_score
    if passed and not verify:
        store.set_accepted(Accepted(spec.name, current, current_score, len(truth), time.time()))
    against = "" if accepted_score is None else f" vs {accepted_score:.0%} for {accepted.version}"
    verb = ("accepted" if not verify else "would be accepted") if passed else "refused"
    return CheckResult(passed, f"{spec.name}@{current} {verb}: {current_score:.0%} agreement "
                       f"on {len(truth)} labelled cases{against}", current,
                       accepted.version if accepted else None, current_score, accepted_score,
                       len(truth), wrong)
