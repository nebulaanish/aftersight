"""Evaluators: Python functions marked `@aftersight.evaluator`, or judge
prompts in `.md` files. Found in the evals directory, versioned by content,
and stored by version so an old one can be re-run by the drift check.
"""

from __future__ import annotations

import hashlib
import sys
import importlib.util
import time
import types
from pathlib import Path

from aftersight.evals.schemas import Case, EvaluatorSpec, Result, RunView, Score

_MARK = "_aftersight_evaluator"


def evaluator(fn=None, *, name: str | None = None):
    """Marks `fn(case, run) -> Score` as an evaluator. Bare or with `name=`."""
    def mark(f):
        setattr(f, _MARK, name or f.__name__)
        return f
    return mark(fn) if fn is not None else mark


def _python_specs(module: types.ModuleType, source: str, path: Path | None) -> list[EvaluatorSpec]:
    return [EvaluatorSpec(name=getattr(value, _MARK), kind="python", source=source,
                          path=path, fn=value)
            for value in vars(module).values() if callable(value) and hasattr(value, _MARK)]


def parse_judge(text: str) -> tuple[dict, str]:
    """`---`-fenced `key: value` frontmatter, then the instruction."""
    meta, body = {}, text
    if text.startswith("---"):
        head, _, body = text[3:].partition("\n---")
        for line in head.strip().splitlines():
            key, _, value = line.partition(":")
            if key.strip():
                meta[key.strip()] = value.strip()
    return meta, body.strip()


def _judge_spec(source: str, path: Path | None, fallback: str) -> EvaluatorSpec:
    meta, body = parse_judge(source)
    return EvaluatorSpec(name=meta.get("name") or fallback, kind="judge", source=source,
                         path=path, instruction=body, via=meta.get("via") or None,
                         model=meta.get("model") or None)


def discover(directory: Path) -> tuple[list[EvaluatorSpec], list[str]]:
    """Every evaluator in `directory`, plus the problems found, never raising."""
    specs, problems = [], []
    for path in sorted(Path(directory).glob("*")):
        try:
            if path.suffix == ".md":
                specs.append(_judge_spec(path.read_text(), path, path.stem))
            elif path.suffix == ".py":
                digest = hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:8]
                loader = importlib.util.spec_from_file_location(
                    f"aftersight_evals_{path.stem}_{digest}", path)
                module = importlib.util.module_from_spec(loader)
                sys.modules[loader.name] = module  # dataclasses look their module up here
                loader.loader.exec_module(module)
                found = _python_specs(module, path.read_text(), path)
                if not found:
                    problems.append(f"{path.name}: no @aftersight.evaluator function")
                specs.extend(found)
        except Exception as exc:  # noqa: BLE001 (one broken file must not hide the rest)
            problems.append(f"{path.name}: {type(exc).__name__}: {exc}")
    return specs, problems


def spec_from_source(name: str, kind: str, source: str) -> EvaluatorSpec:
    """Rebuilds a stored version, so the drift check can re-run it."""
    if kind == "judge":
        return _judge_spec(source, None, name)
    module = types.ModuleType(f"aftersight_evals_stored_{name}")
    sys.modules[module.__name__] = module  # dataclasses look their module up here
    # dont_inherit: this file's `from __future__ import annotations` must not leak in.
    exec(compile(source, f"<stored evaluator {name}>", "exec", dont_inherit=True),  # noqa: S102
         module.__dict__)
    for spec in _python_specs(module, source, None):
        if spec.name == name:
            return spec
    raise LookupError(f"stored source has no evaluator named {name}")


def version_of(spec: EvaluatorSpec, via: str | None = None, model: str | None = None) -> str:
    text = spec.source if spec.kind == "python" else f"{spec.source}\n{via}:{model}"
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def evaluate(spec: EvaluatorSpec, case: Case, run: RunView, judge=None) -> Result:
    """One result, never raising: a failing evaluator becomes `Result.error`."""
    via, model = (judge.via, judge.model) if spec.kind == "judge" and judge else (None, None)
    result = Result(run_id=case.run_id, evaluator=spec.name,
                    version=version_of(spec, via, model), value=None, reason="",
                    evidence=[], error=None, cut_at_seq=None, created_at=time.time())
    try:
        if spec.kind == "python":
            score = spec.fn(case, run)
            if not isinstance(score, Score):
                score = Score(score)
            result.value, result.reason, result.evidence = score.value, score.reason, list(score.evidence)
        else:
            from aftersight.evals.judge import JudgeError, verdict

            if judge is None:
                raise JudgeError(f"{spec.name} is a judge evaluator and needs a judge")
            task = run.meta.get("task")
            (result.value, result.reason, result.evidence,
             result.cut_at_seq) = verdict(judge, spec.instruction or "", task, run)
    except Exception as exc:  # noqa: BLE001
        result.error = f"{type(exc).__name__}: {exc}"
    return result
