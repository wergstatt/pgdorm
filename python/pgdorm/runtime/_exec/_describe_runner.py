"""Zero-execution PostgreSQL `Describe` and `verify_prepared()` pool runners."""

from collections.abc import Sequence

from pgdorm.model import Col, FrozenRegistry, Registry, Table, TypeTable
from pgdorm.query import CompiledQuery, Executable, PreparedQuery, select
from pgdorm.query._internal import registered_prepared_queries
from pgdorm.runtime._exec._compile_wire import compiled_to_wire
from pgdorm.runtime._exec._read_executor import compile_for_pool
from pgdorm.runtime._primitives import (
    DescribedColumn,
    ParamDesc,
    PgConnection,
    PgWireError,
    PoolEngine,
    PreparedContractIssue,
    PreparedVerifyReport,
    QueryDescription,
    RawDescribeOutcome,
    WireStmt,
    check_table_column_oid_drift,
    describe_wire_statements,
    translate_wire_error,
)


class PgAttribute(Table, schema="pg_catalog", read_only=True):
    attrelid: Col[int]
    attnum: Col[int]
    attnotnull: Col[bool]


class PgType(Table, schema="pg_catalog", read_only=True):
    oid: Col[int]
    typname: Col[str]


def _parse_attr_rows(rows: Sequence[object]) -> dict[tuple[int, int], bool]:
    out: dict[tuple[int, int], bool] = {}
    for row in rows:
        assert isinstance(row, (tuple, list))
        out[(int(row[0]), int(row[1]))] = bool(row[2])
    return out


def _parse_type_rows(rows: Sequence[object]) -> dict[int, str]:
    out: dict[int, str] = {}
    for row in rows:
        assert isinstance(row, (tuple, list))
        out[int(row[0])] = str(row[1])
    return out


async def _fetch_describe_enrichment(
    conn: PgConnection,
    outcomes: Sequence[RawDescribeOutcome],
) -> tuple[dict[tuple[int, int], bool], dict[int, str]]:
    table_oids = sorted({c[2] for o in outcomes for c in o.columns if c[2] > 0 and c[3] > 0})
    type_oids = sorted(
        {oid for o in outcomes for oid in o.params if oid > 0}
        | {c[1] for o in outcomes for c in o.columns if c[1] > 0}
    )
    stmts: list[WireStmt] = []
    attr_idx: int | None = None
    type_idx: int | None = None
    if table_oids:
        q_attr = (
            select(PgAttribute)
            .columns(PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attnotnull)
            .where(PgAttribute.attrelid.in_any(table_oids), PgAttribute.attnum > 0)
            .allow_seq_scan(reason="pg_catalog describe nullability lookup")
        )
        attr_idx = len(stmts)
        stmts.append(compiled_to_wire(compile_for_pool(q_attr, None), silent=True))
    if type_oids:
        q_type = (
            select(PgType)
            .columns(PgType.oid, PgType.typname)
            .where(PgType.oid.in_any(type_oids))
            .allow_seq_scan(reason="pg_catalog describe type name lookup")
        )
        type_idx = len(stmts)
        stmts.append(compiled_to_wire(compile_for_pool(q_type, None), silent=True))
    if not stmts:
        return {}, {}
    results = await conn.execute_batch(stmts)
    notnull_map = _parse_attr_rows(results[attr_idx].rows) if attr_idx is not None else {}
    type_map = _parse_type_rows(results[type_idx].rows) if type_idx is not None else {}
    return notnull_map, type_map


def _build_query_description(
    compiled: CompiledQuery,
    outcome: RawDescribeOutcome,
    *,
    notnull_map: dict[tuple[int, int], bool],
    type_map: dict[int, str],
) -> QueryDescription:
    params = tuple(
        ParamDesc(position=idx, oid=oid, pg_type=type_map.get(oid))
        for idx, oid in enumerate(outcome.params, start=1)
    )
    cols: list[DescribedColumn] = []
    for name, oid, table_oid, col_id, type_mod in outcome.columns:
        not_null = notnull_map.get((table_oid, col_id)) if table_oid > 0 and col_id > 0 else None
        cols.append(
            DescribedColumn(
                name=name,
                oid=oid,
                table_oid=table_oid,
                column_id=col_id,
                type_modifier=type_mod,
                nullable=(not not_null) if not_null is not None else None,
                pg_type=type_map.get(oid),
            )
        )
    return QueryDescription(
        sql=compiled.sql,
        shape_hash=compiled.shape_hash,
        params=params,
        columns=tuple(cols),
    )


def _describe_param_oids(compiled: CompiledQuery) -> tuple[int, ...]:
    if not compiled.param_oids:
        return ()
    return tuple(max(0, oid) for oid in compiled.param_oids)


async def run_describe_on_pool(
    engine: PoolEngine,
    stmt: Executable[object] | PreparedQuery[object],
    *,
    search_path: str | None,
) -> QueryDescription:
    """Describe a single compiled query against live PostgreSQL with zero execution."""
    compiled = compile_for_pool(stmt, search_path)
    conn = await engine.acquire()
    try:
        outcomes = await describe_wire_statements(
            conn, [(compiled.sql, _describe_param_oids(compiled))]
        )
        outcome = outcomes[0]
        if outcome.error is not None:
            raise translate_wire_error(
                PgWireError(
                    outcome.error,
                    sql=compiled.sql,
                    op_tag=compiled.op_tag,
                )
            )
        notnull_map, type_map = await _fetch_describe_enrichment(conn, outcomes)
        return _build_query_description(
            compiled, outcome, notnull_map=notnull_map, type_map=type_map
        )
    finally:
        engine.release(conn)


