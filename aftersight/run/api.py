"""The public surface. Three things to learn, and only the first is required.

    aftersight.start()                       # capture everything
    with aftersight.span("web_search", kind="tool") as s: ...
    aftersight.log("cache miss", key=key)
"""

from __future__ import annotations

import atexit
import contextvars
import functools
import inspect
import sys
import time
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from aftersight import config as config_module
from aftersight.constants import EventType
from aftersight.run.run import Run
from aftersight.utils import log_error

_run: contextvars.ContextVar["Run | None"] = contextvars.ContextVar(
    "aftersight_run", default=None)
_parent: contextvars.ContextVar["int | None"] = contextvars.ContextVar(
    "aftersight_parent", default=None)

# Weak, so a server starting a run per request does not keep every one alive.
_open_runs: "weakref.WeakSet[Run]" = weakref.WeakSet()
_hooked = False


def resolve() -> "Run | None":
    """The run something belongs to: the one current in this context, else the
    only run open in the process. With several open and none current (a pool
    thread in a server) there is no right answer, so None: drop, never guess."""
    run = _run.get()
    if run is not None and not run.finalized:
        return run
    open_runs = [r for r in list(_open_runs) if not r.finalized]
    return open_runs[0] if len(open_runs) == 1 else None


class _Disabled:
    """What `start()` returns when AFTERSIGHT=0. Nothing is created on disk."""

    finalized = True
    artifacts = Path(".")
    dir = Path(".")

    def finalize(self, status: str | None = None) -> dict:
        return {}

    def __enter__(self) -> "_Disabled":
        return self

    def __exit__(self, *exc) -> bool:
        return False


def current() -> Run | None:
    return _run.get()


def start(session_id: str | None = None, *, tags: tuple[str, ...] = (), **kwargs: Any):
    """Begin recording. Safe to call twice, the second call returns the first run.

    Use it bare for a process-scoped run finalised at exit, or as a context
    manager to scope it yourself. Config fields (`root`, `keep_runs`, `quiet`, …)
    and free-form metadata (`framework`, `model`, `task`, …) both go here.
    """
    active = _run.get()
    if active is not None and not active.finalized:
        return active

    known = set(config_module.Config.__dataclass_fields__)
    cfg = config_module.load(**{k: v for k, v in kwargs.items() if k in known})
    if not cfg.enabled:
        return _Disabled()

    meta = {k: v for k, v in kwargs.items() if k not in known}
    try:
        run = Run(cfg, session_id=session_id, tags=tags, **meta)
    except Exception as exc:  # noqa: BLE001 (a broken run folder must not stop the agent)
        log_error(f"could not start telemetry: {exc}")
        return _Disabled()

    _run.set(run)
    _open_runs.add(run)
    _install(run, cfg)
    _hook_process()
    return run


def _install(run: Run, cfg) -> None:
    if cfg.capture_otel:
        from aftersight.integrations import otel
        otel.setup_tracing(run)
    if cfg.capture_logging:
        from aftersight.integrations import stdlog
        stdlog.setup_logging(run, cfg.log_level)


def _finalize_open() -> None:
    """At exit: end every open run, then flush the database writers, in that
    order, so the end rows are written before the process goes."""
    for run in list(_open_runs):
        run.finalize()
    from aftersight.db.writer import flush_all
    flush_all()


def _hook_process() -> None:
    """Once per process, not once per run: per-request runs would otherwise
    stack atexit entries and excepthook wrappers without bound."""
    global _hooked
    if _hooked:
        return
    _hooked = True
    atexit.register(_finalize_open)
    previous = sys.excepthook

    def hook(exc_type, exc, tb):
        # The unhandled exception is the failure most worth having in the trace.
        run = resolve()
        if run is not None and not getattr(exc, "_aftersight_logged", False):
            run.sink.emit(EventType.ERROR, exc_type.__name__, status="error",
                          error_type=exc_type.__name__, error=str(exc))
        previous(exc_type, exc, tb)

    sys.excepthook = hook


@contextmanager
def span(name: str, kind: str = "agent", **fields: Any):
    """A step worth seeing in the transcript. `kind` is "agent" or "tool"."""
    run = resolve()
    if run is None and any(not r.finalized for r in list(_open_runs)):
        yield _NullSpan()  # several runs open, none of them ours to guess
        return
    if run is None:
        run = start()
        if isinstance(run, _Disabled):
            yield _NullSpan()
            return
    tool = kind == "tool"
    opened = run.sink.emit(EventType.TOOL_CALL if tool else EventType.AGENT_START,
                           name, parent_seq=_parent.get(), **fields)
    handle = _Span(run, opened.seq, name, tool)
    token = _parent.set(opened.seq)
    began = time.time()
    try:
        yield handle
    except Exception as exc:
        exc._aftersight_logged = True  # the excepthook must not log it again
        run.sink.emit(EventType.TOOL_ERROR if tool else EventType.ERROR, name,
                      parent_seq=opened.seq, status="error",
                      dur_ms=int((time.time() - began) * 1000),
                      error_type=type(exc).__name__, error=str(exc))
        if not tool:
            run.sink.emit(EventType.AGENT_END, name, parent_seq=_parent.get(),
                          status="error", dur_ms=int((time.time() - began) * 1000))
        raise
    else:
        run.sink.emit(EventType.TOOL_RESULT if tool else EventType.AGENT_END, name,
                      parent_seq=opened.seq if tool else None, status="ok",
                      dur_ms=int((time.time() - began) * 1000), **handle.fields)
    finally:
        _parent.reset(token)


class _Span:
    def __init__(self, run: Run, seq: int, name: str, tool: bool):
        self.run, self.seq, self.name, self.tool = run, seq, name, tool
        self.fields: dict[str, Any] = {}

    def set(self, **fields: Any) -> None:
        self.fields.update(fields)

    @property
    def output(self) -> Any:
        return self.fields.get("text")

    @output.setter
    def output(self, value: Any) -> None:
        self.fields["text"] = value if isinstance(value, str) else repr(value)


class _NullSpan(_Span):
    def __init__(self):
        self.fields = {}

    def set(self, **fields: Any) -> None:
        pass


def trace(func=None, *, kind: str = "tool", name: str | None = None):
    """Decorator form. Works on sync and async functions.

        @aftersight.trace
        def web_search(query): ...
    """
    def wrap(fn):
        label = name or fn.__name__
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def awrapper(*args, **kwargs):
                with span(label, kind=kind, args=_args(fn, args, kwargs)) as handle:
                    result = await fn(*args, **kwargs)
                    handle.output = result
                    return result
            return awrapper

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with span(label, kind=kind, args=_args(fn, args, kwargs)) as handle:
                result = fn(*args, **kwargs)
                handle.output = result
                return result
        return wrapper

    return wrap if func is None else wrap(func)


def _args(fn, args, kwargs) -> dict:
    try:
        bound = inspect.signature(fn).bind_partial(*args, **kwargs)
        return {k: v for k, v in bound.arguments.items() if k != "self"}
    except (TypeError, ValueError):
        return dict(kwargs)


def log(message: str, level: str = "INFO", **fields: Any) -> None:
    run = resolve()
    if run is None:
        return
    run.sink.emit(EventType.LOG, fields.pop("logger", "app"), status=level.lower(),
                  parent_seq=_parent.get(), level=level.upper(), message=message, **fields)


def artifact_dir() -> Path:
    """Where to put files worth keeping alongside the trace."""
    run = _run.get()
    return run.artifacts if run is not None else Path(".")
