import fnmatch
import hashlib
import importlib.util
import inspect
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import FrameType
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import RustBranchSpec
from pgdorm.enums import SqlBranchKind
from pgdorm.model import Table
from pgdorm.query import Executable, select
from pgdorm.query._internal import compile_statement, extract_coverage_cols
from pgdorm.runtime._sql_cov._export_formats import _rel_posix_path
from pgdorm.runtime._sql_cov._report_merge import (
    _canonicalize_callsites,
    _merge_ack_reason,
    _merge_opt_str,
)
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlCallsite,
    SqlQueryCoverage,
)
from pgdorm.runtime._sql_cov._sql_cov_catalog import SafeFunctionList


@dataclass(frozen=True, kw_only=True, slots=True)
class CoverageSchemaSpec:
    """Schema nullability, range-column, dynamic safe-function, and strict-mode metadata."""

    not_null_cols: Sequence[tuple[str, Sequence[str]]]
    range_cols: Sequence[tuple[str, Sequence[str]]] = ()
    safe_functions: SafeFunctionList = ()
    strict: bool = False


_RUNTIME_DIR = Path(__file__).resolve().parent.parent
_PGDORM_ROOT = os.path.realpath(str(_RUNTIME_DIR.parent))
_PLUMBING_FILES = frozenset(
    (
        *(
            os.path.realpath(str(_RUNTIME_DIR / name))
            for name in (
                "_sql_cov/_sql_cov.py",
                "_sql_cov/_recorder.py",
                "_sql_cov/_probe_runner.py",
                "_sql_cov/_sql_cov_catalog.py",
                "_sql_cov/_sql_cov_report.py",
                "_sql_cov/_report_diff.py",
                "_sql_cov/_report_model.py",
                "_sql_cov/_report_merge.py",
                "_sql_cov/_sql_cov_schema.py",
                "_sql_cov/_sql_cov_export.py",
                "_sql_cov/_export_formats.py",
                "_exec/_exec_helpers.py",
                "_exec/_read_executor.py",
                "_exec/_write_executor.py",
                "_exec/_keyed.py",
                "_exec/_tx.py",
                "_exec/_tx_settings.py",
                "_exec/_pipeline.py",
                "_exec/_pipeline_read.py",
                "_exec/_scoped.py",
                "_pool/_pool.py",
                "_pool/_dual_pool.py",
                "_pool/_dual_pool_admin.py",
                "_pool/_read_pool.py",
                "_primitives/_shortcuts.py",
            )
        ),
        os.path.realpath(str(Path(_PGDORM_ROOT) / "migrate" / "_exec" / "_backfill.py")),
    )
)
_NORM_PATH_CACHE: dict[str, str] = {}
_TABLE_CALLSITE_CACHE: WeakKeyDictionary[type[Table], SqlCallsite | None] = WeakKeyDictionary()
_TABLE_FILTER_ROLLUP_CACHE: WeakKeyDictionary[type[Table], dict[str, tuple[SqlBranch, ...]]] = (
    WeakKeyDictionary()
)


def _rollup_shape_hash(rollup_key: str) -> str:
    return hashlib.sha256(f"rollup:{rollup_key}".encode()).hexdigest()


def _table_def_callsite(tbl: type[Table]) -> SqlCallsite | None:
    if tbl in _TABLE_CALLSITE_CACHE:
        return _TABLE_CALLSITE_CACHE[tbl]
    loc: tuple[str, int, str] | None = getattr(tbl, "__pg_source_location__", None)
    cs: SqlCallsite | None = None
    if loc is not None:
        cs = SqlCallsite(file=_norm_path(loc[0]), line=loc[1], function=loc[2], is_definition=True)
    else:
        try:
            src_file = inspect.getsourcefile(tbl)
            _, line_no = inspect.getsourcelines(tbl)
        except OSError, TypeError:
            src_file = None
            line_no = 0
        if src_file is not None:
            cs = SqlCallsite(
                file=_norm_path(src_file),
                line=line_no,
                function=tbl.__name__,
                is_definition=True,
            )
    _TABLE_CALLSITE_CACHE[tbl] = cs
    return cs


