"""`SqlCoverageRecorder` lifecycle, callsite attribution, saturation skip, and report assembly."""

import hashlib
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import Token
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import FrameType
from typing import Self

from pgdorm.enums import SqlBranchKind
from pgdorm.model import TableInfo
from pgdorm.query import Executable, PreparedQuery
from pgdorm.query._internal import (
    BranchSpec,
    PreparedProbe,
    compile_statement,
    extract_coverage_cols,
    extract_unprobeable_ack_reason,
    registered_prepared_queries,
)
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlCallsite,
    SqlQueryCoverage,
    _canonicalize_callsites,
    _merge_ack_fail_closed,
    _normalize_path_posix,
)
from pgdorm.runtime._sql_cov._sql_cov import (
    _PAUSED,
    _SCOPED_RECORDERS,
    _STATE,
    CoverageSchemaSpec,
    SqlCoverageConfig,
    _fold_rollup_hits,
    _matches_omit,
    _normalize_rollup_specs,
    _path_in_root,
    _PendingProbe,
    _resolve_source_roots,
    _rollup_table_from_key,
    _validate_str_seq,
)
from pgdorm.runtime._sql_cov._sql_cov_report import SqlCoverageReport

_PGDORM_PKG_ROOT = Path(__file__).resolve().parents[2]

_PLUMBING_DIRS = (
    _PGDORM_PKG_ROOT / "runtime",
    _PGDORM_PKG_ROOT / "query",
    _PGDORM_PKG_ROOT / "model",
)

