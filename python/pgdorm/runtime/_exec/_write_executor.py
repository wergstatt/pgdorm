"""Write execution helpers: multi-row DML rollback atomicity, binary/text COPY IN, staging."""

from collections.abc import Sequence

from pgdorm.enums import JsonMode, OnCommit, PoolMode
from pgdorm.model import (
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
    Insert,
    InsertMany,
    Merge,
    Returning,
    Update,
    UpdateMany,
    WithQuery,
)
from pgdorm.query._internal import (
    compile_statement,
    hydration_target,
    prepare_copy_in,
)
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    make_search_path_prefix,
    make_set_configs_stmt,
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
    PgWireError,
    PoolEngine,
    WireStmt,
    WireStmtResult,
    encode_copy_binary_chunks,
    encode_copy_text_chunks,
    execute_copy_in,
    extract_scalar_row,
    oid_for_pg_type_name,
    rows_to_json_bytes,
    translate_wire_error,
)


def _collect_and_terms(exprs: Sequence[object]) -> list[object]:
    terms: list[object] = []
    for item in exprs:
        node = getattr(item, "node", item)
        if getattr(node, "op", None) == "AND":
            sub_items = getattr(node, "items", None)
            if isinstance(sub_items, tuple):
                terms.extend(_collect_and_terms(sub_items))
                continue
        terms.append(node)
    return terms


def _single_unique_col_names(tbl: type[Table]) -> set[str]:
    names: set[str] = set()
    pk_cols: tuple[str, ...] = getattr(tbl, "__pg_pk_order__", ())
    if len(pk_cols) == 1:
        names.add(pk_cols[0])
    for cname, col in getattr(tbl, "__pg_columns__", {}).items():
        if getattr(col, "unique", False):
            names.add(cname)
    for uq in getattr(tbl, "__pg_resolved_uniques__", ()):
        cols: tuple[str, ...] = getattr(uq, "columns", ())
        if len(cols) == 1:
            names.add(cols[0])
    return names


def _extract_raw_where_preds(stmt: object) -> Sequence[object]:
    where_preds = getattr(stmt, "where_preds", None)
    if isinstance(where_preds, tuple):
        return where_preds
    single = getattr(stmt, "_where", None) or getattr(stmt, "where_expr", None)
    return () if single is None else (single,)


def _is_single_pk_predicate(stmt: object, tbl: type[Table] | None) -> bool:
    if tbl is None:
        return False
    unique_cols = _single_unique_col_names(tbl)
    raw_preds = _extract_raw_where_preds(stmt)
    if not unique_cols or not raw_preds:
        return False
    for node in _collect_and_terms(raw_preds):
        if getattr(node, "op", None) != "=":
            continue
        left = getattr(node, "left", None)
        lname = getattr(left, "name", None) or getattr(left, "col_name", None)
        if isinstance(lname, str) and lname in unique_cols:
            return True
    return False


def _unwrap_dml_stmt(stmt: object) -> object:
    if isinstance(stmt, BoundQuery):
        stmt = (
            getattr(stmt, "query", None)
            or getattr(stmt, "_stmt", None)
            or getattr(stmt, "prepared", stmt)
        )
        stmt = getattr(stmt, "statement", None) or getattr(stmt, "_stmt", stmt)
    if isinstance(stmt, WithQuery) or (hasattr(stmt, "ctes") and hasattr(stmt, "query")):
        stmt = getattr(stmt, "query", stmt)
    if isinstance(stmt, Returning):
        stmt = getattr(stmt, "stmt", None) or getattr(stmt, "dml", stmt)
    return stmt


def _is_multi_row_capable_dml(stmt: object) -> bool:
    """Return True if DML could mutate >1 row and needs TX rollback on cardinality error."""
    stmt = _unwrap_dml_stmt(stmt)
    if isinstance(stmt, (InsertMany, UpdateMany, Merge)):
        return True
    if isinstance(stmt, Insert):
        return (
            getattr(stmt, "_from_select", None) is not None
            or getattr(stmt, "from_select_query", None) is not None
        )
    if isinstance(stmt, (Update, Delete)):
        if getattr(stmt, "from_sources", None) or getattr(stmt, "using_sources", None):
            return True
        tbl = getattr(stmt, "table", None) or getattr(stmt, "_table", None)
        return not _is_single_pk_predicate(stmt, tbl)
    return False


def reject_temp_drop_copy_outside_tx(table: type[Table]) -> None:
    if getattr(table, "__pg_temp_mode__", None) is OnCommit.DROP:
        raise QueryBuildError(
            f"copy_in() on temp=OnCommit.DROP table {table.__name__} requires an active "
            "pool.transaction() block"
        )


