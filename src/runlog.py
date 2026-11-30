"""
Run / cycle correlation IDs for tracing one post across harvest -> render -> gate -> dispatch.

Usage:
    from src import runlog

    with runlog.run_context("cycle") as run_id:   # e.g. "cyc-20261129-1530-ab12"
        ...                                        # every log record now carries run_id

    runlog.current_run_id()                        # -> the active id, or None

The id lives in a ``contextvars.ContextVar``, so concurrent runs in different threads
or asyncio tasks never see each other's id. Threads do NOT inherit context
automatically: use ``submit_in_context(executor, fn, ...)`` (or
``contextvars.copy_context().run``) when fanning work out to a ThreadPoolExecutor.

``install()`` makes every LogRecord carry ``record.run_id`` ("-" when no run is
active) and adds ``[%(run_id)s]`` to the formatters of the root handlers. It is
idempotent and safe to call repeatedly (e.g. once at import and again after
``logging.basicConfig``).
"""

from __future__ import annotations

import contextvars
import logging
import re
import secrets
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional, Union

NO_RUN = "-"
DEFAULT_FORMAT = "%(asctime)s %(levelname)s [%(run_id)s] %(name)s: %(message)s"

_RUN_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("runlog_run_id", default=None)
_RUN_KIND: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("runlog_run_kind", default=None)

_issued_lock = threading.Lock()
_issued: set = set()
_ISSUED_MAX = 50_000

_factory_lock = threading.Lock()
_factory_installed = False
_INSTALLED_FLAG = "_runlog_installed"


def _prefix(kind: str) -> str:
    clean = re.sub(r"[^a-z0-9]", "", (kind or "run").lower())
    return (clean or "run")[:3]


def make_run_id(kind: str = "run") -> str:
    """Generate a fresh id like ``cyc-20261129-1530-ab12`` without activating it."""
    stamp = time.strftime("%Y%m%d-%H%M", time.gmtime())
    prefix = _prefix(kind)
    with _issued_lock:
        if len(_issued) > _ISSUED_MAX:
            _issued.clear()
        while True:
            rid = f"{prefix}-{stamp}-{secrets.token_hex(2)}"
            if rid not in _issued:
                _issued.add(rid)
                return rid


def new_run(kind: str = "run") -> str:
    """Start a new run in the current context and return its id (stays active until changed)."""
    rid = make_run_id(kind)
    _RUN_ID.set(rid)
    _RUN_KIND.set(kind)
    return rid


def current_run_id() -> Optional[str]:
    return _RUN_ID.get()


def current_run_kind() -> Optional[str]:
    return _RUN_KIND.get()


@contextmanager
def run_context(kind: str = "run", run_id: Optional[str] = None) -> Iterator[str]:
    """Activate a new run (or adopt ``run_id``) for the duration of the block, then restore."""
    rid = run_id or make_run_id(kind)
    tok_id = _RUN_ID.set(rid)
    tok_kind = _RUN_KIND.set(kind)
    try:
        yield rid
    finally:
        _RUN_ID.reset(tok_id)
        _RUN_KIND.reset(tok_kind)


@contextmanager
def ensure_run(kind: str = "run") -> Iterator[str]:
    """Reuse the active run if there is one, otherwise open a new one for the block."""
    existing = current_run_id()
    if existing:
        yield existing
        return
    with run_context(kind) as rid:
        yield rid


def submit_in_context(executor: Any, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """``executor.submit`` that runs ``fn`` inside a copy of the caller's context (keeps run_id)."""
    ctx = contextvars.copy_context()
    return executor.submit(ctx.run, fn, *args, **kwargs)


class RunIdFilter(logging.Filter):
    """Injects ``record.run_id`` (current run id, or "-") into every record it sees."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "run_id", None) in (None, NO_RUN):
            record.run_id = current_run_id() or NO_RUN
        return True


def _install_record_factory() -> None:
    """Make every LogRecord carry run_id, so any formatter may use %(run_id)s safely."""
    global _factory_installed
    with _factory_lock:
        if _factory_installed:
            return
        base_factory = logging.getLogRecordFactory()

        def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = base_factory(*args, **kwargs)
            if not hasattr(record, "run_id"):
                record.run_id = current_run_id() or NO_RUN
            return record

        logging.setLogRecordFactory(factory)
        _factory_installed = True


def _patch_handler(handler: logging.Handler, fmt: Optional[str]) -> None:
    if getattr(handler, _INSTALLED_FLAG, False):
        return
    if not any(isinstance(f, RunIdFilter) for f in handler.filters):
        handler.addFilter(RunIdFilter())
    # Leave pytest's capture handlers alone.
    if type(handler).__module__.startswith("_pytest"):
        setattr(handler, _INSTALLED_FLAG, True)
        return
    current = handler.formatter
    if current is None:
        handler.setFormatter(logging.Formatter(fmt or DEFAULT_FORMAT))
    elif type(current) is logging.Formatter:
        cur_fmt = getattr(current, "_fmt", None) or "%(message)s"
        if "%(run_id)s" not in cur_fmt:
            if fmt:
                new_fmt = fmt
            elif "%(message)s" in cur_fmt:
                new_fmt = cur_fmt.replace("%(message)s", "[%(run_id)s] %(message)s", 1)
            else:
                new_fmt = cur_fmt + " [%(run_id)s]"
            handler.setFormatter(logging.Formatter(new_fmt, datefmt=current.datefmt))
    # Custom formatter subclasses (e.g. JSON) keep their format; record.run_id is still available.
    setattr(handler, _INSTALLED_FLAG, True)


def install(
    handler_or_root: Union[logging.Handler, logging.Logger, None] = None,
    fmt: Optional[str] = None,
) -> None:
    """
    Install run_id injection.

    - Always: a LogRecord factory so every record has ``run_id``.
    - ``None`` (default): add RunIdFilter + a ``[%(run_id)s]`` format to the root logger's
      current handlers. Root is never given a handler here, so a later ``basicConfig``
      still works; call ``install()`` again after configuring logging.
    - a ``Handler``: patch that handler.
    - a ``Logger``: patch that logger's handlers.
    """
    _install_record_factory()
    if isinstance(handler_or_root, logging.Handler):
        _patch_handler(handler_or_root, fmt)
        return
    target = handler_or_root if isinstance(handler_or_root, logging.Logger) else logging.getLogger()
    for h in list(target.handlers):
        _patch_handler(h, fmt)
