"""Schema-side executable logic coverage for Check, Exclude, Generated, and Policy WITH CHECK."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import (
    CheckViolationError,
    ExclusionViolationError,
    InsufficientPrivilegeError,
    PostgresError,
    RustCompiledQuery,
    RustExpr,
    RustPool,
    RustSession,
    RustTx,
)
from pgdorm.enums import PolicyCmd, SqlBranchKind
from pgdorm.model import Expr, ResolvedPolicy, Table
from pgdorm.query import (
    Delete,
    Executable,
    Insert,
    InsertFromSelect,
    InsertMany,
    Merge,
    Returning,
    Select,
    Update,
    bool_or,
    select,
)
from pgdorm.query._internal import compile_statement, table_not_null_cols, table_range_cols
from pgdorm.runtime._sql_cov._report_model import SqlBranch
from pgdorm.runtime._sql_cov._sql_cov_catalog import SafeFunctionList

type RecordRollupFn = Callable[
    [type[Table], str, tuple[SqlBranch, ...], list[bool]],
    None,
]


@dataclass(frozen=True, kw_only=True, slots=True)
class _GeneratedProbeSpec:
    col_name: str
    expr: RustExpr
    branches: tuple[SqlBranch, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class _GenSchemaSpec:
    not_null_cols: Sequence[tuple[str, Sequence[str]]]
    range_cols: Sequence[tuple[str, Sequence[str]]]
    safe_functions: SafeFunctionList = ()
    strict: bool = False


_GEN_BRANCH_CACHE: WeakKeyDictionary[type[Table], tuple[_GeneratedProbeSpec, ...]] = (
    WeakKeyDictionary()
)


def table_key_of(tbl: type[Table]) -> str:
    return f"{tbl.__pg_schema__}.{tbl.__pg_table__}" if tbl.__pg_schema__ else tbl.__pg_table__


def dml_target_and_verb(
    stmt: Executable[object] | None,
) -> tuple[type[Table] | None, str | None]:
    if stmt is None:
        return None, None
    inner: object = getattr(stmt, "_cov_stmt", stmt)
    if isinstance(inner, Returning):
        inner = inner._stmt
    if isinstance(inner, (Insert, InsertMany, InsertFromSelect)):
        return inner._table, "INSERT"
    if isinstance(inner, Update):
        return inner._table, "UPDATE"
    if isinstance(inner, Merge):
        return inner._table, "MERGE"
    if isinstance(inner, Delete):
        return inner._table, "DELETE"
    return None, None


def _check_branches(name: str, expr_sql: str) -> tuple[SqlBranch, ...]:
    return (
        SqlBranch(
            branch_id="r0:where_predicate:passed",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="passed",
            sql_fragment=expr_sql,
            description=f"CHECK {name} passed",
            decision_id=0,
        ),
        SqlBranch(
            branch_id="r1:where_predicate:violated",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="violated",
            sql_fragment=expr_sql,
            description=f"CHECK {name} violated",
            decision_id=0,
        ),
    )


def _exclude_branches(name: str, where_sql: str) -> tuple[SqlBranch, ...]:
    return (
        SqlBranch(
            branch_id="r0:where_predicate:checked",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="checked",
            sql_fragment=where_sql,
            description=f"EXCLUDE {name} predicate matched (row checked)",
            decision_id=0,
        ),
        SqlBranch(
            branch_id="r1:where_predicate:exempt",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="exempt",
            sql_fragment=where_sql,
            description=f"EXCLUDE {name} predicate false/null (row exempt)",
            decision_id=0,
        ),
        SqlBranch(
            branch_id="r2:where_predicate:violated",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="violated",
            sql_fragment=where_sql,
            description=f"EXCLUDE {name} raised ExclusionViolationError (23P01)",
            decision_id=1,
        ),
    )


def _policy_with_check_branches(name: str, sql_frag: str) -> tuple[SqlBranch, ...]:
    return (
        SqlBranch(
            branch_id="r0:where_predicate:allowed",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="allowed",
            sql_fragment=sql_frag,
            description=f"POLICY {name} WITH CHECK allowed write",
            decision_id=0,
        ),
        SqlBranch(
            branch_id="r1:where_predicate:rejected",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="rejected",
            sql_fragment=sql_frag,
            description=f"POLICY {name} WITH CHECK rejected write (42501)",
            decision_id=0,
        ),
    )


def _policy_applies_to_write(pol: ResolvedPolicy, verb: str, active_role: str) -> bool:
    if pol.with_check_expr is None:
        return False
    cmd_ok = (
        pol.cmd is PolicyCmd.ALL
        or (verb == "INSERT" and pol.cmd is PolicyCmd.INSERT)
        or (verb == "UPDATE" and pol.cmd is PolicyCmd.UPDATE)
        or (verb == "MERGE" and pol.cmd in (PolicyCmd.INSERT, PolicyCmd.UPDATE))
    )
    if not cmd_ok:
        return False
    return not pol.roles or "PUBLIC" in pol.roles or active_role in pol.roles


def _record_check_outcomes(
    dml_table: type[Table],
    tkey: str,
    *,
    wrote_rows: bool,
    exc: Exception | None,
    record_rollup: RecordRollupFn,
) -> None:
    for ck in dml_table.__pg_resolved_checks__:
        if not ck.enforced or ck.expr is None:
            continue
        label = ck.name or ck.expr_sql
        rkey = f"schema_check:{tkey}:{label}"
        branches = _check_branches(label, ck.expr_sql)
        if wrote_rows:
            record_rollup(dml_table, rkey, branches, [True, False])
        elif isinstance(exc, CheckViolationError) and (
            exc.constraint_name == ck.name or exc.matches(ck)
        ):
            record_rollup(dml_table, rkey, branches, [False, True])


def _record_exclude_violation(
    dml_table: type[Table],
    tkey: str,
    exc: ExclusionViolationError,
    record_rollup: RecordRollupFn,
) -> None:
    for ex in dml_table.__pg_resolved_excludes__:
        if ex.where_expr is None or ex.where_sql is None:
            continue
        if exc.constraint_name is None or exc.constraint_name == ex.name:
            rkey = f"schema_exclude:{tkey}:{ex.name}"
            record_rollup(
                dml_table,
                rkey,
                _exclude_branches(ex.name, ex.where_sql),
                [True, False, True],
            )


def _record_policy_with_check(
    dml_table: type[Table],
    tkey: str,
    *,
    dml_verb: str,
    active_role: str,
    wrote_rows: bool,
    exc: Exception | None,
    record_rollup: RecordRollupFn,
) -> None:
    is_rls_reject = (
        isinstance(exc, InsufficientPrivilegeError)
        and exc.sqlstate == "42501"
        and "row-level security" in exc.message.lower()
    )
    for pol in dml_table.__pg_resolved_policies__:
        if not _policy_applies_to_write(pol, dml_verb, active_role):
            continue
        rkey = f"schema_policy_with_check:{tkey}:{pol.name}"
        branches = _policy_with_check_branches(pol.name, pol.with_check_sql or pol.name)
        if wrote_rows:
            record_rollup(dml_table, rkey, branches, [True, False])
        elif is_rls_reject:
            record_rollup(dml_table, rkey, branches, [False, True])


def record_dml_schema_outcome(
    *,
    dml_table: type[Table] | None,
    dml_verb: str | None,
    active_role: str | None,
    rows_affected: int | None,
    exc: Exception | None,
    record_rollup: RecordRollupFn,
) -> None:
    """Record rolled-up Check, Exclude violation, and Policy WITH CHECK outcomes for a DML op."""
    if dml_table is None or dml_verb not in ("INSERT", "UPDATE", "MERGE"):
        return
    tkey = table_key_of(dml_table)
    wrote_rows = exc is None and rows_affected is not None and rows_affected > 0
    _record_check_outcomes(
        dml_table, tkey, wrote_rows=wrote_rows, exc=exc, record_rollup=record_rollup
    )
    if isinstance(exc, ExclusionViolationError):
        _record_exclude_violation(dml_table, tkey, exc, record_rollup)
    if active_role is not None:
        _record_policy_with_check(
            dml_table,
            tkey,
            dml_verb=dml_verb,
            active_role=active_role,
            wrote_rows=wrote_rows,
            exc=exc,
            record_rollup=record_rollup,
        )


def cols_for_tables(
    tables: Sequence[type[Table]],
    extractor: Callable[[type[Table]], tuple[str, ...]],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Map unqualified and schema-qualified table names to extracted column tuples."""
    out: dict[str, tuple[str, ...]] = {}
    for tbl in tables:
        cols = extractor(tbl)
        out.setdefault(tbl.__pg_table__, cols)
        if tbl.__pg_schema__ is not None:
            out.setdefault(f"{tbl.__pg_schema__}.{tbl.__pg_table__}", cols)
    return tuple(out.items())


