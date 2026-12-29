"""Core runtime configuration, ContextVar state, and rollup helpers for SQL branch coverage."""

import fnmatch
import importlib.machinery
import importlib.util
import threading
from collections import OrderedDict
from collections.abc import Awaitable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from pgdorm.enums import SqlBranchKind
from pgdorm.model import deceptive_stable_builtins
from pgdorm.query._internal import BranchSpec, PreparedProbe
from pgdorm.runtime._sql_cov._report_model import SqlBranch, SqlCallsite


class _SilentCatalogEngine(Protocol):
    def execute_compiled_silent(
        self, compiled: object
    ) -> Awaitable[tuple[Sequence[object], int | None]]: ...


@runtime_checkable
class _HasUnknownFunctions(Protocol):
    def has_unknown_functions(self) -> bool: ...


@runtime_checkable
class _HasPoolId(Protocol):
    pool_id: int


_MAX_CACHED_POOLS = 64

_POOL_SAFE_FUNCS_LOCK = threading.Lock()
_POOL_SAFE_FUNCS: OrderedDict[tuple[int, str | None], tuple[tuple[str, str], ...]] = OrderedDict()

_PROKIND_MAP: dict[str, str] = {
    "f": "scalar",
    "a": "aggregate",
    "w": "window",
}


def clear_safe_function_cache() -> None:
    with _POOL_SAFE_FUNCS_LOCK:
        _POOL_SAFE_FUNCS.clear()


def _classify_proc_row(
    row: object,
    deceptive: frozenset[str],
    by_name: dict[str, set[str]],
    unsafe: set[str],
) -> None:
    if not isinstance(row, (tuple, list)) or len(row) < 5:
        return
    nsp, proname, provol, proretset, prokind = row[0], row[1], row[2], row[3], row[4]
    if not isinstance(nsp, str) or not isinstance(proname, str):
        return
    bare = proname.lower()
    fqn = f"{nsp.lower()}.{bare}"
    mapped_kind = _PROKIND_MAP.get(str(prokind))
    if bare in deceptive or proretset or provol not in ("i", "s") or mapped_kind is None:
        unsafe.add(fqn)
        unsafe.add(bare)
        return
    by_name.setdefault(fqn, set()).add(mapped_kind)
    by_name.setdefault(bare, set()).add(mapped_kind)


def classify_safe_functions(
    rows: Sequence[object],
    *,
    search_path: str | None,
) -> tuple[tuple[tuple[str, str], ...], frozenset[str]]:
    del search_path
    deceptive = deceptive_stable_builtins()
    by_name: dict[str, set[str]] = {}
    unsafe: set[str] = set()
    for row in rows:
        _classify_proc_row(row, deceptive, by_name, unsafe)
    safe = [
        (name, next(iter(by_name[name])))
        for name in sorted(by_name)
        if name not in unsafe and len(by_name[name]) == 1
    ]
    return tuple(safe), frozenset(unsafe)


def _needs_catalog_lookup(compiled: object) -> bool:
    if isinstance(compiled, _HasUnknownFunctions):
        return bool(compiled.has_unknown_functions())
    return True


def _cache_put(key: tuple[int, str | None], value: tuple[tuple[str, str], ...]) -> None:
    with _POOL_SAFE_FUNCS_LOCK:
        if key in _POOL_SAFE_FUNCS:
            _POOL_SAFE_FUNCS.move_to_end(key)
            _POOL_SAFE_FUNCS[key] = value
            return
        if len(_POOL_SAFE_FUNCS) >= _MAX_CACHED_POOLS:
            _POOL_SAFE_FUNCS.popitem(last=False)
        _POOL_SAFE_FUNCS[key] = value


async def ensure_safe_functions(
    engine: _SilentCatalogEngine,
    compiled: object,
    *,
    search_path: str | None,
) -> tuple[tuple[str, str], ...]:
    if not _needs_catalog_lookup(compiled):
        return ()
    pool_id = int(engine.pool_id) if isinstance(engine, _HasPoolId) else id(engine)
    key = (pool_id, search_path)
    with _POOL_SAFE_FUNCS_LOCK:
        if key in _POOL_SAFE_FUNCS:
            _POOL_SAFE_FUNCS.move_to_end(key)
            return _POOL_SAFE_FUNCS[key]

    try:
        rows, _ = await engine.execute_compiled_silent(compiled)
    except Exception:  # noqa: BLE001 — fallback to empty catalog on silent probe failure
        return ()
    safe, _ = classify_safe_functions(rows, search_path=search_path)
    _cache_put(key, safe)
    return safe


