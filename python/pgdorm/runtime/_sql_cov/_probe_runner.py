from collections.abc import Sequence
from dataclasses import replace

from pgdorm._pgdorm import (
    RustCompiledQuery,
    RustPool,
    RustSession,
    RustTx,
)
from pgdorm.model import Table
from pgdorm.query import Executable, PreparedQuery
from pgdorm.query._internal import (
    compile_statement,
    extract_coverage_cols,
    extract_coverage_meta,
    extract_unprobeable_ack_reason,
    table_not_null_cols,
    table_range_cols,
)
from pgdorm.runtime._sql_cov._recorder import (
    CoverageSchemaSpec,
    _capture_caller_callsite,
    _convert_branches,
    _EntryMeta,
    _extract_def_callsite,
    _rollup_shape_hash,
    _table_def_callsite,
)
from pgdorm.runtime._sql_cov._report_model import (
    SqlBranch,
    SqlCallsite,
    SqlQueryCoverage,
)
from pgdorm.runtime._sql_cov._sql_cov import (
    _PAUSED,
    _SCOPED_RECORDERS,
    _STATE,
    SqlCoverageRecorder,
    _PendingProbe,
)
from pgdorm.runtime._sql_cov._sql_cov_catalog import SafeFunctionList
from pgdorm.runtime._sql_cov._sql_cov_schema import (
    cols_for_tables,
    dml_target_and_verb,
    needs_async_schema_probes,
    record_dml_schema_outcome,
    run_async_schema_probes,
)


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
        not_null = cols_for_tables(extra_tables, table_not_null_cols)
        range_cols = cols_for_tables(extra_tables, table_range_cols)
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
