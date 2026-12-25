"""Group a set's cases by one person-set column and aggregate each evaluator."""

from __future__ import annotations

from aftersight.db.schemas import Store
from aftersight.evals.schemas import Cell, Result

NONE = "(none)"


def latest(results: list[Result]) -> dict[tuple[str, str, str], Result]:
    """The newest result per (run, evaluator, version). `results` is time-ordered."""
    return {(r.run_id, r.evaluator, r.version): r for r in results}


def pivot(store: Store, set_name: str, by: str) -> tuple[list[str], list[tuple[str, dict[str, Cell]]]]:
    """Headers are `name@version`, the version of each evaluator's newest result,
    so a column left stale by an edit says so instead of going empty."""
    cases = store.cases(set_name)
    members = {c.run_id for c in cases}
    results = [r for r in store.results() if r.run_id in members]
    newest: dict[str, str] = {}
    for r in results:
        newest[r.evaluator] = r.version
    by_key = latest(results)
    headers = [f"{name}@{version}" for name, version in sorted(newest.items())]

    groups: dict[str, list[str]] = {}
    for case in cases:
        groups.setdefault(str(case.columns.get(by, NONE)), []).append(case.run_id)
    rows = []
    for value in sorted(groups, key=lambda v: (v == NONE, v)):
        cells = {}
        for header in headers:
            name, version = header.split("@")
            values = [by_key[(rid, name, version)].value for rid in groups[value]
                      if (rid, name, version) in by_key
                      and by_key[(rid, name, version)].value is not None]
            cells[header] = Cell(sum(float(v) for v in values) / len(values) if values else None,
                                 len(values))
        rows.append((value, cells))
    return headers, rows


def format_pivot(headers: list[str], rows: list[tuple[str, dict[str, Cell]]],
                 by: str, boolean: set[str]) -> str:
    """Pass rates as percentages for pass/fail evaluators, means otherwise."""
    def show(header: str, cell: Cell) -> str:
        if cell.value is None:
            return "-"
        number = f"{cell.value:.0%}" if header in boolean else f"{cell.value:.2f}"
        return f"{number} ({cell.n})"

    table = [[by] + headers] + [[value] + [show(h, cells[h]) for h in headers]
                                for value, cells in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(table[0]))]
    return "\n".join("  ".join(cell.ljust(w) if i == 0 else cell.rjust(w)
                               for i, (cell, w) in enumerate(zip(row, widths))).rstrip()
                     for row in table)
