"""Observability infrastructure for self-improving agents.

    import aftersight
    aftersight.start()

Or, with no code change at all:

    aftersight run python my_agent.py
"""

from aftersight.evals.evaluators import evaluator
from aftersight.evals.schemas import Score
from aftersight.run.api import (
    artifact_dir,
    current,
    log,
    span,
    start,
    trace,
)

__all__ = ["start", "span", "trace", "log", "current", "artifact_dir", "evaluator", "Score"]
__version__ = "0.1.2"