def _norm_path(raw: str) -> str:
    if not Path(raw).is_absolute():
        return os.path.realpath(raw)
    cached = _NORM_PATH_CACHE.get(raw)
    if cached is not None:
        return cached
    resolved = os.path.realpath(raw)
    _NORM_PATH_CACHE[raw] = resolved
    return resolved


def _read_int_attr(obj: object, attr: str, default: int = 0) -> int:
    val: int = getattr(obj, attr, default)
    return val


def _read_opt_str_attr(obj: object, attr: str) -> str | None:
    val: str | None = getattr(obj, attr, None)
    return val


def _is_under_root(path_str: str, root_str: str) -> bool:
    return path_str == root_str or path_str.startswith(root_str + os.sep)


def _resolve_single_source(raw: str) -> tuple[str, ...]:
    trimmed = raw.strip()
    if not trimmed:
        raise ValueError("sources entries must be non-empty package names or paths")
    candidate = Path(trimmed)
    if candidate.exists():
        return (_norm_path(str(candidate)),)
    try:
        spec = importlib.util.find_spec(trimmed)
    except ImportError, ValueError, ModuleNotFoundError:
        spec = None
    if spec is not None:
        if spec.submodule_search_locations:
            return tuple(_norm_path(str(loc)) for loc in spec.submodule_search_locations)
        if spec.origin and spec.origin not in ("built-in", "frozen"):
            return (_norm_path(spec.origin),)
    return (_norm_path(str(candidate)),)


def _normalize_omit_globs(omit: Sequence[str]) -> tuple[str, ...]:
    if isinstance(omit, str):
        raise TypeError("omit must be a sequence of glob patterns, not a bare str")
    return tuple(p.strip() for p in omit if p.strip())


def _matches_omit(file_path: str, root_path: Path, patterns: tuple[str, ...]) -> bool:
    rel_posix = _rel_posix_path(file_path, root_path)
    abs_posix = Path(file_path).as_posix()
    rel_pure = PurePosixPath(rel_posix)
    abs_pure = PurePosixPath(abs_posix)
    for pat in patterns:
        if (
            rel_pure.full_match(pat)
            or abs_pure.full_match(pat)
            or fnmatch.fnmatch(rel_posix, pat)
            or fnmatch.fnmatch(abs_posix, pat)
        ):
            return True
    return False


def _resolve_source_roots(sources: Sequence[str]) -> tuple[str, ...]:
    if isinstance(sources, str):
        raise TypeError("sources must be a sequence of package names or paths, not a bare str")
    roots: list[str] = []
    for entry in sources:
        for root in _resolve_single_source(entry):
            if root not in roots:
                roots.append(root)
    return tuple(roots)


def _capture_caller_callsite() -> SqlCallsite | None:
    frame: FrameType | None = sys._getframe(1)
    while frame is not None:
        filename = _norm_path(frame.f_code.co_filename)
        if filename not in _PLUMBING_FILES:
            return SqlCallsite(
                file=filename,
                line=frame.f_lineno,
                function=frame.f_code.co_name,
            )
        frame = frame.f_back
    return None  # pragma: no cover - Python call stack always has a caller frame


def _extract_def_callsite(stmt: Executable[object] | None) -> SqlCallsite | None:
    raw: tuple[str, int, str] | None = getattr(stmt, "_cov_def_callsite", None)
    if raw is None:
        return None
    return SqlCallsite(file=_norm_path(raw[0]), line=raw[1], function=raw[2], is_definition=True)


def _convert_branches(raw_branches: Sequence[RustBranchSpec]) -> tuple[SqlBranch, ...]:
    ordered = sorted(raw_branches, key=lambda b: b.index)
    return tuple(
        SqlBranch(
            branch_id=b.branch_id,
            kind=SqlBranchKind(b.kind),
            outcome=b.outcome,
            sql_fragment=b.sql_fragment,
            description=b.description,
            decision_id=_read_int_attr(b, "decision_id", 0),
        )
        for b in ordered
    )


