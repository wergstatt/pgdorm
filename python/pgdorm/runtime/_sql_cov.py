import importlib.util
import os
import sys
from collections.abc import Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from pathlib import Path
from types import FrameType
from typing import Self

from pgdorm._pgdorm import RustBranchSpec, RustCompiledQuery, RustCoverageProbe
from pgdorm.enums import SqlBranchKind, Volatility
from pgdorm.model import Table
from pgdorm.query import (
    Executable,
    PreparedQuery,
    compile_statement,
    extract_coverage_cols,
    extract_unprobeable_ack_reason,
    table_not_null_cols,
    table_range_cols,
)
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
lazy from pgdorm.routine import registered_functions


@dataclass(frozen=True, kw_only=True, slots=True)
class UserFuncSpec:
    """Declared `@pg.function` volatility and nullability metadata for coverage probes."""

    name: str
    volatility: Volatility
    strict: bool
    returns_nullable: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class CoverageSchemaSpec:
    """Schema nullability and user `@pg.function` metadata passed to Rust coverage compilation."""

    not_null_cols: Sequence[tuple[str, Sequence[str]]]
    safe_funcs: Sequence[UserFuncSpec | str] = ()
    range_cols: Sequence[tuple[str, Sequence[str]]] = ()


class _CovState:
    __slots__ = ("active", "session")

    def __init__(self) -> None:
        self.active: int = 0
        self.session: SqlCoverageRecorder | None = None


_STATE = _CovState()
_SCOPED_RECORDERS: ContextVar[tuple[SqlCoverageRecorder, ...]] = ContextVar(
    "pgdorm_sql_cov_recorders", default=()
)

_RUNTIME_DIR = Path(__file__).resolve().parent
_PGDORM_ROOT = os.path.realpath(str(_RUNTIME_DIR.parent))
_PLUMBING_FILES = frozenset(
    (
        *(
            os.path.realpath(str(_RUNTIME_DIR / name))
            for name in (
                "_sql_cov.py",
                "_sql_cov_report.py",
                "_executors.py",
                "_pool.py",
                "_read_pool.py",
                "_tx.py",
                "_pipeline.py",
            )
        ),
        os.path.realpath(str(Path(_PGDORM_ROOT) / "migrate" / "_exec" / "_backfill.py")),
    )
)
_NORM_PATH_CACHE: dict[str, str] = {}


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


def _collect_safe_funcs() -> tuple[UserFuncSpec, ...]:
    specs: list[UserFuncSpec] = []
    for fn in registered_functions().values():
        if fn.variants and all(
            v.volatility in (Volatility.IMMUTABLE, Volatility.STABLE) for v in fn.variants
        ):
            eff_vol = (
                Volatility.STABLE
                if any(v.volatility is Volatility.STABLE for v in fn.variants)
                else Volatility.IMMUTABLE
            )
            specs.append(
                UserFuncSpec(
                    name=fn.qualified_name,
                    volatility=eff_vol,
                    strict=all(v.strict for v in fn.variants),
                    returns_nullable=any(v.returns_nullable for v in fn.variants),
                )
            )
    return tuple(specs)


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
        "probe_errors",
        "probe_sql",
        "probe_timing",
        "shape_hash",
        "sql",
        "unprobeable_ack_reason",
        "unprobeable_reason",
    )

    def __init__(
        self,
        *,
        shape_hash: str,
        sql: str,
        op_tag: str | None,
        branches: tuple[SqlBranch, ...],
        unprobeable_reason: str | None,
        unprobeable_ack_reason: str | None = None,
        probe_sql: str | None = None,
        probe_timing: str | None = None,
    ) -> None:
        self.shape_hash = shape_hash
        self.sql = sql
        self.op_tag = op_tag
        self.callsites: list[SqlCallsite] = []
        self.branches = branches
        self.hit_mask: int = 0
        self.hit_counts: list[int] = [0] * len(branches)
        self.executions: int = 0
        self.unprobeable_reason = unprobeable_reason
        self.unprobeable_ack_reason = unprobeable_ack_reason
        self.probe_errors: list[str] = []
        self.probe_sql = probe_sql
        self.probe_timing = probe_timing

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
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _PendingProbe:
    shape_hash: str
    sql: str
    op_tag: str | None
    probe: RustCoverageProbe
    targets: tuple[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]], ...]
    unprobeable_ack_reason: str | None = None