_TESTING_PLUMBING_FILES = frozenset(
    {
        "__init__.py",
        "_assertions.py",
        "_pytest_plugin.py",
        "_rls_cov.py",
        "_rollback.py",
        "_wire_assert.py",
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
    meta = TableInfo.try_of(tbl_cls)
    loc = meta.source_location if meta is not None else None
    if not isinstance(loc, tuple):
        return None
    if len(loc) == 2:
        file_path, lineno = loc
        fn: object = tbl_cls.__name__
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


@lru_cache(maxsize=512)
def _classify_co_filename(raw_file: str, cwd: str) -> tuple[bool, bool, str]:
    resolved = (Path(cwd) / raw_file).resolve() if cwd else Path(raw_file).resolve()
    if _is_plumbing_frame(resolved):
        return True, False, ""
    return False, _is_attributable_frame(resolved), str(resolved)


def _classify_frame_file(raw_file: str) -> tuple[bool, bool, str]:
    cwd = "" if Path(raw_file).is_absolute() else str(Path.cwd())
    return _classify_co_filename(raw_file, cwd)


def capture_callsite() -> SqlCallsite | None:
    frame: FrameType | None = sys._getframe(1)
    fallback: SqlCallsite | None = None
    while frame is not None:
        raw_file = frame.f_code.co_filename
        if raw_file and not raw_file.startswith("<"):
            is_plumbing, is_attr, resolved_str = _classify_frame_file(raw_file)
            if not is_plumbing:
                cs = SqlCallsite(
                    file=resolved_str, line=frame.f_lineno, function=frame.f_code.co_name
                )
                if is_attr:
                    return cs
                if fallback is None:
                    fallback = cs
        frame = frame.f_back
    return fallback


def _probe_specs_to_branches(probe: PreparedProbe) -> tuple[SqlBranch, ...]:
    ordered = sorted(probe.branches, key=lambda b: b.index)
    return tuple(
        SqlBranch(
            branch_id=str(b.branch_id),
            kind=SqlBranchKind(b.kind) if not isinstance(b.kind, SqlBranchKind) else b.kind,
            outcome=str(b.outcome),
            sql_fragment=str(b.sql_fragment),
            description=str(b.description),
            decision_id=int(b.decision_id),
        )
        for b in ordered
    )


def inspect_coverage(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
    safe_functions: Sequence[str] = (),
    strict: bool = False,
) -> SqlQueryCoverage:
    param_names: tuple[str, ...] | None = (
        tuple(stmt.param_names) if isinstance(stmt, PreparedQuery) else None
    )
    compiled = compile_statement(stmt, search_path=search_path)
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
        unprobeable_reason=prepared.unprobeable_reason,
        unprobeable_ack_reason=ack,
        probe_sql=prepared.probe_sql,
        probe_timing=prepared.probe_timing,
        param_names=param_names,
    )


_DEFAULT_CONFIG = SqlCoverageConfig()

_STRICT_ONLY_KINDS = frozenset(
    {
        SqlBranchKind.LIMIT_OFFSET,
        SqlBranchKind.DISTINCT_OUTCOME,
        SqlBranchKind.ARRAY_PRED_OUTCOME,
    }
)


def _relativize_callsite(cs: SqlCallsite, root_path: Path | None) -> SqlCallsite:
    if root_path is None:
        return cs
    return SqlCallsite(
        file=_normalize_path_posix(cs.file, root_path),
        line=cs.line,
        function=cs.function,
        is_definition=cs.is_definition,
    )


def _is_strict_only_branch(branch: SqlBranch) -> bool:
    if branch.kind in _STRICT_ONLY_KINDS:
        return True
    return branch.kind is SqlBranchKind.JOIN_MATCH and branch.sql_fragment.startswith("JOIN ")


def _filter_non_strict(
    branches: tuple[SqlBranch, ...],
    hits: Sequence[bool] | None,
) -> tuple[tuple[SqlBranch, ...], Sequence[bool] | None]:
    if not any(_is_strict_only_branch(b) for b in branches):
        return branches, hits
    keep_idx = [i for i, b in enumerate(branches) if not _is_strict_only_branch(b)]
    filt_branches = tuple(branches[i] for i in keep_idx)
    if hits is None:
        return filt_branches, None
    return filt_branches, [bool(hits[i]) if i < len(hits) else False for i in keep_idx]


def _strip_rollup_branches(
    probe: PreparedProbe,
    branches: tuple[SqlBranch, ...],
    hits: Sequence[bool] | None,
) -> tuple[tuple[SqlBranch, ...], Sequence[bool] | None]:
    raw_specs = sorted(probe.branches, key=lambda b: b.index)
    if not any(sp.rollup_key for sp in raw_specs):
        return branches, hits
    rollup_ids = {str(sp.branch_id) for sp in raw_specs if sp.rollup_key}
    keep_idx = [i for i, b in enumerate(branches) if b.branch_id not in rollup_ids]
    filt_branches = tuple(branches[i] for i in keep_idx)
    if hits is None:
        return filt_branches, None
    return filt_branches, [bool(hits[i]) if i < len(hits) else False for i in keep_idx]


def _collect_rollup_groups(probe: PreparedProbe) -> dict[str, list[BranchSpec]]:
    rollup_groups: dict[str, list[BranchSpec]] = {}
    for sp in probe.branches:
        rkey = sp.rollup_key
        if isinstance(rkey, str) and rkey:
            rollup_groups.setdefault(rkey, []).append(sp)
    return rollup_groups


class SqlCoverageRecorder:
    """Zero-overhead-when-off collector for structural SQL AST branch coverage."""

    _inspect_coverage = staticmethod(inspect_coverage)

    def __init__(self, config: SqlCoverageConfig = _DEFAULT_CONFIG) -> None:
        if not isinstance(config, SqlCoverageConfig):
            raise TypeError(
                "SqlCoverageRecorder expects a SqlCoverageConfig instance, "
                f"got {type(config).__name__}"
            )
        self._sources = _validate_str_seq(config.sources, "sources")
        self._omit = _validate_str_seq(config.omit, "omit")
        self._source_roots = _resolve_source_roots(self._sources)
        self._include_internal = bool(config.include_internal)
        self._capture_probe_sql = bool(config.capture_probe_sql)
        self._root_path: Path | None = (
            Path(config.root).resolve() if config.root is not None else None
        )
        self._root: str | None = str(self._root_path) if self._root_path is not None else None
        self._strict = bool(config.strict)
        self._include_unexecuted_prepared = bool(config.include_unexecuted_prepared)
        self._exact_counts = bool(config.exact_counts)
        self._entries: dict[str, _MutableQueryEntry] = {}
        self._executed_prepared: set[tuple[str, int, str, tuple[str, ...]]] = set()
        self._tokens: list[Token[tuple[object, ...]]] = []

    @classmethod
    @contextmanager
    def pause(cls) -> Generator[None]:
        token = _PAUSED.set(_PAUSED.get() + 1)
        try:
            yield
        finally:
            _PAUSED.reset(token)

    def __enter__(self) -> Self:
        current = _SCOPED_RECORDERS.get()
        token = _SCOPED_RECORDERS.set((*current, self))
        self._tokens.append(token)
        _STATE.active += 1
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        if not self._tokens:
            return
        token = self._tokens.pop()
        _STATE.active = max(0, _STATE.active - 1)
        current = _SCOPED_RECORDERS.get()
        _SCOPED_RECORDERS.reset(token)
        if current and current[-1] is self and _SCOPED_RECORDERS.get() == current[:-1]:
            return
        if self in current:
            idx = len(current) - 1 - current[::-1].index(self)
            _SCOPED_RECORDERS.set(current[:idx] + current[idx + 1 :])
        else:
            _SCOPED_RECORDERS.set(current)

    def install_session(self) -> None:
        if _STATE.session is self:
            return
        if _STATE.session is not None:
            _STATE.active = max(0, _STATE.active - 1)
        _STATE.session = self
        _STATE.active += 1

    def uninstall_session(self) -> None:
        if _STATE.session is not self:
            return
        _STATE.session = None
        _STATE.active = max(0, _STATE.active - 1)

    def reset(self) -> None:
        self._entries.clear()
        self._executed_prepared.clear()

    def _matches_callsite(self, cs: SqlCallsite) -> bool:
        if _matches_omit(cs.file, self._omit, self._root_path):
            return False
        resolved = Path(cs.file).resolve()
        if self._sources:
            return any(_path_in_root(resolved, root, is_dir) for root, is_dir in self._source_roots)
        return not (not self._include_internal and _path_in_root(resolved, _PGDORM_PKG_ROOT, True))

    def _match_callsites(
        self, call_cs: SqlCallsite | None, def_cs: SqlCallsite | None
    ) -> tuple[SqlCallsite, ...] | None:
        matched: list[SqlCallsite] = []
        if def_cs is not None and self._matches_callsite(def_cs):
            matched.append(def_cs)
        if call_cs is not None and self._matches_callsite(call_cs):
            matched.append(call_cs)
        if matched:
            return _canonicalize_callsites(matched)
        if self._sources:
            return None
        if call_cs is None and def_cs is None:
            return ()
        return None

    def _is_saturated(self, shape_hash: str) -> bool:
        if self._exact_counts:
            return False
        entry = self._entries.get(shape_hash)
        if entry is None or entry.executions == 0 or not entry.is_fully_covered():
            return False
        for rhash in entry.rollup_hashes:
            rentry = self._entries.get(rhash)
            if rentry is None or not rentry.is_fully_covered():
                return False
        return True

    def _track_prepared_exec(self, pending: _PendingProbe) -> None:
        if pending.param_names is not None and pending.def_callsite is not None:
            cs = pending.def_callsite
            self._executed_prepared.add(
                (str(Path(cs.file).resolve()), cs.line, cs.function, pending.param_names)
            )

    def _record_saturated_exec(
        self, pending: _PendingProbe, callsites: tuple[SqlCallsite, ...]
    ) -> None:
        entry = self._entries.get(pending.shape_hash)
        if entry is None:
            return
        entry.executions += 1
        entry.callsites.extend(callsites)
        for rhash in entry.rollup_hashes:
            rentry = self._entries.get(rhash)
            if rentry is not None:
                rentry.executions += 1
        self._track_prepared_exec(pending)

    def _record_rollup_groups(
        self,
        pending: _PendingProbe,
        groups: dict[str, list[BranchSpec]],
        callsites: tuple[SqlCallsite, ...],
        hits: Sequence[bool] | None,
    ) -> None:
        main_entry = self._entries.get(pending.shape_hash)
        for rkey, specs in groups.items():
            is_tf = rkey.startswith("table_filter:")
            branches, kept = _normalize_rollup_specs(specs, is_table_filter=is_tf)
            if not branches:
                continue
            rhash = hashlib.sha256(rkey.encode("utf-8")).hexdigest()[:16]
            if main_entry is not None and rhash not in main_entry.rollup_hashes:
                main_entry.rollup_hashes.append(rhash)
            tbl_cls = _rollup_table_from_key(rkey, pending.rollup_tables)
            tbl_cs = _table_def_callsite(tbl_cls) if tbl_cls is not None else None
            rcallsites = (tbl_cs,) if tbl_cs is not None else callsites
            folded = _fold_rollup_hits(hits, kept, len(branches))
            self.record_rollup_direct(
                rollup_key=rkey,
                branches=branches,
                callsites=rcallsites,
                hits=folded,
            )

    def record_rollup_direct(
        self,
        *,
        rollup_key: str,
        branches: tuple[SqlBranch, ...],
        callsites: tuple[SqlCallsite, ...],
        hits: Sequence[bool] | None,
    ) -> None:
        rhash = hashlib.sha256(rollup_key.encode("utf-8")).hexdigest()[:16]
        entry = self._entries.get(rhash)
        if entry is None:
            entry = _MutableQueryEntry(
                _EntryMeta(
                    shape_hash=rhash,
                    sql=f"-- {rollup_key}",
                    op_tag=rollup_key,
                    branches=branches,
                    unprobeable_reason=None,
                )
            )
            self._entries[rhash] = entry
        entry.record(op_tag=rollup_key, callsites=callsites, hits=hits, probe_error=None)

    def _record_probe(
        self,
        pending: _PendingProbe,
        callsites: tuple[SqlCallsite, ...],
        hits: Sequence[bool] | None,
        probe_error: str | None,
    ) -> None:
        probe = pending.probe
        raw_hits = hits
        branches = _probe_specs_to_branches(probe) if probe is not None else ()
        if probe is not None and branches:
            branches, hits = _strip_rollup_branches(probe, branches, hits)
        if not self._strict and branches:
            branches, hits = _filter_non_strict(branches, hits)
        unp_reason = probe.unprobeable_reason if probe is not None else None
        probe_sql = probe.probe_sql if self._capture_probe_sql and probe is not None else None
        probe_timing = probe.probe_timing if self._capture_probe_sql and probe is not None else None
        entry = self._entries.get(pending.shape_hash)
        if entry is None:
            entry = _MutableQueryEntry(
                _EntryMeta(
                    shape_hash=pending.shape_hash,
                    sql=pending.sql,
                    op_tag=pending.op_tag,
                    branches=branches,
                    unprobeable_reason=unp_reason,
                    unprobeable_ack_reason=pending.unprobeable_ack_reason,
                    probe_sql=probe_sql,
                    probe_timing=probe_timing,
                    param_names=pending.param_names,
                )
            )
            self._entries[pending.shape_hash] = entry
        entry.record(
            op_tag=pending.op_tag,
            callsites=callsites,
            hits=hits,
            probe_error=probe_error,
            unprobeable_ack_reason=pending.unprobeable_ack_reason,
            probe_sql=probe_sql,
            probe_timing=probe_timing,
        )
        self._track_prepared_exec(pending)
        if probe is not None and (rollup_groups := _collect_rollup_groups(probe)):
            self._record_rollup_groups(pending, rollup_groups, callsites, raw_hits)

    def _collect_unexecuted_prepared(self) -> list[SqlQueryCoverage]:
        if not self._include_unexecuted_prepared:
            return []
        out: list[SqlQueryCoverage] = []
        seen_hashes = set(self._entries)
        for pq in registered_prepared_queries():
            raw_cs = pq._cov_def_callsite
            if not isinstance(raw_cs, tuple) or len(raw_cs) != 3:
                continue
            def_cs = SqlCallsite(
                file=str(Path(raw_cs[0]).resolve()),
                line=int(raw_cs[1]),
                function=str(raw_cs[2]),
                is_definition=True,
            )
            if not self._matches_callsite(def_cs):
                continue
            pnames = tuple(pq.param_names)
            if (def_cs.file, def_cs.line, def_cs.function, pnames) in self._executed_prepared:
                continue
            inspected = inspect_coverage(pq, strict=self._strict)
            if inspected.shape_hash in seen_hashes:
                continue
            seen_hashes.add(inspected.shape_hash)
            out_cs = _relativize_callsite(def_cs, self._root_path)
            out.append(
                SqlQueryCoverage(
                    shape_hash=inspected.shape_hash,
                    sql=inspected.sql,
                    op_tag=inspected.op_tag,
                    callsites=(out_cs,),
                    branches=inspected.branches,
                    hit_mask=0,
                    hit_counts=(0,) * len(inspected.branches),
                    executions=0,
                    unprobeable_reason=inspected.unprobeable_reason,
                    unprobeable_ack_reason=inspected.unprobeable_ack_reason,
                    probe_sql=inspected.probe_sql if self._capture_probe_sql else None,
                    probe_timing=inspected.probe_timing if self._capture_probe_sql else None,
                    param_names=pnames,
                )
            )
        return out

    def report(self) -> SqlCoverageReport:
        frozen = [
            entry.freeze(root_path=self._root_path)
            for entry in sorted(self._entries.values(), key=lambda e: e.meta.shape_hash)
        ]
        unexec = self._collect_unexecuted_prepared()
        all_queries = tuple(sorted((*frozen, *unexec), key=lambda q: q.shape_hash))
        return SqlCoverageReport(queries=all_queries, root=self._root)


__all__ = [
    "_PGDORM_PKG_ROOT",
    "CoverageSchemaSpec",
    "SqlCoverageRecorder",
    "_EntryMeta",
    "_MutableQueryEntry",
    "_probe_specs_to_branches",
    "_table_def_callsite",
    "capture_callsite",
    "inspect_coverage",
]
