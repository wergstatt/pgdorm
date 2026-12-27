"""Core runtime configuration, ContextVar state, and rollup helpers for SQL branch coverage."""

import fnmatch
import importlib.machinery
import importlib.util
from collections.abc import Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pgdorm.enums import SqlBranchKind
from pgdorm.runtime._sql_cov._report_model import SqlBranch, SqlCallsite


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
    root: Path | str | None = None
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
        probe: object | None,
        shape_hash: str,
        sql: str,
        op_tag: str | None,
        targets: tuple[tuple[_RecorderTarget, tuple[SqlCallsite, ...]], ...],
        unprobeable_ack_reason: str | None = None,
        extras: _PendingExtras = _EMPTY_EXTRAS,
    ) -> None:
        self.probe = probe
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


def _matches_omit(file_str: str, omit: tuple[str, ...], root_path: Path | None) -> bool:
    if not omit:
        return False
    p = Path(file_str)
    posix_full = p.as_posix()
    rel_posix = posix_full
    if root_path is not None and p.is_absolute():
        try:
            rel_posix = p.resolve().relative_to(root_path).as_posix()
        except ValueError:
            rel_posix = p.resolve().as_posix()
    for pat in omit:
        if (
            fnmatch.fnmatch(rel_posix, pat)
            or fnmatch.fnmatch(posix_full, pat)
            or fnmatch.fnmatch(p.name, pat)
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
    specs: Sequence[object], *, is_table_filter: bool
) -> tuple[tuple[SqlBranch, ...], list[int]]:
    branches: list[SqlBranch] = []
    kept_indices: list[int] = []
    for sp in specs:
        raw_kind = getattr(sp, "kind", None)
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
                outcome=str(getattr(sp, "outcome", "")),
                sql_fragment=str(getattr(sp, "sql_fragment", "")),
                description=str(getattr(sp, "description", "")),
                decision_id=int(getattr(sp, "decision_id", 0)),
            )
        )
        kept_indices.append(int(getattr(sp, "index", 0)))
    return tuple(branches), kept_indices


def _fold_rollup_hits(
    hits: Sequence[bool] | None, kept_indices: Sequence[int], expected_len: int
) -> list[bool] | None:
    if hits is None or expected_len <= 0:
        return None
    return [bool(hits[idx]) if idx < len(hits) else False for idx in kept_indices[:expected_len]]


__all__ = [
    "_PAUSED",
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
]
