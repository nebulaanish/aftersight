"""`aftersight eval ...`: every eval action, so nothing needs the UI."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from aftersight import constants


def _err(message: str) -> int:
    print(f"aftersight: {message}", file=sys.stderr)
    return 2


def _evals_dir(args) -> Path:
    return Path(args.dir or os.environ.get(constants.ENV_EVALS_DIR) or constants.DEFAULT_EVALS_DIR)


def _specs(args, name: str | None = None):
    from aftersight.evals.evaluators import discover

    specs, problems = discover(_evals_dir(args))
    for problem in problems:
        print(f"aftersight: skipped {problem}", file=sys.stderr)
    if name is not None:
        specs = [s for s in specs if s.name == name]
    return specs


def _judge_for(args):
    """One judge per evaluator: --via/--model win, else the file's `via:`/`model:`.
    Judges are built once per backend and model."""
    from aftersight.evals.judge import get_judge

    made = {}

    def judge_for(spec):
        key = (args.via or spec.via, args.model or spec.model)
        if key not in made:
            made[key] = get_judge(*key)
        return made[key]
    return judge_for


def _show_value(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "pass" if value else "fail"
    return f"{value:g}"


def _with_store(handler):
    """Opens the database for a command, and turns every failure into exit 2."""
    def run(args) -> int:
        from aftersight.cli import _db_url
        from aftersight.db.setup import open_store
        from aftersight.evals.judge import JudgeError

        url = _db_url(args)
        if not url:
            return 2
        try:
            store = open_store(url)
        except Exception as exc:  # noqa: BLE001
            return _err(f"cannot reach the database: {exc}")
        try:
            return handler(args, store)
        except LookupError as exc:
            return _err(f"not found: {exc}")
        except (JudgeError, ValueError) as exc:
            return _err(str(exc))
        except Exception as exc:  # noqa: BLE001
            return _err(f"{exc}. If the tables are missing, run `aftersight db setup`")
        finally:
            store.close()
    return run


def cmd_add(args, store) -> int:
    from aftersight.evals.cases import add

    added = add(store, args.set, args.run_ids)
    print(f"added {len(added)} run(s) to {args.set}")
    return 0


def cmd_propose(args, store) -> int:
    from aftersight.evals.cases import propose

    proposals = propose(store, args.set, args.since, args.service)
    for run, why in proposals:
        print(f"{run.run_id}  {why:<18}  {(run.task or '')[:60]}")
    if not proposals:
        print("nothing to propose")
    return 0


def cmd_reject(args, store) -> int:
    from aftersight.evals.cases import reject

    reject(store, args.set, args.run_id)
    print(f"rejected {args.run_id} for {args.set}")
    return 0


def cmd_column(args, store) -> int:
    from aftersight.evals.cases import set_column

    key, sep, value = args.assignment.partition("=")
    if not sep or not key:
        return _err("write the column as key=value")
    set_column(store, args.set, args.run_id, key, value)
    print(f"{args.run_id}: {key} = {value}")
    return 0


def cmd_suggest(args, store) -> int:
    from aftersight.evals.cases import suggest
    from aftersight.evals.judge import get_judge

    values = [v.strip() for v in args.values.split(",")] if args.values else None
    count = suggest(store, args.set, args.column, get_judge(args.via, args.model),
                    values, args.redo)
    print(f"suggested {args.column} for {count} case(s); accept with `aftersight eval accept`")
    return 0


def cmd_accept(args, store) -> int:
    from aftersight.evals.cases import accept

    accept(store, args.set, args.run_id, args.column)
    print(f"{args.run_id}: accepted {args.column}")
    return 0


def cmd_run(args, store) -> int:
    from aftersight.evals.run import run_set

    specs = _specs(args, args.evaluator)
    if not specs:
        return _err(f"no evaluators found in {_evals_dir(args)}")
    judge_for = _judge_for(args)

    def show(result) -> None:
        verdict = f"error: {result.error}" if result.error else _show_value(result.value)
        print(f"{result.run_id}  {result.evaluator}@{result.version} {verdict} "
              f"{result.reason}".rstrip())

    results = run_set(store, args.set, specs, judge_for, on_result=show)
    errors = sum(r.error is not None for r in results)
    print(f"{len(results)} result(s), {errors} error(s)")
    return 0


def cmd_label(args, store) -> int:
    from aftersight.evals.guard import label

    version = args.version
    if version is None:
        mine = [r for r in store.results(args.evaluator) if r.run_id == args.run_id]
        if not mine:
            return _err(f"{args.evaluator} has no result for {args.run_id} yet")
        version = mine[-1].version
    label(store, args.run_id, args.evaluator, version, args.verdict)
    print(f"labelled {args.run_id} {args.evaluator}@{version}: {args.verdict}")
    return 0


def cmd_pivot(args, store) -> int:
    from aftersight.evals.pivot import format_pivot, pivot

    headers, rows = pivot(store, args.set, args.by)
    boolean = {h for h in headers
               if all(isinstance(r.value, bool) for r in store.results(h.split("@")[0])
                      if r.version == h.split("@")[1] and r.value is not None)}
    print(format_pivot(headers, rows, args.by, boolean))
    return 0


def cmd_check(args, store) -> int:
    from aftersight.evals.guard import check

    specs = _specs(args, args.evaluator)
    if not specs:
        return _err(f"no evaluator named {args.evaluator} in {_evals_dir(args)}")
    judge = _judge_for(args)(specs[0]) if specs[0].kind == "judge" else None
    outcome = check(store, specs[0], judge, verify=args.verify)
    print(outcome.message)
    for run_id in outcome.wrong:
        print(f"  wrong on {run_id}")
    return 0 if outcome.passed else 1


def cmd_show(args, store) -> int:
    from aftersight.evals.pivot import latest

    cases = store.cases(args.set)
    if args.run_id:
        cases = [c for c in cases if c.run_id == args.run_id]
        if not cases:
            return _err(f"{args.run_id} is not in set {args.set}")
    results = latest(store.results())
    for case in cases:
        run = store.get_run(case.run_id)
        print(f"{case.run_id}  {run.status if run else '?'}  {(run.task or '') if run else ''}")
        for key, value in case.columns.items():
            print(f"  {key} = {value}")
        for key, item in case.suggested.items():
            print(f"  {key} ~ {item['value']}  (suggested by {item['by']}, not accepted)")
        for (run_id, name, version), result in results.items():
            if run_id == case.run_id:
                verdict = f"error: {result.error}" if result.error else _show_value(result.value)
                evidence = " ".join(f"#{s:04d}" for s in result.evidence)
                print(f"  {name}@{version}: {verdict}  {result.reason}  {evidence}".rstrip())
    if not cases:
        print(f"set {args.set} is empty; add runs with `aftersight eval add {args.set} <run_id>`")
    return 0


def register(sub) -> None:
    from aftersight.cli import _since

    evals = sub.add_parser("eval", help="eval sets, evaluators, labels and the drift check")
    commands = evals.add_subparsers(dest="eval_cmd", required=True)

    def command(name: str, handler, help_text: str):
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("--db", help=f"database URL (default ${constants.ENV_DB})")
        parser.set_defaults(func=_with_store(handler))
        return parser

    def judged(parser):
        parser.add_argument("--via", choices=["claude", "codex", "api"], help="judge backend")
        parser.add_argument("--model", help="judge model")
        return parser

    def evaluators_dir(parser):
        parser.add_argument("--dir", help=f"evaluators directory (default ${constants.ENV_EVALS_DIR} "
                                          f"or {constants.DEFAULT_EVALS_DIR}/)")
        return parser

    p = command("add", cmd_add, "add production runs to a set")
    p.add_argument("set")
    p.add_argument("run_ids", nargs="+")

    p = command("propose", cmd_propose, "suggest runs worth adding to a set")
    p.add_argument("set")
    p.add_argument("--since", type=_since, default=_since("7d"), help="how far back (default 7d)")
    p.add_argument("--service")

    p = command("reject", cmd_reject, "never propose this run for the set again")
    p.add_argument("set")
    p.add_argument("run_id")

    p = command("column", cmd_column, "set a column value on a case")
    p.add_argument("set")
    p.add_argument("run_id")
    p.add_argument("assignment", metavar="key=value")

    p = judged(command("suggest", cmd_suggest, "ask a model to suggest a column value per case"))
    p.add_argument("set")
    p.add_argument("column")
    p.add_argument("--values", help="comma-separated allowed values")
    p.add_argument("--redo", action="store_true", help="also cases that already have one")

    p = command("accept", cmd_accept, "accept a suggested column value")
    p.add_argument("set")
    p.add_argument("run_id")
    p.add_argument("column")

    p = evaluators_dir(judged(command("run", cmd_run, "run evaluators over a set")))
    p.add_argument("set")
    p.add_argument("--evaluator", help="only this evaluator")

    p = command("label", cmd_label, "agree or disagree with a verdict")
    p.add_argument("run_id")
    p.add_argument("evaluator")
    p.add_argument("verdict", choices=["agree", "disagree"])
    p.add_argument("--version", help="default: the newest result's version")

    p = command("pivot", cmd_pivot, "group a set by a column and aggregate each evaluator")
    p.add_argument("set")
    p.add_argument("--by", required=True)

    p = evaluators_dir(judged(command("check", cmd_check,
                                      "refuse an evaluator that agrees with people less")))
    p.add_argument("evaluator")
    p.add_argument("--verify", action="store_true", help="compare only, accept nothing")

    p = command("show", cmd_show, "a set's cases, columns and results, as text")
    p.add_argument("set")
    p.add_argument("run_id", nargs="?")
