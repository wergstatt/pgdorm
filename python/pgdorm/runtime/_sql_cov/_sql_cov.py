from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Self
from weakref import WeakSet

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustBranchSpec, RustCoverageProbe
from pgdorm.model import Table
from pgdorm.query import PreparedQuery
from pgdorm.query._internal import (
    extract_coverage_cols,
    extract_unprobeable_ack_reason,
    registered_prepared_queries,
)
from pgdorm.runtime._sql_cov._export_formats import _query_sort_key, _rel_posix_path
from pgdorm.runtime._sql_cov._recorder import (
    _PGDORM_ROOT,
    CoverageSchemaSpec,
    _canonical_table_filter_branches,
    _convert_branches,
    _EntryMeta,
    _filter_strict_branches,
    _fold_rollup_hits,
    _is_under_root,
    _matches_omit,
    _MutableQueryEntry,
    _norm_path,
    _normalize_omit_globs,
    _normalize_rollup_specs,
    _partition_rollup_branches,
    _project_hits,
    _read_opt_str_attr,
    _resolve_source_roots,
    _rollup_shape_hash,
    _rollup_table_from_key,
    _table_def_callsite,
)
from pgdorm.runtime._sql_cov._report_model import (
    SqlCallsite,
    SqlQueryCoverage,
)
from pgdorm.runtime._sql_cov._sql_cov_report import SqlCoverageReport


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


def _drop_last_recorder(
    recorders: tuple[SqlCoverageRecorder, ...], target: SqlCoverageRecorder
) -> tuple[SqlCoverageRecorder, ...]:
    idx = len(recorders) - 1
    while idx >= 0 and recorders[idx] is not target:
        idx -= 1
    return (*recorders[:idx], *recorders[idx + 1 :]) if idx >= 0 else recorders


@dataclass(frozen=True, kw_only=True, slots=True)
class _PendingProbe:
    shape_hash: str
    sql: str
    op_tag: str | None
    probe: RustCoverageProbe | None
    targets: tuple[tuple[SqlCoverageRecorder, tuple[SqlCallsite, ...]], ...]
    schema_targets: tuple[SqlCoverageRecorder, ...] = ()
    unprobeable_ack_reason: str | None = None
    tables_by_key: Mapping[str, type[Table]] = frozendict()
    dml_table: type[Table] | None = None
    dml_verb: str | None = None
    active_role: str | None = None
    search_path: str | None = None
    non_strict_keep: frozenset[int] | None = None
    prepared: PreparedQuery[object] | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCoverageConfig:
    """Configuration for `SqlCoverageRecorder` and `pgdorm.testing.sql_coverage`."""

    sources: Sequence[str] = ()
    include_internal: bool = False
    capture_probe_sql: bool = False
    root: Path | str | None = None
    strict: bool = False
    include_unexecuted_prepared: bool = False
    exact_counts: bool = False
    omit: Sequence[str] = ()


_DEFAULT_SQL_COV_CONFIG = SqlCoverageConfig()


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

    def __init__(self, config: SqlCoverageConfig = _DEFAULT_SQL_COV_CONFIG) -> None:
        if not isinstance(config, SqlCoverageConfig):
            raise TypeError(
                f"SqlCoverageRecorder expects a SqlCoverageConfig instance, "
                f"got {type(config).__name__}"
            )
        self._source_roots = _resolve_source_roots(config.sources)
        self._sources = tuple(config.sources)
        self._omit = _normalize_omit_globs(config.omit)
        self._include_internal = config.include_internal
        self._capture_probe_sql = config.capture_probe_sql
        self._root = (
            _norm_path(str(config.root)) if config.root is not None else _norm_path(str(Path.cwd()))
        )
        self._strict = config.strict
        self._include_unexecuted_prepared = config.include_unexecuted_prepared
        self._exact_counts = config.exact_counts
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
            r_entry = self._entries[r_hash]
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
