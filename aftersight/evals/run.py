"""Running evaluators over a set's cases."""

from __future__ import annotations

import time

from aftersight.db.schemas import Store
from aftersight.evals.evaluators import evaluate, version_of
from aftersight.evals.schemas import EvaluatorSpec, EvaluatorVersion, Result, RunView


def load_run(store: Store, run_id: str) -> RunView:
    row = store.get_run(run_id)
    return RunView(events=store.read_events(run_id), meta=row.to_dict() if row else {})


def save_version(store: Store, spec: EvaluatorSpec, judge=None) -> str:
    """Stores the evaluator's source under its version, the first time it runs."""
    via, model = (judge.via, judge.model) if spec.kind == "judge" and judge else (None, None)
    version = version_of(spec, via, model)
    store.save_version(EvaluatorVersion(spec.name, version, spec.kind, spec.source,
                                        via, model, time.time()))
    return version


def run_set(store: Store, set_name: str, specs: list[EvaluatorSpec],
            judge_for=None, on_result=None) -> list[Result]:
    """`judge_for(spec)` gives the judge for each judge evaluator, so files that
    name different backends each get their own."""
    results = []
    for spec in specs:
        judge = judge_for(spec) if judge_for and spec.kind == "judge" else None
        save_version(store, spec, judge)
        for case in store.cases(set_name):
            result = evaluate(spec, case, load_run(store, case.run_id), judge)
            store.add_result(result)
            results.append(result)
            if on_result:
                on_result(result)
    return results
