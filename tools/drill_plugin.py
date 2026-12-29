"""Pytest plugin recording distinct query/hydration shapes during tests and replaying in isolation.

Loaded by `tools/drill.py` via `pytest -p drill_plugin` (dev tool only; touches nothing in
`python/pgdorm/`). Each worker writes JSONL measurements to `$DRILL_OUT.<pid>`.
"""

import cProfile
import io
import json
import os
import pstats
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import CodeType

import pytest

from pgdorm.model import TableInfo
from pgdorm.query._ast import Executable
from pgdorm.query._compile import _compile_core as _cc
from pgdorm.query._compile._compiled import CompiledQuery
from pgdorm.query._internal import FlatIntoTarget, NestedIntoTarget, TuplePostTarget
from pgdorm.runtime._primitives import _hydrate as _hyd_mod
from pgdorm.runtime._primitives._wire_types import ColumnDesc

_REPO_PGDORM = str((Path(__file__).resolve().parent.parent / "python" / "pgdorm").resolve())
_EXCLUDED_MODULE_TOKENS = ("_sql_cov", "_probe_", "_describe", "_ddl", "_cov_")

type _StmtRecord = tuple[Executable[object], dict[str, object], str, int]
type _RowRecord = tuple[object, tuple[ColumnDesc, ...], tuple[object, ...], str]

_STMTS: dict[int, _StmtRecord] = {}
_ROWS: dict[tuple[str, tuple[str, ...]], _RowRecord] = {}
_CURRENT_TEST: list[str] = ["?"]
_SEEN_FUNCS: set[tuple[str, str]] = set()
_MONITOR_TOOL_ID = 4

_ORIG_COMPILE: Callable[..., CompiledQuery] = _cc.compile_ast_statement
_ORIG_HYDRATE = _hyd_mod.hydrate_decoded_rows
_ORIG_FACTORY = _hyd_mod.table_row_factory_for_target


def _classify_type_label(target: type[object]) -> str:
    info = TableInfo.try_of(target)
    if info is None:
        return f"model {target.__name__}"
    if info.variants:
        return f"STI {target.__name__}"
    prefix = "TypeTable" if info.is_type_table else "table"
    return f"{prefix} {target.__name__}"


def classify_target_label(target: object) -> str:
    """Return a concise `<kind> <name>` label for a hydration target."""
    if isinstance(target, type):
        return _classify_type_label(target)
    if isinstance(target, FlatIntoTarget):
        return f"flat {target.model_cls.__name__}"
    if isinstance(target, NestedIntoTarget):
        return f"nested {target.plan.model_cls.__name__}"
    if isinstance(target, TuplePostTarget):
        return "tuple_post"
    return type(target).__name__


def _record_row(target: object, columns: tuple[ColumnDesc, ...], row: Sequence[object]) -> None:
    if target is None or not columns:
        return
    key = (classify_target_label(target), tuple(c.name for c in columns))
    if key not in _ROWS:
        _ROWS[key] = (target, columns, tuple(row), _CURRENT_TEST[0])


def _wrapped_compile(stmt: Executable[object], **kwargs: object) -> CompiledQuery:
    compiled = _ORIG_COMPILE(stmt, **kwargs)
    if not kwargs.get("is_template") and not kwargs.get("bound_values"):
        _STMTS.setdefault(
            compiled.shape_hash, (stmt, dict(kwargs), _CURRENT_TEST[0], len(compiled.sql))
        )
    return compiled


def _wrapped_hydrate(
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
) -> list[object]:
    if rows:
        _record_row(target, columns, rows[0])
    return _ORIG_HYDRATE(rows, columns, target=target)


def _wrapped_factory(
    target: object,
) -> Callable[[tuple[ColumnDesc, ...]], Callable[[Sequence[object]], object]] | None:
    builder = _ORIG_FACTORY(target)
    if builder is None:
        return None

    def _build(cols: tuple[ColumnDesc, ...]) -> Callable[[Sequence[object]], object]:
        maker = builder(cols)

        def _make(row: Sequence[object]) -> object:
            _record_row(target, cols, row)
            return maker(row)

        return _make

    return _build


def _install_hooks() -> None:
    pairs: tuple[tuple[str, object, object], ...] = (
        ("compile_ast_statement", _wrapped_compile, _ORIG_COMPILE),
        ("hydrate_decoded_rows", _wrapped_hydrate, _ORIG_HYDRATE),
        ("table_row_factory_for_target", _wrapped_factory, _ORIG_FACTORY),
    )
    for attr_name, replacement, original in pairs:
        for mod in list(sys.modules.values()):
            mod_name = getattr(mod, "__name__", "")
            if (
                isinstance(mod_name, str)
                and mod_name.startswith("pgdorm")
                and getattr(mod, attr_name, None) is original
            ):
                setattr(mod, attr_name, replacement)


def _start_function_tracer() -> None:
    if not os.environ.get("DRILL_TRACE_OUT"):
        return
    mon = sys.monitoring
    if mon.get_tool(_MONITOR_TOOL_ID) is not None:
        return
    mon.use_tool_id(_MONITOR_TOOL_ID, "pgdorm_drill_gap")
    prefix = _REPO_PGDORM + os.sep

    def _on_start(code: CodeType, _offset: int) -> object:
        fname = code.co_filename
        if fname.startswith(prefix):
            rel = fname[len(prefix) :].replace(os.sep, "/")
            if not any(tok in rel for tok in _EXCLUDED_MODULE_TOKENS):
                _SEEN_FUNCS.add((rel, code.co_qualname))
        return mon.DISABLE

    mon.register_callback(_MONITOR_TOOL_ID, mon.events.PY_START, _on_start)
    mon.set_events(_MONITOR_TOOL_ID, mon.events.PY_START)