class _MutableQueryEntry:
    __slots__ = (
        "branches",
        "callsites",
        "executions",
        "hit_counts",
        "hit_mask",
        "op_tag",
        "param_names",
        "probe_errors",
        "probe_sql",
        "probe_timing",
        "rollup_hashes",
        "shape_hash",
        "sql",
        "unprobeable_ack_reason",
        "unprobeable_reason",
    )

    def __init__(self, meta: _EntryMeta) -> None:
        self.shape_hash = meta.shape_hash
        self.sql = meta.sql
        self.op_tag = meta.op_tag
        self.callsites: list[SqlCallsite] = []
        self.branches = meta.branches
        self.hit_mask: int = 0
        self.hit_counts: list[int] = [0] * len(meta.branches)
        self.executions: int = 0
        self.unprobeable_reason = meta.unprobeable_reason
        self.unprobeable_ack_reason = meta.unprobeable_ack_reason
        self.probe_errors: list[str] = []
        self.probe_sql = meta.probe_sql
        self.probe_timing = meta.probe_timing
        self.param_names = meta.param_names
        self.rollup_hashes: list[str] = []

    def is_saturated(self) -> bool:
        if self.executions == 0 or self.unprobeable_reason is not None or self.probe_errors:
            return False
        return self.hit_mask == (1 << len(self.branches)) - 1

    def apply_hits(self, hits: list[bool] | None) -> None:
        if hits is None or self.unprobeable_reason is not None:
            return
        limit = len(self.hit_counts)
        for idx, is_hit in enumerate(hits):
            if is_hit and idx < limit:
                self.hit_mask |= 1 << idx
                self.hit_counts[idx] += 1

    def record(
        self,
        *,
        op_tag: str | None,
        callsites: tuple[SqlCallsite, ...],
        hits: list[bool] | None,
        probe_error: str | None,
        unprobeable_ack_reason: str | None = None,
    ) -> None:
        self.unprobeable_ack_reason = (
            unprobeable_ack_reason
            if self.executions == 0
            else _merge_ack_reason(self.unprobeable_ack_reason, unprobeable_ack_reason)
        )
        self.executions += 1
        self.op_tag = _merge_opt_str(self.op_tag, op_tag)
        for cs in callsites:
            if cs not in self.callsites:
                self.callsites.append(cs)
        if probe_error is not None and probe_error not in self.probe_errors:
            self.probe_errors.append(probe_error)
        self.apply_hits(hits)

    def freeze(self, *, root_path: Path) -> SqlQueryCoverage:
        normalized = (
            replace(cs, file=_rel_posix_path(cs.file, root_path)) for cs in self.callsites
        )
        return SqlQueryCoverage(
            shape_hash=self.shape_hash,
            sql=self.sql,
            op_tag=self.op_tag,
            callsites=_canonicalize_callsites(normalized),
            branches=self.branches,
            hit_mask=self.hit_mask,
            hit_counts=tuple(self.hit_counts),
            executions=self.executions,
            unprobeable_reason=self.unprobeable_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
            probe_errors=tuple(sorted(self.probe_errors)),
            probe_sql=self.probe_sql,
            probe_timing=self.probe_timing,
            param_names=self.param_names,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _EntryMeta:
    shape_hash: str
    sql: str
    op_tag: str | None
    branches: tuple[SqlBranch, ...]
    unprobeable_reason: str | None = None
    unprobeable_ack_reason: str | None = None
    probe_sql: str | None = None
    probe_timing: str | None = None
    param_names: tuple[str, ...] | None = None


def _filter_strict_branches(
    specs: Sequence[RustBranchSpec],
    *,
    strict: bool,
    non_strict_keep: frozenset[int] | None,
) -> list[RustBranchSpec]:
    ordered = sorted(specs, key=lambda b: b.index)
    if not strict and non_strict_keep is not None:
        return [b for b in ordered if b.index in non_strict_keep]
    return ordered


def _partition_rollup_branches(
    specs: Sequence[RustBranchSpec],
) -> tuple[list[RustBranchSpec], dict[str, list[RustBranchSpec]]]:
    local_specs: list[RustBranchSpec] = []
    rollup_groups: dict[str, list[RustBranchSpec]] = {}
    for spec in specs:
        if spec.rollup_key is None:
            local_specs.append(spec)
        else:
            rollup_groups.setdefault(spec.rollup_key, []).append(spec)
    return local_specs, rollup_groups


def _project_hits(specs: Sequence[RustBranchSpec], hits: list[bool] | None) -> list[bool] | None:
    if hits is None:
        return None
    return [hits[s.index] if s.index < len(hits) else False for s in specs]


def _rollup_table_from_key(
    rollup_key: str, tables_by_key: Mapping[str, type[Table]]
) -> type[Table] | None:
    parts = rollup_key.split(":")
    if len(parts) < 2:
        return None
    table_key = parts[1]
    return tables_by_key.get(table_key) or tables_by_key.get(table_key.rsplit(".", 1)[-1])


def _normalize_rollup_specs(
    raw_specs: Sequence[RustBranchSpec],
    *,
    is_table_filter: bool,
) -> tuple[tuple[SqlBranch, ...], list[int]]:
    branches: list[SqlBranch] = []
    kept_indices: list[int] = []
    decision_map: dict[int, int] = {}
    for spec in raw_specs:
        kind = SqlBranchKind(spec.kind)
        if is_table_filter and kind is SqlBranchKind.WHERE_CLAUSE:
            continue
        if is_table_filter and kind is SqlBranchKind.JOIN_PREDICATE:
            kind = SqlBranchKind.WHERE_PREDICATE
        orig_dec = _read_int_attr(spec, "decision_id", 0)
        norm_dec = decision_map.setdefault(orig_dec, len(decision_map))
        local_idx = len(branches)
        branches.append(
            SqlBranch(
                branch_id=f"r{local_idx}:{kind.value}:{spec.outcome}",
                kind=kind,
                outcome=spec.outcome,
                sql_fragment=spec.sql_fragment,
                description=spec.description,
                decision_id=norm_dec,
            )
        )
        kept_indices.append(spec.index)
    return tuple(branches), kept_indices


def _canonical_table_filter_branches(
    tbl: type[Table], rollup_key: str
) -> tuple[SqlBranch, ...] | None:
    cached = _TABLE_FILTER_ROLLUP_CACHE.get(tbl)
    if cached is None:
        stmt = select(tbl)
        compiled = compile_statement(stmt, search_path=None)
        not_null, range_cols = extract_coverage_cols(stmt)
        probe = compiled.inspect_coverage(
            CoverageSchemaSpec(not_null_cols=not_null, range_cols=range_cols)
        )
        grouped: dict[str | None, list[RustBranchSpec]] = {}
        for spec in sorted(probe.branches, key=lambda b: b.index):
            grouped.setdefault(spec.rollup_key, []).append(spec)
        grouped.pop(None, None)
        cached = {}
        for key, specs in grouped.items():
            assert key is not None
            cached[key] = _normalize_rollup_specs(specs, is_table_filter=True)[0]
        _TABLE_FILTER_ROLLUP_CACHE[tbl] = cached
    return cached.get(rollup_key)


def _fold_rollup_hits(
    raw_hits: list[bool] | None,
    kept_indices: Sequence[int],
    canonical_len: int,
) -> list[bool] | None:
    if raw_hits is None or canonical_len == 0:
        return None
    folded = [False] * canonical_len
    for pos, orig_idx in enumerate(kept_indices):
        if orig_idx < len(raw_hits) and raw_hits[orig_idx]:
            folded[pos % canonical_len] = True
    return folded