def _table_coverage_schema(
    tbl: type[Table],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
]:
    return (
        cols_for_tables((tbl,), table_not_null_cols),
        cols_for_tables((tbl,), table_range_cols),
    )


def _gen_probe_stmt(tbl: type[Table], col_name: str, expr: RustExpr) -> Select[object]:
    if tbl.__pg_columns__[col_name].py_type is bool:
        return select(tbl).where(Expr(expr))
    return select(tbl).columns(Expr(expr))


def _branching_generated_cols(tbl: type[Table]) -> tuple[_GeneratedProbeSpec, ...]:
    cached = _GEN_BRANCH_CACHE.get(tbl)
    if cached is not None:
        return cached
    specs: list[_GeneratedProbeSpec] = []
    not_null, ranges = _table_coverage_schema(tbl)
    schema_spec = _GenSchemaSpec(not_null_cols=not_null, range_cols=ranges)
    for col_name in tbl.__pg_column_order__:
        gen = tbl.__pg_columns__[col_name].generated
        if gen is None or gen.expr is None:
            continue
        compiled = compile_statement(_gen_probe_stmt(tbl, col_name, gen.expr), search_path=None)
        probe = compiled.inspect_coverage(schema_spec)
        if probe.unprobeable_reason is not None or not probe.branches:
            continue
        ordered = sorted(probe.branches, key=lambda b: b.index)
        dec_map: dict[int, int] = {}
        branches = tuple(
            SqlBranch(
                branch_id=f"r{idx}:{SqlBranchKind(b.kind).value}:{b.outcome}",
                kind=SqlBranchKind(b.kind),
                outcome=b.outcome,
                sql_fragment=b.sql_fragment,
                description=b.description,
                decision_id=dec_map.setdefault(b.decision_id, len(dec_map)),
            )
            for idx, b in enumerate(ordered)
        )
        specs.append(_GeneratedProbeSpec(col_name=col_name, expr=gen.expr, branches=branches))
    out = tuple(specs)
    _GEN_BRANCH_CACHE[tbl] = out
    return out