class _RecorderTarget(Protocol):
    def _record_saturated_exec(
        self, pending: _PendingProbe, callsites: tuple[SqlCallsite, ...]
    ) -> None: ...
    def _record_probe(
        self,
        pending: _PendingProbe,
        callsites: tuple[SqlCallsite, ...],
        hits: Sequence[bool] | None,
        probe_error: str | None,
    ) -> None: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageConfig:
    sources: Sequence[str] = ()
    include_internal: bool = False
    capture_probe_sql: bool = False
    root: Path | None = None
    strict: bool = False
    include_unexecuted_prepared: bool = False
    exact_counts: bool = False
    omit: Sequence[str] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CoverageSchemaSpec:
    not_null_cols: tuple[tuple[str, tuple[str, ...]], ...] = ()
    range_cols: tuple[tuple[str, tuple[str, ...]], ...] = ()
    safe_functions: tuple[tuple[str, str], ...] = ()
    strict: bool = False
    shortcut_dml: bool = False


class _CovGlobalState:
    __slots__ = ("active", "session")

    def __init__(self) -> None:
        self.active: int = 0
        self.session: object | None = None


_STATE = _CovGlobalState()

_SCOPED_RECORDERS: ContextVar[tuple[object, ...]] = ContextVar(
    "_pgdorm_sql_cov_scoped_recorders", default=()
)

_PAUSED: ContextVar[int] = ContextVar("_pgdorm_sql_cov_paused", default=0)


@dataclass(frozen=True, kw_only=True, slots=True)
class _PendingExtras:
    param_names: tuple[str, ...] | None = None
    def_callsite: SqlCallsite | None = None
    table_cls: type[object] | None = None
    dml_verb: str | None = None
    saturated_targets: tuple[tuple[_RecorderTarget, tuple[SqlCallsite, ...]], ...] = ()
    rollup_tables: dict[str, type[object]] | None = None


_EMPTY_EXTRAS = _PendingExtras()


class _PendingProbe:
    __slots__ = (
        "completed",
        "def_callsite",
        "dml_verb",
        "op_tag",
        "param_names",
        "probe",
        "rollup_tables",
        "saturated_targets",
        "shape_hash",
        "sql",
        "table_cls",
        "targets",
        "unprobeable_ack_reason",
    )

    def __init__(
        self,
        *,
        probe: PreparedProbe | None,
        shape_hash: str,
        sql: str,
        op_tag: str | None,
        targets: tuple[tuple[_RecorderTarget, tuple[SqlCallsite, ...]], ...],
        unprobeable_ack_reason: str | None = None,
        extras: _PendingExtras = _EMPTY_EXTRAS,
    ) -> None:
        self.probe: PreparedProbe | None = probe
        self.shape_hash = shape_hash
        self.sql = sql
        self.op_tag = op_tag
        self.targets = targets
        self.unprobeable_ack_reason = unprobeable_ack_reason
        self.param_names = extras.param_names
        self.def_callsite = extras.def_callsite
        self.table_cls = extras.table_cls
        self.dml_verb = extras.dml_verb
        self.saturated_targets = extras.saturated_targets
        self.completed = False
        self.rollup_tables: dict[str, type[object]] = (
            extras.rollup_tables if extras.rollup_tables is not None else {}
        )


def _validate_str_seq(raw: object, name: str) -> tuple[str, ...]:
    if isinstance(raw, (str, bytes)):
        raise TypeError(f"{name} must be a sequence of strings, not a bare str.")
    if not isinstance(raw, Sequence):
        raise TypeError(f"{name} must be a sequence of strings, got {type(raw).__name__}.")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} entries must be non-empty strings, got {item!r}.")
        out.append(item.strip())
    return tuple(out)


def _spec_to_root(spec: importlib.machinery.ModuleSpec) -> tuple[Path, bool] | None:
    if spec.submodule_search_locations:
        for loc in spec.submodule_search_locations:
            cand = Path(loc)
            if cand.exists():
                return cand.resolve(), True
        return None
    if spec.origin and spec.origin not in ("built-in", "frozen"):
        cand = Path(spec.origin)
        if cand.exists():
            return cand.resolve(), False
    return None


