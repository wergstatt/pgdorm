"""Write execution helpers: multi-row DML rollback atomicity, binary/text COPY IN, staging."""

import dataclasses
from collections.abc import Callable, Sequence
from typing import Literal, overload

from pgdorm.enums import JsonMode, OnCommit, PoolMode
from pgdorm.model import (
    BoolCombineNode,
    ColNode,
    CompareNode,
    ExprBase,
    MultipleResultsError,
    NoResultError,
    QueryBuildError,
    Table,
    quote_ident,
)
from pgdorm.query import (
    BoundQuery,
    CompiledQuery,
    Delete,
    Executable,
    Insert,
    InsertMany,
    Merge,
    PreparedQuery,
    Returning,
    StageOptions,
    Update,
    UpdateMany,
    WithQuery,
    WriteWithQuery,
)
from pgdorm.query._internal import (
    compile_stage_batch,
    compile_statement,
    hydration_target,
    prepare_copy_in,
)
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    make_search_path_prefix,
    make_set_configs_stmt,
    rollback_if_in_tx,
)
from pgdorm.runtime._exec._exec_helpers import (
    MissingErrorArg,
    _build_missing_error,
    extract_query_error_context,
)
from pgdorm.runtime._exec._probe_wire import is_sql_cov_active, run_probed_in_tx
from pgdorm.runtime._exec._read_executor import _extract_server_json, hydrate_result
from pgdorm.runtime._primitives import (
    BINARY_CAPABLE_OIDS,
    PgConnection,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    oid_for_pg_type_name,
    reraise_commit_error,
    reraise_wire_error,
    rows_to_json_bytes,
)


def _collect_and_terms(exprs: Sequence[object]) -> list[object]:
    terms: list[object] = []
    for item in exprs:
        node = item._as_expr_node() if isinstance(item, ExprBase) else item
        if isinstance(node, BoolCombineNode) and node.op == "AND":
            terms.extend(_collect_and_terms(node.items))
            continue
        terms.append(node)
    return terms


def _single_unique_col_names(tbl: type[Table]) -> set[str]:
    meta = tbl.__pg_meta__
    names: set[str] = set()
    if len(meta.pk_order) == 1:
        names.add(meta.pk_order[0])
    for cname, col in meta.columns.items():
        if col.unique:
            names.add(cname)
    for uq in meta.resolved_uniques:
        if len(uq.columns) == 1:
            names.add(uq.columns[0])
    return names


def _extract_raw_where_preds(stmt: Executable[object]) -> Sequence[object]:
    if isinstance(stmt, (Update, Delete)):
        return stmt.where_preds
    return ()


def _is_single_pk_predicate(stmt: Executable[object], tbl: type[Table] | None) -> bool:
    if tbl is None:
        return False
    unique_cols = _single_unique_col_names(tbl)
    raw_preds = _extract_raw_where_preds(stmt)
    if not unique_cols or not raw_preds:
        return False
    for node in _collect_and_terms(raw_preds):
        if (
            isinstance(node, CompareNode)
            and node.op == "="
            and isinstance(node.left, ColNode)
            and node.left.name in unique_cols
        ):
            return True
    return False


def _unwrap_dml_stmt(stmt: Executable[object] | PreparedQuery[object]) -> Executable[object]:
    if isinstance(stmt, BoundQuery):
        stmt = stmt.prepared._stmt
    elif isinstance(stmt, PreparedQuery):
        stmt = stmt._stmt
    if isinstance(stmt, (WithQuery, WriteWithQuery)):
        stmt = stmt.query
    if isinstance(stmt, Returning):
        stmt = stmt.stmt
    return stmt


def _is_multi_row_capable_dml(stmt: Executable[object] | PreparedQuery[object]) -> bool:
    """Return True if DML could mutate >1 row and needs TX rollback on cardinality error."""
    stmt = _unwrap_dml_stmt(stmt)
    if isinstance(stmt, (InsertMany, UpdateMany, Merge)):
        return True
    if isinstance(stmt, Insert):
        return stmt.from_select_query is not None
    if isinstance(stmt, Update):
        return bool(stmt.from_sources) or not _is_single_pk_predicate(stmt, stmt.table)
    if isinstance(stmt, Delete):
        return bool(stmt.using_sources) or not _is_single_pk_predicate(stmt, stmt.table)
    return False


def reject_temp_drop_copy_outside_tx(table: type[Table]) -> None:
    if table.__pg_meta__.temp_mode is OnCommit.DROP:
        raise QueryBuildError(
            f"copy_in() on temp=OnCommit.DROP table {table.__name__} requires an active "
            "pool.transaction() block"
        )


def reject_temp_delete_rows_in_tx_pooler(table: type[Table], pool_mode: PoolMode) -> None:
    if pool_mode is PoolMode.TRANSACTION and table.__pg_meta__.temp_mode is OnCommit.DELETE_ROWS:
        raise QueryBuildError(
            f"temp=OnCommit.DELETE_ROWS table {table.__name__} is incompatible with "
            "pool_mode=PoolMode.TRANSACTION; use temp=OnCommit.DROP instead"
        )