class SqlCoverageRecorder:
    """Collects structural SQL AST branch coverage across executed pgdorm queries."""

    __slots__ = (
        "_capture_probe_sql",
        "_ctx_tokens",
        "_entries",
        "_include_internal",
        "_root",
        "_session_installed",
        "_source_roots",
        "_sources",
    )

    def __init__(
        self,
        *,
        sources: Sequence[str] = (),
        include_internal: bool = False,
        capture_probe_sql: bool = False,
        root: Path | str | None = None,
    ) -> None:
        self._source_roots = _resolve_source_roots(sources)
        self._sources = tuple(sources)
        self._include_internal = include_internal
        self._capture_probe_sql = capture_probe_sql
        self._root = _norm_path(str(root)) if root is not None else _norm_path(str(Path.cwd()))
        self._entries: dict[str, _MutableQueryEntry] = {}
        self._ctx_tokens: list[Token[tuple[SqlCoverageRecorder, ...]]] = []
        self._session_installed: bool = False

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

    def report(self) -> SqlCoverageReport:
        """Snapshot an immutable `SqlCoverageReport` from recorded executions."""
        root_path = Path(self._root)
        frozen = tuple(
            sorted(
                (e.freeze(root_path=root_path) for e in self._entries.values()),
                key=_query_sort_key,
            )
        )
        return SqlCoverageReport(queries=frozen, root=self._root if frozen else None)

    def _matches_callsite(self, cs: SqlCallsite) -> bool:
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

    def _record_probe(
        self,
        pending: _PendingProbe,
        callsites: tuple[SqlCallsite, ...],
        hits: list[bool] | None,
        probe_error: str | None,
    ) -> None:
        entry = self._entries.get(pending.shape_hash)
        if entry is None:
            probe_sql = (
                _read_opt_str_attr(pending.probe, "probe_sql") if self._capture_probe_sql else None
            )
            probe_timing = (
                _read_opt_str_attr(pending.probe, "probe_timing")
                if self._capture_probe_sql
                else None
            )
            entry = _MutableQueryEntry(
                shape_hash=pending.shape_hash,
                sql=pending.sql,
                op_tag=pending.op_tag,
                branches=_convert_branches(pending.probe.branches),
                unprobeable_reason=pending.probe.unprobeable_reason,
                unprobeable_ack_reason=pending.unprobeable_ack_reason,
                probe_sql=probe_sql,
                probe_timing=probe_timing,
            )
            self._entries[pending.shape_hash] = entry
        entry.record(
            op_tag=pending.op_tag,
            callsites=callsites,
            hits=hits,
            probe_error=probe_error,
            unprobeable_ack_reason=pending.unprobeable_ack_reason,
        )


def _active_recorders() -> tuple[SqlCoverageRecorder, ...]:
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
) -> tuple[RustCompiledQuery, _PendingProbe | None]:
    """Attach a coverage probe to `compiled` when any active recorder matches the callsite."""
    active = _active_recorders()
    if not active:
        return compiled, None
    caller = _capture_caller_callsite()
    def_cs = _extract_def_callsite(stmt)
    targets = tuple(
        (rec, cs) for rec in active if (cs := rec._match_callsites(caller, def_cs)) is not None
    )
    if not targets:
        return compiled, None
    if stmt is not None:
        not_null, range_cols = extract_coverage_cols(stmt)
    else:
        not_null = _not_null_for_tables(extra_tables)
        range_cols = _range_cols_for_tables(extra_tables)
    spec = CoverageSchemaSpec(
        not_null_cols=not_null,
        safe_funcs=_collect_safe_funcs(),
        range_cols=range_cols,
    )
    probed_q, probe = compiled.attach_coverage_probe(spec)
    pending = _PendingProbe(
        shape_hash=f"{compiled.shape_hash:016x}",
        sql=compiled.sql,
        op_tag=compiled.op_tag,
        probe=probe,
        targets=targets,
        unprobeable_ack_reason=extract_unprobeable_ack_reason(stmt),
    )
    return probed_q, pending


def finish_probe(pending: _PendingProbe) -> None:
    """Drain probe results from Rust and fan out to all matching active recorders."""
    hits, probe_error = pending.probe.take_result()
    for rec, callsites in pending.targets:
        rec._record_probe(pending, callsites, hits, probe_error)


def inspect_coverage(
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None = None,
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
        safe_funcs=_collect_safe_funcs(),
        range_cols=range_cols,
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
