"""Optional callsite SQL comment annotation (`/* src:<rel_path>:<line> (<func>) */`).

Attaches lightweight, reversible hooks to installed PostgreSQL drivers so wire-level
SQL branch coverage attributes statements back to user Python source lines without
requiring any core `pgdorm` dependency or driver hard-dependency.
"""

import functools
import importlib
import inspect
import os
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any

SUPPORTED_ANNOTATE_DRIVERS: tuple[str, ...] = (
    "sqlalchemy",
    "psycopg",
    "asyncpg",
    "django",
)

_INTERNAL_MODULES: frozenset[str] = frozenset(
    {
        "pgdorm_wirecov",
        "pgdorm",
        "_pgdorm_pytest",
        "pytest",
        "_pytest",
        "pluggy",
        "sqlalchemy",
        "psycopg",
        "psycopg2",
        "psycopg_pool",
        "asyncpg",
        "django",
        "sqlmodel",
        "alembic",
        "tortoise",
        "peewee",
        "piccolo",
        "asyncio",
        "anyio",
        "contextlib",
        "functools",
        "importlib",
        "threading",
        "concurrent",
    }
)

_STDLIB_DIRS: tuple[str, ...] = tuple(
    os.path.realpath(p)
    for p in (
        sysconfig.get_path("stdlib"),
        sysconfig.get_path("platstdlib"),
        sysconfig.get_path("purelib"),
        sysconfig.get_path("platlib"),
        sysconfig.get_path("scripts"),
    )
    if p
)

_SRC_MARKER = "/* src:"


def parse_annotate_mode(raw: str) -> tuple[str, ...]:
    """Parse `--wirecov-annotate` value (`auto`, `off`, or comma-separated driver names)."""
    cleaned = raw.strip().lower()
    if cleaned in ("", "off", "none", "false", "0"):
        return ()
    if cleaned in ("auto", "on", "true", "1"):
        return SUPPORTED_ANNOTATE_DRIVERS
    parts = tuple(p.strip() for p in cleaned.split(",") if p.strip())
    unknown = [p for p in parts if p not in SUPPORTED_ANNOTATE_DRIVERS]
    if unknown:
        allowed = ", ".join(("auto", "off", *SUPPORTED_ANNOTATE_DRIVERS))
        raise ValueError(
            f"Unknown --wirecov-annotate driver(s): {', '.join(unknown)} (expected {allowed})."
        )
    return tuple(dict.fromkeys(parts))


def _is_skipped_frame(
    frame: FrameType,
    extra_prefixes: tuple[str, ...],
) -> bool:
    mod_name = str(frame.f_globals.get("__name__", ""))
    top_mod = mod_name.split(".", 1)[0]
    if top_mod in _INTERNAL_MODULES:
        return True
    filename = frame.f_code.co_filename
    if not filename or filename.startswith("<"):
        return True
    real = os.path.realpath(filename)
    if any(real.startswith(prefix) for prefix in _STDLIB_DIRS):
        return True
    if "/site-packages/" in real or "/dist-packages/" in real:
        return True
    return any(real.startswith(prefix) for prefix in extra_prefixes)


def _format_rel_path(filename: str, base_dir: Path) -> str:
    real = Path(os.path.realpath(filename))
    try:
        return real.relative_to(base_dir).as_posix()
    except ValueError:
        return real.as_posix()


def find_user_callsite(
    *,
    base_dir: Path | None = None,
    skip_prefixes: tuple[str, ...] = (),
) -> tuple[str, int, str] | None:
    """Walk Python stack frames to find the first user frame outside drivers/stdlib/pytest."""
    root = Path(os.path.realpath(str(base_dir or Path.cwd())))
    extra = tuple(os.path.realpath(p) for p in skip_prefixes)
    frame: FrameType | None = inspect.currentframe()
    try:
        while frame is not None:
            if not _is_skipped_frame(frame, extra):
                rel = _format_rel_path(frame.f_code.co_filename, root)
                func = frame.f_code.co_name or "<module>"
                return (rel, frame.f_lineno, func)
            frame = frame.f_back
        return None
    finally:
        del frame


def annotate_sql(
    sql: str,
    *,
    base_dir: Path | None = None,
    skip_prefixes: tuple[str, ...] = (),
) -> str:
    """Prepend `/* src:<rel_path>:<line> (<func>) */ ` to `sql` if not already annotated."""
    if not sql or not sql.strip() or _SRC_MARKER in sql:
        return sql
    site = find_user_callsite(base_dir=base_dir, skip_prefixes=skip_prefixes)
    if site is None:
        return sql
    rel_path, lineno, func = site
    return f"/* src:{rel_path}:{lineno} ({func}) */ {sql}"