def reject_temp_delete_rows_in_tx_pooler(table: type[Table], pool_mode: PoolMode) -> None:
    if (
        pool_mode is PoolMode.TRANSACTION
        and getattr(table, "__pg_temp_mode__", None) is OnCommit.DELETE_ROWS
    ):
        raise QueryBuildError(
            f"temp=OnCommit.DELETE_ROWS table {table.__name__} is incompatible with "
            "pool_mode=PoolMode.TRANSACTION; use temp=OnCommit.DROP instead"
        )


def _raise_cardinality_error(
    count: int,
    *,
    allow_none: bool,
    compiled: CompiledQuery,
    stmt: object = None,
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


async def run_atomic_single_dml(
    engine: PoolEngine,
    stmt: object,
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
    conn = await engine.acquire()
    try:
        prefix: list[WireStmt] = [
            WireStmt(sql=build_begin_sql()),
            *make_search_path_prefix(engine),
            *make_set_configs_stmt(local_settings),
        ]
        res = await _exec_compiled_in_tx(
            conn, engine, stmt, compiled, prefix=prefix, wire_compiled=wire_compiled
        )
        if len(res.raw_rows) > 1:
            await conn.execute_batch(
                [WireStmt(sql="ROLLBACK", cacheable=False)], on_flush=engine.record_flush
            )
            _raise_cardinality_error(
                len(res.raw_rows), allow_none=allow_none, compiled=compiled, stmt=stmt
            )
        await conn.execute_batch([WireStmt(sql="COMMIT")], on_flush=engine.record_flush)
        if len(res.raw_rows) == 0:
            if allow_none:
                return None
            _raise_cardinality_error(0, allow_none=False, compiled=compiled, stmt=stmt, error=error)
        return _format_single_result(res, stmt, compiled, result_kind=result_kind)
    except MultipleResultsError, NoResultError:
        raise
    except BaseException as exc:
        if error is not None and not isinstance(exc, PgWireError):
            raise
        if conn.tx_status in (b"T", b"E"):
            await conn.execute_batch([WireStmt(sql="ROLLBACK", cacheable=False, silent=True)])
        raise translate_wire_error(exc) from exc
    finally:
        engine.release(conn)


async def _exec_compiled_in_tx(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: object,
    compiled: CompiledQuery,
    *,
    prefix: Sequence[WireStmt] = (),
    wire_compiled: CompiledQuery | None = None,
) -> WireStmtResult:
    if is_sql_cov_active():
        return await run_probed_in_tx(
            conn, engine, stmt, compiled, pre_stmts=prefix, wire_compiled=wire_compiled
        )
    wire = compiled_to_wire(wire_compiled if wire_compiled is not None else compiled)
    batch = [*prefix, wire]
    return (await conn.execute_batch(batch, on_flush=engine.record_flush))[-1]


def _format_single_result(
    res: WireStmtResult,
    stmt: object,
    compiled: CompiledQuery,
    *,
    result_kind: str | JsonMode,
) -> object:
    if result_kind is JsonMode.SERVER:
        return _extract_server_json(res, single=True, allow_none=False, compiled=compiled)
    if isinstance(result_kind, JsonMode):
        return rows_to_json_bytes(
            res.raw_rows,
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
    row_tuples = list(zip(*payload.column_arrays, strict=True))
    qual = (
        f"{quote_ident(payload.schema)}.{quote_ident(payload.table)}"
        if payload.schema
        else quote_ident(payload.table)
    )
    cols_sql = ", ".join(quote_ident(c) for c in payload.columns)
    use_binary = all(o in BINARY_CAPABLE_OIDS and o != 0 for o in col_oids)
    if use_binary:
        sql = f"COPY {qual} ({cols_sql}) FROM STDIN WITH (FORMAT binary)"
        chunks = encode_copy_binary_chunks(row_tuples, col_oids)
    else:
        sql = f"COPY {qual} ({cols_sql}) FROM STDIN WITH (FORMAT text)"
        chunks = encode_copy_text_chunks(row_tuples)
    return await execute_copy_in(conn, sql, chunks, on_flush=engine.record_flush)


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
            await conn.execute_batch([WireStmt(sql="COMMIT")], on_flush=engine.record_flush)
    except BaseException as exc:
        if need_tx and conn.tx_status in (b"T", b"E"):
            await conn.execute_batch([WireStmt(sql="ROLLBACK", cacheable=False, silent=True)])
        raise translate_wire_error(exc) from exc
    else:
        return count
    finally:
        engine.release(conn)


def compile_for_write(stmt: object, search_path: str | None) -> CompiledQuery:
    return compile_statement(stmt, search_path=search_path)  # ty: ignore[invalid-argument-type]


class _WriteExecutor:
    """Marker base class identifying read-write query executors."""

    __slots__ = ()