def _raise_cardinality_error(
    count: int,
    *,
    allow_none: bool,
    compiled: CompiledQuery,
    stmt: Executable[object] | None = None,
    error: MissingErrorArg = None,
) -> None:
    ctx = extract_query_error_context(stmt, shape_hash=compiled.shape_hash)
    if count > 1:
        raise MultipleResultsError(
            f"Expected {'at most' if allow_none else 'exactly'} 1 row, got {count}",
            tag=compiled.op_tag or ctx.tag,
            table=ctx.table,
            shape_hash=compiled.shape_hash,
        )
    raise _build_missing_error("Expected 1 row, got 0", ctx, error)


@overload
async def run_atomic_single_dml[T](
    engine: PoolEngine,
    stmt: Executable[T],
    compiled: CompiledQuery,
    *,
    allow_none: Literal[False],
    result_kind: Literal["row"] = "row",
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> T: ...


@overload
async def run_atomic_single_dml[T](
    engine: PoolEngine,
    stmt: Executable[T],
    compiled: CompiledQuery,
    *,
    allow_none: Literal[True],
    result_kind: Literal["row"] = "row",
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> T | None: ...


@overload
async def run_atomic_single_dml[V](
    engine: PoolEngine,
    stmt: Executable[tuple[V]],
    compiled: CompiledQuery,
    *,
    allow_none: Literal[False],
    result_kind: Literal["scalar"],
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> V: ...


@overload
async def run_atomic_single_dml[V](
    engine: PoolEngine,
    stmt: Executable[tuple[V]],
    compiled: CompiledQuery,
    *,
    allow_none: Literal[True],
    result_kind: Literal["scalar"],
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> V | None: ...


@overload
async def run_atomic_single_dml(
    engine: PoolEngine,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    allow_none: Literal[False],
    result_kind: JsonMode,
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> bytes: ...


@overload
async def run_atomic_single_dml(
    engine: PoolEngine,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    allow_none: Literal[True],
    result_kind: JsonMode,
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> bytes | None: ...


async def _commit_with_outcome_guard(conn: PgConnection, engine: PoolEngine) -> None:
    try:
        await conn.execute_batch([WireStmt(sql="COMMIT")], on_flush=engine.record_flush)
    except BaseException as exc:  # noqa: BLE001 — promote COMMIT wire drops to OutcomeUnknownError
        reraise_commit_error(exc)


async def run_atomic_single_dml(
    engine: PoolEngine,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    allow_none: bool,
    result_kind: str | JsonMode = "row",
    local_settings: Sequence[tuple[str, str]] = (),
    error: MissingErrorArg = None,
) -> object:
    """Run DML that may affect >1 row in an atomic tx rolling back on MultipleResultsError."""
    wire_compiled = (
        compiled.wrap_server_json(single=True) if result_kind is JsonMode.SERVER else None
    )
    settings_pairs = list(local_settings)
    if compiled.timeout_ms is not None:
        settings_pairs.append(("statement_timeout", f"{compiled.timeout_ms}ms"))
    conn = await engine.acquire()
    try:
        prefix: list[WireStmt] = [
            WireStmt(sql=build_begin_sql()),
            *make_search_path_prefix(engine),
            *make_set_configs_stmt(settings_pairs),
        ]
        client_json = (
            isinstance(result_kind, JsonMode)
            and result_kind is not JsonMode.SERVER
            and hydration_target(stmt) is None
        )
        res = await _exec_compiled_in_tx(
            conn,
            engine,
            stmt,
            compiled,
            prefix=prefix,
            wire_compiled=wire_compiled,
            client_json=client_json,
        )
        if len(res.rows) > 1:
            await conn.execute_batch(
                [WireStmt(sql="ROLLBACK", cacheable=False)], on_flush=engine.record_flush
            )
            _raise_cardinality_error(
                len(res.rows), allow_none=allow_none, compiled=compiled, stmt=stmt
            )
        await _commit_with_outcome_guard(conn, engine)
    except MultipleResultsError, NoResultError:
        raise
    except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
        await rollback_if_in_tx(conn)
        reraise_wire_error(exc)
    finally:
        engine.release(conn)

    if len(res.rows) == 0:
        if allow_none:
            return None
        _raise_cardinality_error(0, allow_none=False, compiled=compiled, stmt=stmt, error=error)
    return _format_single_result(res, stmt, compiled, result_kind=result_kind)


async def _exec_compiled_in_tx(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[object] | None,
    compiled: CompiledQuery,
    *,
    prefix: Sequence[WireStmt] = (),
    wire_compiled: CompiledQuery | None = None,
    client_json: bool = False,
) -> WireStmtResult:
    if is_sql_cov_active():
        return await run_probed_in_tx(
            conn,
            engine,
            stmt,
            compiled,
            pre_stmts=prefix,
            wire_compiled=wire_compiled,
            client_json=client_json,
        )
    wire = compiled_to_wire(
        wire_compiled if wire_compiled is not None else compiled,
        raw_json=(wire_compiled is not None),
        client_json=client_json,
    )
    batch = [*prefix, wire]
    return (await conn.execute_batch(batch, on_flush=engine.record_flush))[-1]


def _format_single_result(
    res: WireStmtResult,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    result_kind: str | JsonMode,
) -> object:
    if result_kind is JsonMode.SERVER:
        return _extract_server_json(res, single=True, allow_none=False, compiled=compiled)
    if isinstance(result_kind, JsonMode):
        return rows_to_json_bytes(
            res.rows,
            res.columns,
            target=hydration_target(stmt),
            single=True,
            shape_hash=compiled.shape_hash,
        )
    row = hydrate_result(res, stmt)[0]
    return extract_scalar_row(row) if result_kind == "scalar" else row


async def run_copy_in_on_conn(
    conn: PgConnection,
    engine: PoolEngine,
    table: type[Table],
    rows: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[str] | None = None,
    search_path: str | None = None,
) -> int:
    """Prepare rows and execute binary (or text fallback) COPY FROM STDIN on `conn`."""
    _ = search_path
    if not rows:
        return 0
    payload = prepare_copy_in(
        table, rows, by_name=by_name, exclude=exclude, pool_mode=engine.pool_mode
    )
    assert payload is not None
    col_oids = tuple(
        o or oid_for_pg_type_name(t)
        for o, t in zip(payload.param_oids, payload.param_types, strict=True)
    )
    qual = (
        f"{quote_ident(payload.schema)}.{quote_ident(payload.table)}"
        if payload.schema
        else quote_ident(payload.table)
    )
    cols_sql = ", ".join(quote_ident(c) for c in payload.columns)
    use_binary = all(o in BINARY_CAPABLE_OIDS and o != 0 for o in col_oids)
    fmt = "binary" if use_binary else "text"
    sql = f"COPY {qual} ({cols_sql}) FROM STDIN WITH (FORMAT {fmt})"
    return await conn.execute_copy_in(
        sql,
        col_oids,
        (),
        binary=use_binary,
        on_flush=engine.record_flush,
        column_arrays=payload.column_arrays,
    )


async def run_copy_in_standalone(
    engine: PoolEngine,
    table: type[Table],
    rows: Sequence[object],
    *,
    by_name: bool = False,
    exclude: Sequence[str] | None = None,
    search_path: str | None = None,
    local_settings: Sequence[tuple[str, str]] = (),
) -> int:
    reject_temp_drop_copy_outside_tx(table)
    reject_temp_delete_rows_in_tx_pooler(table, engine.pool_mode)
    if not rows:
        return 0
    conn = await engine.acquire()
    need_tx = bool(local_settings) or bool(make_search_path_prefix(engine))
    try:
        if need_tx:
            pre = [
                WireStmt(sql=build_begin_sql()),
                *make_search_path_prefix(engine),
                *make_set_configs_stmt(local_settings),
            ]
            await conn.execute_batch(pre, on_flush=engine.record_flush)
        count = await run_copy_in_on_conn(
            conn,
            engine,
            table,
            rows,
            by_name=by_name,
            exclude=exclude,
            search_path=search_path,
        )
        if need_tx:
            await _commit_with_outcome_guard(conn, engine)
    except BaseException as exc:  # noqa: BLE001 — rollback & re-raise translated error
        if need_tx:
            await rollback_if_in_tx(conn)
        reraise_wire_error(exc)
    else:
        return count
    finally:
        engine.release(conn)


def compile_for_write(
    stmt: Executable[object] | PreparedQuery[object], search_path: str | None
) -> CompiledQuery:
    return compile_statement(stmt, search_path=search_path)


def prepare_stage_batch(
    table: type[Table],
    rows: Sequence[object],
    *,
    options: StageOptions | None,
    pool_mode: PoolMode,
    needs_create: Callable[[str], bool] | None = None,
) -> tuple[str, bool, list[CompiledQuery]]:
    """Validate and compile a `stage()` batch shared by `Transaction` and `Pipeline`."""
    meta = table.__pg_meta__
    if pool_mode is PoolMode.TRANSACTION and meta.temp_mode is OnCommit.DELETE_ROWS:
        raise ValueError(
            f"stage() on {table.__name__} requires temp=OnCommit.DROP under "
            "pool_mode=PoolMode.TRANSACTION"
        )
    key = f"{meta.schema or 'pg_temp'}.{meta.table}"
    create_ddl = True if needs_create is None else needs_create(key)
    eff_opts = (
        dataclasses.replace(options, index_on=())
        if (not create_ddl and options is not None and options.index_on)
        else options
    )
    compiled_batch = compile_stage_batch(
        table,
        rows,
        options=eff_opts,
        by_name=bool(options.by_name) if options is not None else False,
        exclude=options.exclude if options is not None else None,
        pool_mode=pool_mode,
    )
    if not create_ddl and compiled_batch:
        compiled_batch = compiled_batch[1:]
    return key, create_ddl, list(compiled_batch)
