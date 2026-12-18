import fnmatch
import hashlib
import importlib.util
import inspect
import os
import sys
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from types import FrameType
from typing import Self
from weakref import WeakKeyDictionary, WeakSet

from pgdorm._pgdorm import (
    RustBranchSpec,
    RustCompiledQuery,
    RustCoverageProbe,
    RustPool,
    RustSession,
    RustTx,
)
from pgdorm.enums import SqlBranchKind
from pgdorm.model import Table
from pgdorm.query import (
    Executable,
    PreparedQuery,
    compile_statement,
    extract_coverage_cols,
    extract_coverage_meta,
    extract_unprobeable_ack_reason,
    registered_prepared_queries,
    select,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.runtime._sql_cov_catalog import SafeFunctionList
from pgdorm.runtime._sql_cov_report import (
    SqlBranch,
    SqlCallsite,
    SqlCoverageReport,
    SqlQueryCoverage,
    _canonicalize_callsites,
    _merge_ack_reason,
    _merge_opt_str,
    _query_sort_key,
    _rel_posix_path,
)
from pgdorm.runtime._sql_cov_schema import (
    dml_target_and_verb,
    needs_async_schema_probes,
    record_dml_schema_outcome,
    run_async_schema_probes,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CoverageSchemaSpec:
    """Schema nullability, range-column, dynamic safe-function, and strict-mode metadata."""

    not_null_cols: Sequence[tuple[str, Sequence[str]]]
    range_cols: Sequence[tuple[str, Sequence[str]]] = ()
    safe_functions: SafeFunctionList = ()
    strict: bool = False


class _CovState:
    __slots__ = ("active", "session")

    def __init__(self) -> None:
        self.active: int = 0
        self.session: SqlCoverageRecorder | None = None


_STATE = _CovState()
_SCOPED_RECORDERS: ContextVar[tuple[SqlCoverageRecorder, ...]] = ContextVar(
    "pgdorm_sql_cov_recorders", default=()
)
_PAUSED: ContextVar[bool] = ContextVar("pgdorm_sql_cov_paused", default=False)

_RUNTIME_DIR = Path(__file__).resolve().parent
_PGDORM_ROOT = os.path.realpath(str(_RUNTIME_DIR.parent))
_PLUMBING_FILES = frozenset(
    (
        *(
            os.path.realpath(str(_RUNTIME_DIR / name))
            for name in (
                "_sql_cov.py",
                "_sql_cov_catalog.py",
                "_sql_cov_report.py",
                "_sql_cov_schema.py",
                "_executors.py",
                "_keyed.py",
                "_pool.py",
                "_read_pool.py",
                "_tx.py",
                "_pipeline.py",
                "_scoped.py",
                "_shortcuts.py",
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
        grouped: dict[str, list[RustBranchSpec]] = {}
        for spec in sorted(probe.branches, key=lambda b: b.index):
            if spec.rollup_key is not None:
                grouped.setdefault(spec.rollup_key, []).append(spec)
        cached = {
            key: _normalize_rollup_specs(specs, is_table_filter=True)[0]
            for key, specs in grouped.items()
        }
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


def _drop_last_recorder(
    recorders: tuple[SqlCoverageRecorder, ...], target: SqlCoverageRecorder
) -> tuple[SqlCoverageRecorder, ...]:
    idx = len(recorders) - 1
    while idx >= 0 and recorders[idx] is not target:
        idx -= 1
    return (*recorders[:idx], *recorders[idx + 1 :]) if idx >= 0 else recorders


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
    if not patterns:
        return False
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


def _not_null_for_tables(
    tables: tuple[type[Table], ...],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    out: dict[str, tuple[str, ...]] = {}
    for tbl in tables:
        cols = table_not_null_cols(tbl)
        out.setdefault(tbl.__pg_table__, cols)
        if tbl.__pg_schema__ is not None:
            out.setdefault(f"{tbl.__pg_schema__}.{tbl.__pg_table__}", cols)
    return tuple(out.items())


def _range_cols_for_tables(
    tables: tuple[type[Table], ...],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    out: dict[str, tuple[str, ...]] = {}
    for tbl in tables:
        cols = table_range_cols(tbl)
        out.setdefault(tbl.__pg_table__, cols)
        if tbl.__pg_schema__ is not None:
            out.setdefault(f"{tbl.__pg_schema__}.{tbl.__pg_table__}", cols)
    return tuple(out.items())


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


@dataclass(frozen=True, kw_only=True, slots=True)
class _PendingProbe:
    shape_hash: str
    sql: str
    op_tag: str | None
    probe: RustCoverageProbe | None
    targets: tuple[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]], ...]
    unprobeable_ack_reason: str | None = None
    tables_by_key: Mapping[str, type[Table]] = frozendict()
    dml_table: type[Table] | None = None
    dml_verb: str | None = None
    active_role: str | None = None
    search_path: str | None = None
    non_strict_keep: frozenset[int] | None = None
    prepared: PreparedQuery[object] | None = None


class SqlCoverageRecorder:
    """Collects structural SQL AST branch coverage across executed pgdorm queries."""

    __slots__ = (
        "_capture_probe_sql",
        "_ctx_tokens",
        "_entries",
        "_exact_counts",
        "_executed_prepared",
        "_include_internal",
        "_include_unexecuted_prepared",
        "_omit",
        "_root",
        "_session_installed",
        "_source_roots",
        "_sources",
        "_strict",
    )

    def __init__(
        self,
        *,
        sources: Sequence[str] = (),
        include_internal: bool = False,
        capture_probe_sql: bool = False,
        root: Path | str | None = None,
        strict: bool = False,
        include_unexecuted_prepared: bool = False,
        exact_counts: bool = False,
        omit: Sequence[str] = (),
    ) -> None:
        self._source_roots = _resolve_source_roots(sources)
        self._sources = tuple(sources)
        self._omit = _normalize_omit_globs(omit)
        self._include_internal = include_internal
        self._capture_probe_sql = capture_probe_sql
        self._root = _norm_path(str(root)) if root is not None else _norm_path(str(Path.cwd()))
        self._strict = strict
        self._include_unexecuted_prepared = include_unexecuted_prepared
        self._exact_counts = exact_counts
        self._entries: dict[str, _MutableQueryEntry] = {}
        self._executed_prepared: WeakSet[PreparedQuery[object]] = WeakSet()
        self._ctx_tokens: list[Token[tuple[SqlCoverageRecorder, ...]]] = []
        self._session_installed: bool = False

    @classmethod
    @contextmanager
    def pause(cls) -> Generator[None]:
        """Temporarily suspend SQL branch coverage recording for the current async task."""
        tok = _PAUSED.set(True)
        try:
            yield
        finally:
            _PAUSED.reset(tok)

    def __enter__(self) -> Self:
        _STATE.active += 1
        self._ctx_tokens.append(_SCOPED_RECORDERS.set((*_SCOPED_RECORDERS.get(), self)))
        return self

    def __exit__(self, *exc: object) -> None:
        if not self._ctx_tokens:
            return
        token = self._ctx_tokens.pop()
        current = _SCOPED_RECORDERS.get()
        try:
            _SCOPED_RECORDERS.reset(token)
        finally:
            _STATE.active -= 1
        expected = _drop_last_recorder(current, self)
        if _SCOPED_RECORDERS.get() != expected:
            _SCOPED_RECORDERS.set(expected)

    def install_session(self) -> None:
        """Install this recorder as the process-wide session collector (idempotent)."""
        if self._session_installed:
            return
        if _STATE.session is not None:
            _STATE.session.uninstall_session()
        _STATE.session = self
        self._session_installed = True
        _STATE.active += 1

    def uninstall_session(self) -> None:
        """Uninstall this recorder as the process-wide session collector (idempotent)."""
        if not self._session_installed:
            return
        _STATE.session = None
        self._session_installed = False
        _STATE.active -= 1

    def reset(self) -> None:
        """Clear all recorded query shapes and branch hit counts."""
        self._entries.clear()
        self._executed_prepared.clear()

    def _collect_unexecuted_prepared(
        self, root_path: Path, seen_hashes: set[str]
    ) -> list[SqlQueryCoverage]:
        if not self._include_unexecuted_prepared:
            return []
        injected: list[SqlQueryCoverage] = []
        for pq in registered_prepared_queries():
            if pq in self._executed_prepared or pq._stmt is None or pq._def_callsite is None:
                continue
            raw_cs = pq._def_callsite
            def_cs = SqlCallsite(
                file=_norm_path(raw_cs[0]),
                line=raw_cs[1],
                function=raw_cs[2],
                is_definition=True,
            )
            if not self._matches_callsite(def_cs):
                continue
            compiled = pq._template(search_path=None)
            sh = f"{compiled.shape_hash:016x}"
            if sh in seen_hashes:
                continue
            seen_hashes.add(sh)
            not_null, range_cols = extract_coverage_cols(pq._stmt)
            probe = compiled.inspect_coverage(
                CoverageSchemaSpec(
                    not_null_cols=not_null,
                    range_cols=range_cols,
                    strict=self._strict,
                )
            )
            local_specs = [
                b for b in sorted(probe.branches, key=lambda b: b.index) if b.rollup_key is None
            ]
            branches = _convert_branches(local_specs)
            rel_cs = replace(def_cs, file=_rel_posix_path(def_cs.file, root_path))
            injected.append(
                SqlQueryCoverage(
                    shape_hash=sh,
                    sql=compiled.sql,
                    op_tag=compiled.op_tag,
                    callsites=(rel_cs,),
                    branches=branches,
                    hit_mask=0,
                    hit_counts=(0,) * len(branches),
                    executions=0,
                    unprobeable_reason=probe.unprobeable_reason,
                    unprobeable_ack_reason=extract_unprobeable_ack_reason(pq._stmt),
                    probe_sql=probe.probe_sql if self._capture_probe_sql else None,
                    probe_timing=probe.probe_timing if self._capture_probe_sql else None,
                    param_names=pq.param_names,
                )
            )
        return injected

    def report(self) -> SqlCoverageReport:
        """Snapshot an immutable `SqlCoverageReport` from recorded executions."""
        root_path = Path(self._root)
        items = [e.freeze(root_path=root_path) for e in self._entries.values()]
        seen_hashes = {q.shape_hash for q in items}
        items.extend(self._collect_unexecuted_prepared(root_path, seen_hashes))
        frozen = tuple(sorted(items, key=_query_sort_key))
        return SqlCoverageReport(queries=frozen, root=self._root if frozen else None)

    def _matches_callsite(self, cs: SqlCallsite) -> bool:
        if self._omit and _matches_omit(cs.file, Path(self._root), self._omit):
            return False
        if self._source_roots:
            return any(_is_under_root(cs.file, root) for root in self._source_roots)
        return self._include_internal or not _is_under_root(cs.file, _PGDORM_ROOT)

    def _match_callsites(
        self, caller: SqlCallsite | None, def_cs: SqlCallsite | None
    ) -> tuple[SqlCallsite, ...] | None:
        matched: list[SqlCallsite] = []
        for cs in (def_cs, caller):
            if cs is not None and self._matches_callsite(cs) and cs not in matched:
                matched.append(cs)
        if matched:
            return tuple(matched)
        if not self._source_roots and caller is None and def_cs is None:
            return ()
        return None

    def _record_entry(
        self,
        meta: _EntryMeta,
        *,
        callsites: tuple[SqlCallsite, ...],
        hits: list[bool] | None,
        probe_error: str | None,
    ) -> None:
        entry = self._entries.get(meta.shape_hash)
        if entry is None:
            entry = _MutableQueryEntry(meta)
            self._entries[meta.shape_hash] = entry
        elif entry.param_names is None and meta.param_names is not None:
            entry.param_names = meta.param_names
        entry.record(
            op_tag=meta.op_tag,
            callsites=callsites,
            hits=hits,
            probe_error=probe_error,
            unprobeable_ack_reason=meta.unprobeable_ack_reason,
        )

    def _is_saturated(self, shape_hash: str) -> bool:
        if self._exact_counts:
            return False
        entry = self._entries.get(shape_hash)
        if entry is None or not entry.is_saturated():
            return False
        for r_hash in entry.rollup_hashes:
            r_entry = self._entries.get(r_hash)
            if r_entry is None or not r_entry.is_saturated():
                return False
        return True

    def _record_saturated_exec(
        self, pending: _PendingProbe, callsites: tuple[SqlCallsite, ...]
    ) -> None:
        if pending.prepared is not None:
            self._executed_prepared.add(pending.prepared)
        entry = self._entries.get(pending.shape_hash)
        if entry is None:
            return
        entry.record(
            op_tag=pending.op_tag,
            callsites=callsites,
            hits=None,
            probe_error=None,
            unprobeable_ack_reason=pending.unprobeable_ack_reason,
        )
        for r_hash in entry.rollup_hashes:
            if (r_entry := self._entries.get(r_hash)) is not None:
                r_entry.record(op_tag=r_entry.op_tag, callsites=(), hits=None, probe_error=None)

    def _record_rollup_groups(
        self,
        pending: _PendingProbe,
        rollup_groups: Mapping[str, list[RustBranchSpec]],
        callsites: tuple[SqlCallsite, ...],
        hits: list[bool] | None,
    ) -> None:
        main_entry = self._entries.get(pending.shape_hash)
        for rollup_key, raw_group in rollup_groups.items():
            tbl = _rollup_table_from_key(rollup_key, pending.tables_by_key)
            is_tf = rollup_key.startswith("table_filter:")
            norm_branches, kept_indices = _normalize_rollup_specs(raw_group, is_table_filter=is_tf)
            canonical = (
                _canonical_table_filter_branches(tbl, rollup_key)
                if is_tf and tbl is not None
                else None
            )
            final_branches = canonical or norm_branches
            if not final_branches:
                continue
            r_cs = (
                (tcs,)
                if tbl is not None and (tcs := _table_def_callsite(tbl)) is not None
                else callsites
            )
            r_hash = _rollup_shape_hash(rollup_key)
            if main_entry is not None and r_hash not in main_entry.rollup_hashes:
                main_entry.rollup_hashes.append(r_hash)
            self._record_entry(
                _EntryMeta(
                    shape_hash=r_hash,
                    sql=f"-- {rollup_key}",
                    op_tag=rollup_key,
                    branches=final_branches,
                ),
                callsites=r_cs,
                hits=_fold_rollup_hits(hits, kept_indices, len(final_branches)),
                probe_error=None,
            )

    def _record_probe(
        self,
        pending: _PendingProbe,
        callsites: tuple[SqlCallsite, ...],
        hits: list[bool] | None,
        probe_error: str | None,
    ) -> None:
        assert pending.probe is not None
        if pending.prepared is not None:
            self._executed_prepared.add(pending.prepared)
        param_names = pending.prepared.param_names if pending.prepared is not None else None
        raw_branches = _filter_strict_branches(
            pending.probe.branches,
            strict=self._strict,
            non_strict_keep=pending.non_strict_keep,
        )
        local_specs, rollup_groups = _partition_rollup_branches(raw_branches)
        probe_sql = (
            _read_opt_str_attr(pending.probe, "probe_sql") if self._capture_probe_sql else None
        )
        probe_timing = (
            _read_opt_str_attr(pending.probe, "probe_timing") if self._capture_probe_sql else None
        )
        self._record_entry(
            _EntryMeta(
                shape_hash=pending.shape_hash,
                sql=pending.sql,
                op_tag=pending.op_tag,
                branches=_convert_branches(local_specs),
                unprobeable_reason=pending.probe.unprobeable_reason,
                unprobeable_ack_reason=pending.unprobeable_ack_reason,
                probe_sql=probe_sql,
                probe_timing=probe_timing,
                param_names=param_names,
            ),
            callsites=callsites,
            hits=_project_hits(local_specs, hits),
            probe_error=probe_error,
        )
        if rollup_groups:
            self._record_rollup_groups(pending, rollup_groups, callsites, hits)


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


def _active_recorders() -> tuple[SqlCoverageRecorder, ...]:
    if _PAUSED.get():
        return ()
    scoped = _SCOPED_RECORDERS.get()
    session = _STATE.session
    if session is None:
        return tuple(dict.fromkeys(scoped))
    return tuple(dict.fromkeys((session, *scoped)))


def prepare_query_probe(
    stmt: Executable[object] | None,
    compiled: RustCompiledQuery,
    *,
    extra_tables: tuple[type[Table], ...] = (),
    safe_functions: SafeFunctionList = (),
    caller_override: SqlCallsite | None = None,
    active_role: str | None = None,
    search_path: str | None = None,
) -> tuple[RustCompiledQuery, _PendingProbe | None]:
    """Attach a coverage probe to `compiled` when any active recorder matches the callsite."""
    active = _active_recorders()
    if not active:
        return compiled, None
    caller = caller_override if caller_override is not None else _capture_caller_callsite()
    def_cs = _extract_def_callsite(stmt)
    targets = tuple(
        (rec, cs) for rec in active if (cs := rec._match_callsites(caller, def_cs)) is not None
    )
    if not targets:
        return compiled, None
    if stmt is not None:
        not_null, range_cols, tables_by_key = extract_coverage_meta(stmt)
    else:
        not_null = _not_null_for_tables(extra_tables)
        range_cols = _range_cols_for_tables(extra_tables)
        tables_by_key = {
            f"{t.__pg_schema__}.{t.__pg_table__}" if t.__pg_schema__ else t.__pg_table__: t
            for t in extra_tables
        }
    dml_table, dml_verb = dml_target_and_verb(stmt)
    raw_prep: object = getattr(stmt, "_prepared", None)
    prepared = raw_prep if isinstance(raw_prep, PreparedQuery) else None
    shape_hash = f"{compiled.shape_hash:016x}"
    if all(rec._is_saturated(shape_hash) for rec, _ in targets):
        pending = _PendingProbe(
            shape_hash=shape_hash,
            sql=compiled.sql,
            op_tag=compiled.op_tag,
            probe=None,
            targets=targets,
            unprobeable_ack_reason=extract_unprobeable_ack_reason(stmt),
            tables_by_key=tables_by_key,
            dml_table=dml_table,
            dml_verb=dml_verb,
            active_role=active_role,
            search_path=search_path,
            prepared=prepared,
        )
        return compiled, pending
    any_strict = any(rec._strict for rec, _ in targets)
    all_strict = all(rec._strict for rec, _ in targets)
    spec = CoverageSchemaSpec(
        not_null_cols=not_null,
        range_cols=range_cols,
        safe_functions=safe_functions,
        strict=any_strict,
    )
    probed_q, probe = compiled.attach_coverage_probe(spec)
    non_strict_keep: frozenset[int] | None = None
    if any_strict and not all_strict and probe.unprobeable_reason is None:
        base_probe = compiled.inspect_coverage(replace(spec, strict=False))
        base_keys = {(b.kind, b.outcome, b.sql_fragment) for b in base_probe.branches}
        non_strict_keep = frozenset(
            b.index for b in probe.branches if (b.kind, b.outcome, b.sql_fragment) in base_keys
        )
    pending = _PendingProbe(
        shape_hash=shape_hash,
        sql=compiled.sql,
        op_tag=compiled.op_tag,
        probe=probe,
        targets=targets,
        unprobeable_ack_reason=extract_unprobeable_ack_reason(stmt),
        tables_by_key=tables_by_key,
        dml_table=dml_table,
        dml_verb=dml_verb,
        active_role=active_role,
        search_path=search_path,
        non_strict_keep=non_strict_keep,
        prepared=prepared,
    )
    return probed_q, pending


def _record_schema_rollup(
    pending: _PendingProbe,
    tbl: type[Table],
    rollup_key: str,
    branches: tuple[SqlBranch, ...],
    hits: list[bool],
) -> None:
    meta = _EntryMeta(
        shape_hash=_rollup_shape_hash(rollup_key),
        sql=f"-- {rollup_key}",
        op_tag=rollup_key,
        branches=branches,
    )
    table_cs = _table_def_callsite(tbl)
    for rec, callsites in pending.targets:
        r_cs = (table_cs,) if table_cs is not None else callsites
        rec._record_entry(meta, callsites=r_cs, hits=hits, probe_error=None)


def finish_probe(pending: _PendingProbe, *, rows_affected: int | None = None) -> None:
    """Drain probe results from Rust and fan out to all matching active recorders."""
    if pending.probe is None:
        for rec, callsites in pending.targets:
            rec._record_saturated_exec(pending, callsites)
    else:
        hits, probe_error = pending.probe.take_result()
        for rec, callsites in pending.targets:
            rec._record_probe(pending, callsites, hits, probe_error)
    record_dml_schema_outcome(
        dml_table=pending.dml_table,
        dml_verb=pending.dml_verb,
        active_role=pending.active_role,
        rows_affected=rows_affected,
        exc=None,
        record_rollup=lambda tbl, rk, br, h: _record_schema_rollup(pending, tbl, rk, br, h),
    )


def finish_probe_if_completed(pending: _PendingProbe, *, exc: Exception | None = None) -> None:
    """Drain salvaged probe results after an exception only when a probe actually completed."""
    if pending.probe is not None:
        hits, probe_error = pending.probe.take_result()
        if hits is not None or probe_error is not None:
            for rec, callsites in pending.targets:
                rec._record_probe(pending, callsites, hits, probe_error)
    if exc is not None:
        record_dml_schema_outcome(
            dml_table=pending.dml_table,
            dml_verb=pending.dml_verb,
            active_role=pending.active_role,
            rows_affected=None,
            exc=exc,
            record_rollup=lambda tbl, rk, br, h: _record_schema_rollup(pending, tbl, rk, br, h),
        )


async def finish_schema_probes(
    rust: RustPool | RustTx | RustSession, pending: _PendingProbe
) -> None:
    """Silently probe partial Exclude predicates and branching Generated columns when present."""
    if not needs_async_schema_probes(pending.dml_table, pending.dml_verb, pending.tables_by_key):
        return
    await run_async_schema_probes(
        rust,
        dml_table=pending.dml_table,
        dml_verb=pending.dml_verb,
        tables_by_key=pending.tables_by_key,
        search_path=pending.search_path,
        record_rollup=lambda tbl, rk, br, h: _record_schema_rollup(pending, tbl, rk, br, h),
    )


def inspect_coverage(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
    safe_functions: Sequence[str] = (),
    strict: bool = False,
) -> SqlQueryCoverage:
    """Statically inspect a query's SQL AST coverage plan without touching PostgreSQL."""
    if isinstance(stmt, PreparedQuery):
        compiled = stmt._template(search_path=search_path)
        assert stmt._stmt is not None
        inner_stmt: Executable[object] = stmt._stmt
    else:
        compiled = compile_statement(stmt, search_path=search_path)
        inner_stmt = stmt
    not_null, range_cols = extract_coverage_cols(inner_stmt)
    spec = CoverageSchemaSpec(
        not_null_cols=not_null,
        range_cols=range_cols,
        safe_functions=tuple((fn, "scalar") for fn in safe_functions),
        strict=strict,
    )
    probe = compiled.inspect_coverage(spec)
    branches = _convert_branches(probe.branches)
    return SqlQueryCoverage(
        shape_hash=f"{compiled.shape_hash:016x}",
        sql=compiled.sql,
        op_tag=compiled.op_tag,
        branches=branches,
        hit_mask=0,
        hit_counts=(0,) * len(branches),
        executions=0,
        unprobeable_reason=probe.unprobeable_reason,
        unprobeable_ack_reason=extract_unprobeable_ack_reason(inner_stmt),
        probe_sql=probe.probe_sql,
        probe_timing=probe.probe_timing,
    )
