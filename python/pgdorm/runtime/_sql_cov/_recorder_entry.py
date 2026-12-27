"""Mutable query coverage entry, callsite capture, and `inspect_coverage()` helper."""

import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

from pgdorm.enums import SqlBranchKind
from pgdorm.query._internal import (
    compile_statement,
    extract_coverage_cols,
    extract_unprobeable_ack_reason,
)
from pgdorm.runtime._sql_cov._report_merge import _canonicalize_callsites, _merge_ack_fail_closed
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlCallsite,
    SqlQueryCoverage,
    _normalize_path_posix,
)
from pgdorm.runtime._sql_cov._sql_cov import CoverageSchemaSpec, _path_in_root

_PGDORM_PKG_ROOT = Path(__file__).resolve().parents[2]
_PLUMBING_DIRS = (
    _PGDORM_PKG_ROOT / "runtime",
    _PGDORM_PKG_ROOT / "query",
    _PGDORM_PKG_ROOT / "model",
)
_PLUMBING_FILES = frozenset(
    {
        "_keyed.py",
        "_read_executor.py",
        "_write_executor.py",
        "_pipeline.py",
        "_tx.py",
        "_pool.py",
        "_probe_runner.py",
        "_recorder.py",
        "_recorder_entry.py",
    }
)
_TESTING_PLUMBING_FILES = frozenset(
    {
        "__init__.py",
        "_assertions.py",
        "_fixtures.py",
        "_pytest_plugin.py",
        "_rls_cov.py",
    }
)
_TESTING_DIR = _PGDORM_PKG_ROOT / "testing"
_ATTRIBUTABLE_PKG_DIRS = (
    _TESTING_DIR,
    _PGDORM_PKG_ROOT / "migrate",
    _PGDORM_PKG_ROOT / "codegraph",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _EntryMeta:
    shape_hash: str
    sql: str
    op_tag: str | None
    branches: tuple[SqlBranch, ...]
    unprobeable_reason: str | None
    unprobeable_ack_reason: str | None = None
    probe_sql: str | None = None
    probe_timing: str | None = None
    param_names: tuple[str, ...] | None = None


class _MutableQueryEntry:
    __slots__ = (
        "_seen_exec",
        "callsites",
        "executions",
        "hit_counts",
        "hit_mask",
        "meta",
        "op_tag",
        "probe_errors",
        "probe_sql",
        "probe_timing",
        "rollup_hashes",
        "unprobeable_ack_reason",
    )

    def __init__(self, meta: _EntryMeta) -> None:
        self.meta = meta
        self.op_tag = meta.op_tag
        self.unprobeable_ack_reason = meta.unprobeable_ack_reason
        self.hit_mask = 0
        self.hit_counts: list[int] = [0] * len(meta.branches)
        self.executions = 0
        self.callsites: list[SqlCallsite] = []
        self.probe_errors: list[str] = []
        self.probe_sql = meta.probe_sql
        self.probe_timing = meta.probe_timing
        self.rollup_hashes: list[str] = []
        self._seen_exec = False

    def _apply_hits(self, hits: Sequence[bool] | None) -> None:
        if hits is None or self.meta.unprobeable_reason is not None:
            return
        for idx, hit in enumerate(hits):
            if hit and idx < len(self.hit_counts):
                self.hit_mask |= 1 << idx
                self.hit_counts[idx] += 1

    def record(
        self,
        *,
        op_tag: str | None,
        callsites: Sequence[SqlCallsite],
        hits: Sequence[bool] | None,
        probe_error: str | None,
        unprobeable_ack_reason: str | None = None,
        probe_sql: str | None = None,
        probe_timing: str | None = None,
        count_execution: bool = True,
    ) -> None:
        if op_tag is not None and self.op_tag is None:
            self.op_tag = op_tag
        self.unprobeable_ack_reason = (
            _merge_ack_fail_closed(self.unprobeable_ack_reason, unprobeable_ack_reason)
            if self._seen_exec
            else unprobeable_ack_reason
        )
        self._seen_exec = True
        self.probe_sql = self.probe_sql or probe_sql
        self.probe_timing = self.probe_timing or probe_timing
        self.callsites.extend(callsites)
        if count_execution:
            self.executions += 1
        self._apply_hits(hits)
        if probe_error is not None and probe_error not in self.probe_errors:
            self.probe_errors.append(probe_error)

    def is_fully_covered(self) -> bool:
        n = len(self.meta.branches)
        if self.meta.unprobeable_reason is not None or n == 0:
            return True
        return (self.hit_mask & ((1 << n) - 1)) == ((1 << n) - 1)

    def freeze(self, *, root_path: Path | None = None) -> SqlQueryCoverage:
        callsites = (
            [
                SqlCallsite(
                    file=_normalize_path_posix(cs.file, root_path),
                    line=cs.line,
                    function=cs.function,
                    is_definition=cs.is_definition,
                )
                for cs in self.callsites
            ]
            if root_path is not None
            else self.callsites
        )
        return SqlQueryCoverage(
            shape_hash=self.meta.shape_hash,
            sql=self.meta.sql,
            op_tag=self.op_tag,
            callsites=_canonicalize_callsites(callsites),
            branches=self.meta.branches,
            hit_mask=self.hit_mask,
            hit_counts=tuple(self.hit_counts),
            executions=self.executions,
            unprobeable_reason=self.meta.unprobeable_reason,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
            probe_errors=tuple(sorted(set(self.probe_errors))),
            probe_sql=self.probe_sql,
            probe_timing=self.probe_timing,
            param_names=self.meta.param_names,
        )


def _table_def_callsite(tbl_cls: type[object]) -> SqlCallsite | None:
    loc = getattr(tbl_cls, "__pg_source_location__", None)
    if not isinstance(loc, tuple):
        return None
    if len(loc) == 2:
        file_path, lineno = loc
        fn = getattr(tbl_cls, "__name__", "<table_def>")
    elif len(loc) == 3:
        file_path, lineno, fn = loc
    else:
        return None
    if isinstance(file_path, str) and isinstance(lineno, int) and isinstance(fn, str):
        return SqlCallsite(
            file=str(Path(file_path).resolve()), line=lineno, function=fn, is_definition=True
        )
    return None


def _is_plumbing_frame(file_path: Path) -> bool:
    if any(_path_in_root(file_path, pdir, True) for pdir in _PLUMBING_DIRS):
        return True
    return _path_in_root(file_path, _TESTING_DIR, True) and (
        file_path.name in _TESTING_PLUMBING_FILES
    )


def _is_attributable_frame(resolved: Path) -> bool:
    if not _path_in_root(resolved, _PGDORM_PKG_ROOT, True):
        return True
    return any(_path_in_root(resolved, d, True) for d in _ATTRIBUTABLE_PKG_DIRS)


def capture_callsite() -> SqlCallsite | None:
    frame: FrameType | None = sys._getframe(1)
    fallback: SqlCallsite | None = None
    while frame is not None:
        raw_file = frame.f_code.co_filename
        if raw_file and not raw_file.startswith("<"):
            resolved = Path(raw_file).resolve()
            if not _is_plumbing_frame(resolved):
                cs = SqlCallsite(
                    file=str(resolved), line=frame.f_lineno, function=frame.f_code.co_name
                )
                if _is_attributable_frame(resolved):
                    return cs
                if fallback is None:
                    fallback = cs
        frame = frame.f_back
    return fallback


def _probe_specs_to_branches(probe: object) -> tuple[SqlBranch, ...]:
    ordered = sorted(getattr(probe, "branches", ()), key=lambda b: b.index)
    return tuple(
        SqlBranch(
            branch_id=str(b.branch_id),
            kind=SqlBranchKind(b.kind) if not isinstance(b.kind, SqlBranchKind) else b.kind,
            outcome=str(b.outcome),
            sql_fragment=str(b.sql_fragment),
            description=str(b.description),
            decision_id=int(getattr(b, "decision_id", 0)),
        )
        for b in ordered
    )


def inspect_coverage(
    stmt: object,
    *,
    search_path: str | None = None,
    safe_functions: Sequence[str] = (),
    strict: bool = False,
) -> SqlQueryCoverage:
    param_names: tuple[str, ...] | None = None
    tpl_fn = getattr(stmt, "_template", None)
    if callable(tpl_fn):
        pnames = getattr(stmt, "param_names", None)
        param_names = tuple(pnames) if pnames is not None else None
    compiled = compile_statement(stmt, search_path=search_path)  # ty: ignore[invalid-argument-type]
    not_null, range_cols = extract_coverage_cols(stmt)
    safe_pairs = tuple((fn.lower(), "scalar") for fn in safe_functions)
    spec = CoverageSchemaSpec(
        not_null_cols=not_null,
        range_cols=range_cols,
        safe_functions=safe_pairs,
        strict=strict,
    )
    prepared = compiled.inspect_coverage(spec)
    branches = _probe_specs_to_branches(prepared)
    ack = extract_unprobeable_ack_reason(stmt)
    return SqlQueryCoverage(
        shape_hash=f"{compiled.shape_hash:016x}",
        sql=compiled.sql,
        op_tag=compiled.op_tag,
        branches=branches,
        hit_mask=0,
        hit_counts=(0,) * len(branches),
        executions=0,
        unprobeable_reason=getattr(prepared, "unprobeable_reason", None),
        unprobeable_ack_reason=ack,
        probe_sql=getattr(prepared, "probe_sql", None),
        probe_timing=getattr(prepared, "probe_timing", None),
        param_names=param_names,
    )


__all__ = [
    "_PGDORM_PKG_ROOT",
    "_PLUMBING_FILES",
    "_EntryMeta",
    "_MutableQueryEntry",
    "_probe_specs_to_branches",
    "_table_def_callsite",
    "capture_callsite",
    "inspect_coverage",
]