def _resolve_source_root(entry: str) -> tuple[Path, bool] | None:
    p = Path(entry)
    if p.exists():
        resolved = p.resolve()
        return resolved, resolved.is_dir()
    if ".." in entry or entry.startswith(".") or entry.endswith("."):
        return None
    try:
        spec = importlib.util.find_spec(entry)
    except ImportError, ModuleNotFoundError, ValueError:
        return None
    return _spec_to_root(spec) if spec is not None else None


def _resolve_source_roots(sources: tuple[str, ...]) -> tuple[tuple[Path, bool], ...]:
    seen: set[tuple[Path, bool]] = set()
    out: list[tuple[Path, bool]] = []
    for item in sources:
        resolved = _resolve_source_root(item)
        if resolved is not None and resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return tuple(out)


def _path_in_root(file_path: Path, root: Path, is_dir: bool) -> bool:
    if not is_dir:
        return file_path == root
    try:
        file_path.relative_to(root)
    except ValueError:
        return False
    return True


def _matches_omit(file_path: Path, omit: tuple[str, ...], root_path: Path | None) -> bool:
    if not omit:
        return False
    posix_full = file_path.as_posix()
    rel_posix = posix_full
    if root_path is not None and file_path.is_absolute():
        try:
            rel_posix = file_path.resolve().relative_to(root_path).as_posix()
        except ValueError:
            rel_posix = file_path.resolve().as_posix()
    for pat in omit:
        if (
            fnmatch.fnmatch(rel_posix, pat)
            or fnmatch.fnmatch(posix_full, pat)
            or fnmatch.fnmatch(file_path.name, pat)
        ):
            return True
    return False


def _rollup_table_from_key(
    rollup_key: str, tables_by_name: dict[str, type[object]]
) -> type[object] | None:
    parts = rollup_key.split(":")
    if len(parts) < 3:
        return None
    tbl_key = parts[1]
    if tbl_key in tables_by_name:
        return tables_by_name[tbl_key]
    bare = tbl_key.rsplit(".", 1)[-1]
    return tables_by_name.get(bare)


def _normalize_rollup_specs(
    specs: Sequence[BranchSpec], *, is_table_filter: bool
) -> tuple[tuple[SqlBranch, ...], list[int]]:
    branches: list[SqlBranch] = []
    kept_indices: list[int] = []
    for sp in specs:
        raw_kind = sp.kind
        kind = raw_kind if isinstance(raw_kind, SqlBranchKind) else SqlBranchKind(str(raw_kind))
        if is_table_filter and kind is SqlBranchKind.WHERE_CLAUSE:
            continue
        norm_kind = (
            SqlBranchKind.WHERE_PREDICATE
            if is_table_filter and kind is SqlBranchKind.JOIN_PREDICATE
            else kind
        )
        branches.append(
            SqlBranch(
                branch_id=f"r{len(branches)}",
                kind=norm_kind,
                outcome=str(sp.outcome),
                sql_fragment=str(sp.sql_fragment),
                description=str(sp.description),
                decision_id=int(sp.decision_id),
            )
        )
        kept_indices.append(int(sp.index))
    return tuple(branches), kept_indices


def _fold_rollup_hits(
    hits: Sequence[bool] | None, kept_indices: Sequence[int], expected_len: int
) -> list[bool] | None:
    if hits is None or expected_len <= 0:
        return None
    return [bool(hits[idx]) if idx < len(hits) else False for idx in kept_indices[:expected_len]]


__all__ = [
    "_MAX_CACHED_POOLS",
    "_PAUSED",
    "_POOL_SAFE_FUNCS",
    "_SCOPED_RECORDERS",
    "_STATE",
    "CoverageSchemaSpec",
    "SqlCoverageConfig",
    "_PendingProbe",
    "_fold_rollup_hits",
    "_matches_omit",
    "_normalize_rollup_specs",
    "_path_in_root",
    "_resolve_source_roots",
    "_rollup_table_from_key",
    "_validate_str_seq",
    "classify_safe_functions",
    "clear_safe_function_cache",
    "ensure_safe_functions",
]