def needs_async_schema_probes(
    dml_table: type[Table] | None,
    dml_verb: str | None,
    tables_by_key: Mapping[str, type[Table]],
) -> bool:
    """Fast check returning False for 99.9% of queries (0 extra wire work)."""
    if (
        dml_table is not None
        and dml_verb in ("INSERT", "UPDATE", "MERGE")
        and any(ex.where_expr is not None for ex in dml_table.__pg_resolved_excludes__)
    ):
        return True
    return any(_branching_generated_cols(tbl) for tbl in set(tables_by_key.values()))


async def _exec_silent_rows(
    rust: RustPool | RustTx | RustSession,
    compiled: RustCompiledQuery,
) -> Sequence[object] | None:
    try:
        rows, _ = await rust.execute_compiled_silent(compiled)
    except PostgresError, RuntimeError, OSError:
        return None
    return rows


async def _probe_exclude_predicates(
    rust: RustPool | RustTx | RustSession,
    dml_table: type[Table],
    *,
    search_path: str | None,
    record_rollup: RecordRollupFn,
) -> None:
    partial = [
        (ex.name, ex.where_sql, Expr(ex.where_expr))
        for ex in dml_table.__pg_resolved_excludes__
        if ex.where_expr is not None and ex.where_sql is not None
    ]
    if not partial:
        return
    cols = [
        agg
        for _, _, expr in partial
        for agg in (bool_or(expr.is_true()), bool_or(expr.is_not_true()))
    ]
    stmt = select(dml_table).columns(*cols)
    rows = await _exec_silent_rows(rust, compile_statement(stmt, search_path=search_path))
    if not (rows and isinstance(rows[0], tuple) and len(rows[0]) == len(cols)):
        return
    tkey = table_key_of(dml_table)
    row = rows[0]
    for idx, (ex_name, where_sql, _) in enumerate(partial):
        checked, exempt = bool(row[idx * 2]), bool(row[idx * 2 + 1])
        record_rollup(
            dml_table,
            f"schema_exclude:{tkey}:{ex_name}",
            _exclude_branches(ex_name, where_sql),
            [checked, exempt, False],
        )


async def _probe_generated_columns(
    rust: RustPool | RustTx | RustSession,
    tbl: type[Table],
    *,
    search_path: str | None,
    record_rollup: RecordRollupFn,
) -> None:
    gen_specs = _branching_generated_cols(tbl)
    if not gen_specs:
        return
    tkey = table_key_of(tbl)
    not_null, ranges = _table_coverage_schema(tbl)
    schema_spec = _GenSchemaSpec(not_null_cols=not_null, range_cols=ranges)
    for gspec in gen_specs:
        compiled = compile_statement(
            _gen_probe_stmt(tbl, gspec.col_name, gspec.expr), search_path=search_path
        )
        pq: RustCompiledQuery | None = compiled.inspect_coverage(schema_spec).probe_compiled()
        assert pq is not None
        rows = await _exec_silent_rows(rust, pq)
        if rows and isinstance(rows[0], tuple) and isinstance(rows[0][0], list):
            hits = [bool(v) for v in rows[0][0]]
            record_rollup(tbl, f"schema_generated:{tkey}:{gspec.col_name}", gspec.branches, hits)


async def run_async_schema_probes(
    rust: RustPool | RustTx | RustSession,
    *,
    dml_table: type[Table] | None,
    dml_verb: str | None,
    tables_by_key: Mapping[str, type[Table]],
    search_path: str | None,
    record_rollup: RecordRollupFn,
) -> None:
    """Silently probe partial Exclude predicates and branching Generated column expressions."""
    if dml_table is not None and dml_verb in ("INSERT", "UPDATE", "MERGE"):
        await _probe_exclude_predicates(
            rust, dml_table, search_path=search_path, record_rollup=record_rollup
        )
    for tbl in set(tables_by_key.values()):
        await _probe_generated_columns(
            rust, tbl, search_path=search_path, record_rollup=record_rollup
        )