def _stop_function_tracer() -> None:
    trace_out = os.environ.get("DRILL_TRACE_OUT")
    if not trace_out:
        return
    mon = sys.monitoring
    if mon.get_tool(_MONITOR_TOOL_ID) == "pgdorm_drill_gap":
        mon.set_events(_MONITOR_TOOL_ID, 0)
        mon.register_callback(_MONITOR_TOOL_ID, mon.events.PY_START, None)
        mon.free_tool_id(_MONITOR_TOOL_ID)
    out_path = Path(f"{trace_out}.{os.getpid()}")
    out_path.write_text(
        "".join(json.dumps([rel, qn]) + "\n" for rel, qn in sorted(_SEEN_FUNCS)),
        encoding="utf-8",
    )


def _best_seconds(fn: Callable[[], object], *, reps: int, rounds: int = 4) -> float:
    best = 1e9
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(reps):
            fn()
        elapsed = (time.perf_counter() - t0) / reps
        best = min(best, elapsed)
    return best


def _run_shape_profile(pattern: str, seconds: float) -> dict[str, object] | None:
    needle = pattern.lower()
    for (lab, col_names), (target, cols, row, test_name) in _ROWS.items():
        if needle in lab.lower() or needle in test_name.lower():
            rows = [row] * 200
            _ORIG_HYDRATE(rows, cols, target=target)
            prof = cProfile.Profile()
            iters = 0
            deadline = time.perf_counter() + seconds
            prof.enable()
            while time.perf_counter() < deadline:
                _ORIG_HYDRATE(rows, cols, target=target)
                iters += 1
            prof.disable()
            buf = io.StringIO()
            pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(25)
            return {
                "kind": "row",
                "label": lab,
                "size": len(col_names),
                "test": test_name,
                "iters": iters * 200,
                "stats": buf.getvalue(),
            }
    for stmt, kwargs, test_name, sql_len in _STMTS.values():
        stmt_name = type(stmt).__name__
        if needle in stmt_name.lower() or needle in test_name.lower():
            _ORIG_COMPILE(stmt, **kwargs)
            prof = cProfile.Profile()
            iters = 0
            deadline = time.perf_counter() + seconds
            prof.enable()
            while time.perf_counter() < deadline:
                _ORIG_COMPILE(stmt, **kwargs)
                iters += 1
            prof.disable()
            buf = io.StringIO()
            pstats.Stats(prof, stream=buf).sort_stats("tottime").print_stats(25)
            return {
                "kind": "compile",
                "label": stmt_name,
                "size": sql_len,
                "test": test_name,
                "iters": iters,
                "stats": buf.getvalue(),
            }
    return None


def _replay_recorded_shapes() -> list[list[object]]:
    out: list[list[object]] = []
    for (lab, names), (target, cols, row, test_name) in _ROWS.items():
        rows = [row] * 200
        try:
            _ORIG_HYDRATE(rows, cols, target=target)
            ns_per_row = (
                _best_seconds(
                    lambda rs=rows, cs=cols, tg=target: _ORIG_HYDRATE(rs, cs, target=tg), reps=2
                )
                / 200
                * 1e9
            )
            out.append(["row", lab, len(names), ns_per_row, test_name])
        except Exception as exc:  # noqa: BLE001 — plugin isolates replay errors per shape
            out.append(["skip", lab, 0, 0.0, type(exc).__name__])
    for stmt, kwargs, test_name, sql_len in _STMTS.values():
        try:
            _ORIG_COMPILE(stmt, **kwargs)
            us = _best_seconds(lambda s=stmt, k=kwargs: _ORIG_COMPILE(s, **k), reps=8) * 1e6
            out.append(["compile", type(stmt).__name__, sql_len, us, test_name])
        except Exception as exc:  # noqa: BLE001 — plugin isolates replay errors per shape
            out.append(["skip", type(stmt).__name__, 0, 0.0, type(exc).__name__])
    return out


def pytest_configure(config: pytest.Config) -> None:
    _ = config
    _install_hooks()
    _start_function_tracer()


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    _CURRENT_TEST[0] = item.nodeid.split("::")[-1]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    _ = (session, exitstatus)
    _stop_function_tracer()
    profile_pat = os.environ.get("DRILL_PROFILE_SHAPE")
    profile_out = os.environ.get("DRILL_PROFILE_OUT")
    if profile_pat and profile_out:
        secs = float(os.environ.get("DRILL_PROFILE_SECONDS", "3.0"))
        hit = _run_shape_profile(profile_pat, secs)
        if hit is not None:
            Path(f"{profile_out}.{os.getpid()}").write_text(json.dumps(hit), encoding="utf-8")
        return
    drill_out = os.environ.get("DRILL_OUT")
    if not drill_out:
        return
    records = _replay_recorded_shapes()
    if records:
        Path(f"{drill_out}.{os.getpid()}").write_text(
            "".join(json.dumps(r) + "\n" for r in records),
            encoding="utf-8",
        )