async def run_describe_raw_on_pool(
    engine: PoolEngine,
    stmts: Sequence[tuple[str, tuple[int, ...]]],
) -> list[RawDescribeOutcome]:
    """Run zero-execution `Describe` for raw compiled `(sql, param_oids)` pairs in 1 RTT."""
    if not stmts:
        return []
    conn = await engine.acquire()
    try:
        return await describe_wire_statements(conn, stmts)
    finally:
        engine.release(conn)


def _query_label(
    idx: int, stmt: Executable[object] | PreparedQuery[object], compiled: CompiledQuery
) -> str:
    if compiled.op_tag:
        return compiled.op_tag
    if isinstance(stmt, PreparedQuery) and stmt.param_names:
        return f"prepared[{idx}]({', '.join(stmt.param_names)})"
    return f"query[{idx}]"


async def run_verify_prepared_on_pool(
    engine: PoolEngine,
    queries: Sequence[Executable[object] | PreparedQuery[object]] | None,
    *,
    search_path: str | None,
) -> PreparedVerifyReport:
    """Verify 1..N prepared or compiled queries against live PostgreSQL in 1 pipeline RTT."""
    items: Sequence[Executable[object] | PreparedQuery[object]] = (
        registered_prepared_queries() if queries is None else queries
    )
    if not items:
        return PreparedVerifyReport(checked=0, issues=())
    compiled_pairs = [(stmt, compile_for_pool(stmt, search_path)) for stmt in items]
    wire_specs = [(c.sql, _describe_param_oids(c)) for _, c in compiled_pairs]
    outcomes = await run_describe_raw_on_pool(engine, wire_specs)
    issues: list[PreparedContractIssue] = []
    for idx, ((stmt, compiled), outcome) in enumerate(
        zip(compiled_pairs, outcomes, strict=True), start=1
    ):
        if outcome.error is not None:
            issues.append(
                PreparedContractIssue(
                    label=_query_label(idx, stmt, compiled),
                    sql=compiled.sql,
                    sqlstate=outcome.error.sqlstate or None,
                    message=outcome.error.message,
                    shape_hash=compiled.shape_hash,
                )
            )
    return PreparedVerifyReport(checked=len(compiled_pairs), issues=tuple(issues))


def _describe_outcome_issues(
    table: type[Table | TypeTable],
    label: str,
    compiled: CompiledQuery,
    outcome: RawDescribeOutcome,
) -> list[PreparedContractIssue]:
    if outcome.error is not None:
        return [
            PreparedContractIssue(
                label=label,
                sql=compiled.sql,
                sqlstate=outcome.error.sqlstate or None,
                message=outcome.error.message,
                shape_hash=compiled.shape_hash,
            )
        ]
    issues: list[PreparedContractIssue] = []
    for col_name, live_oid, *_ in outcome.columns:
        try:
            check_table_column_oid_drift(table, col_name, live_oid)
        except ValueError as exc:
            issues.append(
                PreparedContractIssue(
                    label=label,
                    sql=compiled.sql,
                    sqlstate=None,
                    message=str(exc),
                    shape_hash=compiled.shape_hash,
                )
            )
    return issues


async def run_verify_schema_on_pool(
    engine: PoolEngine,
    registry: Registry | FrozenRegistry | None,
    *,
    search_path: str | None,
) -> PreparedVerifyReport:
    """Verify all permanent tables/columns in `registry` in 1 RTT via zero-execution `Describe`."""
    if registry is None:
        raise ValueError(
            "verify_schema() requires a pgd.Registry argument or PoolConfig(registry=...) "
            "bound to the pool"
        )
    if not isinstance(registry, (Registry, FrozenRegistry)):
        raise TypeError(
            "verify_schema() expects a pgd.Registry or FrozenRegistry, "
            f"got {type(registry).__name__}"
        )
    tables = [t for t in registry.tables if t.__pg_meta__.temp_mode is None]
    if not tables:
        return PreparedVerifyReport(checked=0, issues=())
    compiled_pairs = [
        (
            t,
            ".".join(filter(None, (t.__pg_meta__.schema, t.__pg_meta__.table))),
            compile_for_pool(
                select(t).unfiltered(reason="zero-execution Describe schema verification"),
                search_path,
            ),
        )
        for t in tables
    ]
    wire_specs = [(c.sql, _describe_param_oids(c)) for _, _, c in compiled_pairs]
    outcomes = await run_describe_raw_on_pool(engine, wire_specs)
    issues = tuple(
        issue
        for (table, label, compiled), outcome in zip(compiled_pairs, outcomes, strict=True)
        for issue in _describe_outcome_issues(table, label, compiled, outcome)
    )
    return PreparedVerifyReport(checked=len(compiled_pairs), issues=issues)
