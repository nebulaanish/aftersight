"""Eval cases: production runs a person chose, with columns to pivot on.

A model may suggest a column value, but only a person puts it into
`columns`; until then it waits in `suggested`.
"""

from __future__ import annotations

import getpass
import os
import re
import subprocess
import time

from aftersight import constants
from aftersight.db.schemas import RunRow, Store
from aftersight.evals.schemas import Case


def author() -> str:
    name = os.environ.get(constants.ENV_AUTHOR)
    if name:
        return name
    try:
        out = subprocess.run(["git", "config", "user.name"], capture_output=True,
                             text=True, timeout=2)
        if out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return getpass.getuser()


def add(store: Store, set_name: str, run_ids: list[str]) -> list[str]:
    """Adds runs to a set. Every id is checked first, so a typo adds nothing."""
    for run_id in run_ids:
        if store.get_run(run_id) is None:
            raise LookupError(run_id)
    by, now = author(), time.time()
    for run_id in run_ids:
        store.add_case(Case(set_name, run_id, {}, {}, by, now))
    return run_ids


def _case(store: Store, set_name: str, run_id: str) -> Case:
    for case in store.cases(set_name):
        if case.run_id == run_id:
            return case
    raise LookupError(f"{run_id} is not in set {set_name}")


def set_column(store: Store, set_name: str, run_id: str, key: str, value) -> None:
    case = _case(store, set_name, run_id)
    case.columns[key] = value
    case.suggested.pop(key, None)
    store.update_case(case)


def accept(store: Store, set_name: str, run_id: str, key: str) -> None:
    case = _case(store, set_name, run_id)
    if key not in case.suggested:
        raise LookupError(f"no suggested {key} on {run_id}")
    case.columns[key] = case.suggested.pop(key)["value"]
    store.update_case(case)


def reject(store: Store, set_name: str, run_id: str) -> None:
    store.reject_case(set_name, run_id)


def _norm(task: str | None) -> str:
    return re.sub(r"\W+", " ", (task or "").lower()).strip()


def _p95(values: list[float]) -> float | None:
    # ponytail: nearest-rank p95 over the fetched window; needs 20 runs to mean anything
    values = sorted(v for v in values if v is not None)
    return values[int(len(values) * 0.95)] if len(values) >= 20 else None


def propose(store: Store, set_name: str, since: float | None, service: str | None,
            limit: int = 50) -> list[tuple[RunRow, str]]:
    """Runs worth adding, each with why. No model: the run rows already say it."""
    members = {c.run_id for c in store.cases(set_name)}
    skip = members | store.rejected(set_name)
    covered = {_norm(r.task) for r in (store.get_run(m) for m in members) if r and r.task}
    runs = store.list_runs(since=since, service=service, limit=500)
    cost_p95 = _p95([r.cost_usd for r in runs])
    dur_p95 = _p95([r.ended_at - r.started_at for r in runs if r.ended_at])
    proposals = []
    for run in runs:
        if run.run_id in skip:
            continue
        duration = run.ended_at - run.started_at if run.ended_at else None
        reason = ("failed" if run.status == "failed"
                  else "errors" if run.errors
                  else "cost above p95" if cost_p95 is not None and run.cost_usd > cost_p95
                  else "duration above p95" if dur_p95 is not None and duration and duration > dur_p95
                  else "new task" if run.task and _norm(run.task) not in covered
                  else None)
        if reason:
            proposals.append((run, reason))
            covered.add(_norm(run.task))
        if len(proposals) >= limit:
            break
    return proposals


def suggest(store: Store, set_name: str, column: str, judge,
            values: list[str] | None = None, redo: bool = False) -> int:
    """Asks the judge for a value per case; stored as a suggestion only."""
    from aftersight.evals.judge import first_json
    from aftersight.writers import analytics, outline

    count = 0
    for case in store.cases(set_name):
        if not redo and (column in case.columns or column in case.suggested):
            continue
        events = store.read_events(case.run_id)
        row = store.get_run(case.run_id)
        choices = f" Choose one of: {', '.join(values)}." if values else " Use a short value."
        prompt = "\n\n".join(filter(None, [
            f"Give this recorded agent run a value for the column \"{column}\".{choices}",
            f"The agent's task: {row.task}" if row and row.task else None,
            outline.render(events, analytics.summarise(events)) if events else None,
            'Answer with only JSON: {"value": "..."}',
        ]))
        value = str(first_json(judge.ask(prompt), "value")["value"]).strip()
        if values and value not in values:
            continue  # off-list answers are not worth a person's review
        case.suggested[column] = {"value": value, "by": f"{judge.via}:{judge.model}"}
        store.update_case(case)
        count += 1
    return count
