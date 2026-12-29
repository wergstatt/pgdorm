"""Zero-execution PostgreSQL `Describe` and `verify_prepared()` pool runners."""

from collections.abc import Callable, Sequence
from functools import lru_cache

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


@lru_cache(maxsize=1)
def _catalog_query_builders() -> tuple[
    Callable[[list[int]], Executable[object]], Callable[[list[int]], Executable[object]]
]:
    class PgAttribute(Table, schema="pg_catalog", read_only=True):
        attrelid: Col[int]
        attnum: Col[int]
        attnotnull: Col[bool]

    class PgType(Table, schema="pg_catalog", read_only=True):
        oid: Col[int]
        typname: Col[str]

    def build_attr(oids: list[int]) -> Executable[object]:
        q = select(PgAttribute).columns(
            PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attnotnull
        )
        return q.where(PgAttribute.attrelid.in_any(oids), PgAttribute.attnum > 0).allow_seq_scan(
            reason="pg_catalog describe nullability lookup"
        )

    def build_type(oids: list[int]) -> Executable[object]:
        return (
            select(PgType)
            .columns(PgType.oid, PgType.typname)
            .where(PgType.oid.in_any(oids))
            .allow_seq_scan(reason="pg_catalog describe type name lookup")
        )

    return build_attr, build_type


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
    attr_idx = type_idx = -1
    build_attr, build_type = _catalog_query_builders()
    if table_oids:
        attr_idx = len(stmts)
        stmts.append(compiled_to_wire(compile_for_pool(build_attr(table_oids), None), silent=True))
    if type_oids:
        type_idx = len(stmts)
        stmts.append(compiled_to_wire(compile_for_pool(build_type(type_oids), None), silent=True))
    if not stmts:
        return {}, {}
    results = await conn.execute_batch(stmts)
    notnull_map: dict[tuple[int, int], bool] = {}
    if attr_idx >= 0:
        for row in results[attr_idx].rows:
            assert isinstance(row, (tuple, list))
            notnull_map[(int(row[0]), int(row[1]))] = bool(row[2])
    type_map: dict[int, str] = {}
    if type_idx >= 0:
        for row in results[type_idx].rows:
            assert isinstance(row, (tuple, list))
            type_map[int(row[0])] = str(row[1])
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


def _contract_finding(
    label: str, compiled: CompiledQuery, sqlstate: str | None, message: str
) -> PreparedContractIssue:
    return PreparedContractIssue(
        label=label,
        sql=compiled.sql,
        sqlstate=sqlstate,
        message=message,
        shape_hash=compiled.shape_hash,
    )


def _describe_param_oids(compiled: CompiledQuery) -> tuple[int, ...]:
    return tuple(max(0, oid) for oid in compiled.param_oids) if compiled.param_oids else ()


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
    issues = [
        _contract_finding(
            _query_label(idx, stmt, compiled),
            compiled,
            outcome.error.sqlstate or None,
            outcome.error.message,
        )
        for idx, ((stmt, compiled), outcome) in enumerate(
            zip(compiled_pairs, outcomes, strict=True), start=1
        )
        if outcome.error is not None
    ]
    return PreparedVerifyReport(checked=len(compiled_pairs), issues=tuple(issues))


def _describe_outcome_issues(
    table: type[Table | TypeTable],
    label: str,
    compiled: CompiledQuery,
    outcome: RawDescribeOutcome,
) -> list[PreparedContractIssue]:
    if outcome.error is not None:
        return [
            _contract_finding(
                label, compiled, outcome.error.sqlstate or None, outcome.error.message
            )
        ]
    issues: list[PreparedContractIssue] = []
    for col_name, live_oid, *_ in outcome.columns:
        try:
            check_table_column_oid_drift(table, col_name, live_oid)
        except ValueError as exc:
            issues.append(_contract_finding(label, compiled, None, str(exc)))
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
