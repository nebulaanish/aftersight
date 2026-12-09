"""Rows and the store contract. `Store` is a protocol because there are two
stores: SQLite (stdlib) and Postgres (optional extra)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Protocol

from aftersight.events.schemas import Event


@dataclass
class RunRow:
    run_id: str
    session_id: str | None
    service: str | None
    started_at: float
    ended_at: float | None = None
    status: str = "running"
    framework: str | None = None
    model: str | None = None
    task: str | None = None
    cost_usd: float = 0.0
    llm_calls: int = 0
    tool_calls: int = 0
    errors: int = 0
    dropped_events: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "RunRow":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


RUN_COLUMNS = tuple(f.name for f in fields(RunRow))


class Store(Protocol):
    def setup(self) -> None: ...
    def upsert_run(self, row: RunRow) -> None: ...
    def insert_events(self, events: list[Event]) -> None: ...
    def get_run(self, run_id: str) -> RunRow | None: ...
    def list_runs(self, *, status: str | None = None, since: float | None = None,
                  service: str | None = None, limit: int = 100) -> list[RunRow]: ...
    def read_events(self, run_id: str) -> list[Event]: ...
    def close(self) -> None: ...