def _wrap_method_arg0(
    target: object,
    attr: str,
    base_dir: Path,
) -> Callable[[], None] | None:
    orig = getattr(target, attr, None)
    if orig is None or not callable(orig):
        return None

    if inspect.iscoroutinefunction(orig):

        @functools.wraps(orig)
        async def _async_wrapper(
            self: object,
            query: Any,  # typing-boundary: third-party DB driver execute() query arg
            *args: Any,  # typing-boundary: third-party DB driver execute() positional args
            **kwargs: Any,  # typing-boundary: third-party DB driver execute() keyword args
        ) -> Any:  # typing-boundary: third-party DB driver execute() return value
            if isinstance(query, str):
                query = annotate_sql(query, base_dir=base_dir)
            return await orig(self, query, *args, **kwargs)

        wrapped: object = _async_wrapper
    else:

        @functools.wraps(orig)
        def _sync_wrapper(
            self: object,
            query: Any,  # typing-boundary: third-party DB driver execute() query arg
            *args: Any,  # typing-boundary: third-party DB driver execute() positional args
            **kwargs: Any,  # typing-boundary: third-party DB driver execute() keyword args
        ) -> Any:  # typing-boundary: third-party DB driver execute() return value
            if isinstance(query, str):
                query = annotate_sql(query, base_dir=base_dir)
            return orig(self, query, *args, **kwargs)

        wrapped = _sync_wrapper

    try:
        setattr(target, attr, wrapped)
    except AttributeError, TypeError:
        return None

    def _restore() -> None:
        setattr(target, attr, orig)

    return _restore


def _load_optional_module(name: str) -> ModuleType | None:
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _install_sqlalchemy(base_dir: Path) -> list[Callable[[], None]]:
    sa_engine = _load_optional_module("sqlalchemy.engine")
    sa_event = _load_optional_module("sqlalchemy.event")
    if sa_event is None or sa_engine is None:
        return []
    engine_cls = getattr(sa_engine, "Engine", None)
    listen = getattr(sa_event, "listen", None)
    remove = getattr(sa_event, "remove", None)
    if engine_cls is None or not callable(listen) or not callable(remove):
        return []

    def _before_cursor_execute(
        _conn: object,
        _cursor: object,
        statement: str,
        parameters: object,
        _context: object,
        _executemany: bool,
    ) -> tuple[str, object]:
        return (annotate_sql(statement, base_dir=base_dir), parameters)

    listen(engine_cls, "before_cursor_execute", _before_cursor_execute, retval=True)
    return [lambda: remove(engine_cls, "before_cursor_execute", _before_cursor_execute)]


def _install_psycopg(base_dir: Path) -> list[Callable[[], None]]:
    mod = _load_optional_module("psycopg")
    if mod is None:
        return []
    restorers: list[Callable[[], None]] = []
    for cls_name in ("Cursor", "AsyncCursor", "ClientCursor", "AsyncClientCursor"):
        cls = getattr(mod, cls_name, None)
        if cls is None:
            continue
        for method in ("execute", "executemany"):
            undo = _wrap_method_arg0(cls, method, base_dir)
            if undo is not None:
                restorers.append(undo)
    return restorers


def _install_asyncpg(base_dir: Path) -> list[Callable[[], None]]:
    mod = _load_optional_module("asyncpg")
    if mod is None:
        return []
    conn_cls = getattr(mod, "Connection", None)
    if conn_cls is None:
        return []
    restorers: list[Callable[[], None]] = []
    for method in ("execute", "executemany", "fetch", "fetchrow", "fetchval", "prepare"):
        undo = _wrap_method_arg0(conn_cls, method, base_dir)
        if undo is not None:
            restorers.append(undo)
    return restorers


def _install_django(base_dir: Path) -> list[Callable[[], None]]:
    mod = _load_optional_module("django.db.backends.utils")
    if mod is None:
        return []
    cursor_cls = getattr(mod, "CursorWrapper", None)
    if cursor_cls is None:
        return []
    restorers: list[Callable[[], None]] = []
    for method in ("execute", "executemany"):
        undo = _wrap_method_arg0(cursor_cls, method, base_dir)
        if undo is not None:
            restorers.append(undo)
    return restorers


_DRIVER_INSTALLERS: dict[str, Callable[[Path], list[Callable[[], None]]]] = {
    "sqlalchemy": _install_sqlalchemy,
    "psycopg": _install_psycopg,
    "asyncpg": _install_asyncpg,
    "django": _install_django,
}


class CallsiteAnnotator:
    """Reversible manager for driver-level SQL callsite comment injection."""

    __slots__ = ("_base_dir", "_drivers", "_installed_drivers", "_restorers")

    def __init__(self, drivers: tuple[str, ...], *, base_dir: Path | None = None) -> None:
        self._drivers = drivers
        self._base_dir = Path(os.path.realpath(str(base_dir or Path.cwd())))
        self._restorers: list[Callable[[], None]] = []
        self._installed_drivers: list[str] = []

    @property
    def installed_drivers(self) -> tuple[str, ...]:
        return tuple(self._installed_drivers)

    def install(self) -> tuple[str, ...]:
        if self._restorers:
            return self.installed_drivers
        for driver in self._drivers:
            installer = _DRIVER_INSTALLERS.get(driver)
            if installer is None:
                continue
            hooks = installer(self._base_dir)
            if hooks:
                self._restorers.extend(hooks)
                self._installed_drivers.append(driver)
        return self.installed_drivers

    def uninstall(self) -> None:
        while self._restorers:
            undo = self._restorers.pop()
            undo()
        self._installed_drivers.clear()
