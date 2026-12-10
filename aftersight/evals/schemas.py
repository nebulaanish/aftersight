"""Eval data shapes: cases, evaluator versions, results, labels, acceptance."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from aftersight.events.schemas import Event


@dataclass
class Case:
    set_name: str
    run_id: str
    columns: dict  # only values a person set or accepted
    suggested: dict  # column -> {"value": ..., "by": "via:model"}, until accepted
    added_by: str
    added_at: float


@dataclass
class EvaluatorVersion:
    name: str
    version: str
    kind: str  # "python" or "judge"
    source: str
    via: str | None
    model: str | None
    created_at: float


@dataclass
class Result:
    run_id: str
    evaluator: str
    version: str
    value: bool | float | None  # None when the evaluator failed; see error
    reason: str
    evidence: list[int]
    error: str | None
    cut_at_seq: int | None
    created_at: float


@dataclass
class Label:
    run_id: str
    evaluator: str
    version: str
    verdict: str  # "agree" or "disagree"
    author: str
    created_at: float
    value: bool | None = None  # the verdict labelled, so a later re-run cannot move it


@dataclass
class Accepted:
    evaluator: str
    version: str
    agreement: float
    n: int
    accepted_at: float


@dataclass
class Cell:
    """One pivot cell: pass rate or mean, over n results."""

    value: float | None
    n: int


@dataclass
class CheckResult:
    passed: bool
    message: str
    current: str
    accepted: str | None
    current_score: float | None
    accepted_score: float | None
    n: int
    wrong: list[str] = field(default_factory=list)


@dataclass
class Score:
    """What a Python evaluator returns."""

    value: bool | float
    reason: str = ""
    evidence: list[int] = field(default_factory=list)


@dataclass
class EvaluatorSpec:
    name: str
    kind: str  # "python" or "judge"
    source: str
    path: Path | None = None
    fn: Callable | None = None
    instruction: str | None = None
    via: str | None = None
    model: str | None = None


@dataclass
class RunView:
    """What an evaluator sees of a run."""

    events: list[Event]
    meta: dict

    @property
    def transcript(self) -> str:
        """The run as `agent.logs` shows it, rendered from its events."""
        from aftersight.writers.transcript import format_event

        lines, previous = [], None
        for event in self.events:
            text = format_event(event, 0.0 if previous is None else event.ts - previous)
            previous = event.ts
            lines.append(text + ("\n" if "\n" in text else ""))
        return "\n".join(lines)
