"""Shared read query execution helpers (all/one/scalar/json/stream/explain)."""

import json
from collections.abc import Sequence
from typing import cast, overload

from pgdorm.enums import JsonMode
from pgdorm.model import MultipleResultsError, NoResultError
from pgdorm.query import CompiledQuery, Executable, PreparedQuery
from pgdorm.query._internal import compile_statement, hydration_target
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    execute_standalone_compiled,
    make_search_path_prefix,
    make_set_config_stmt,
    make_set_configs_stmt,
    rollback_if_in_tx,
)
from pgdorm.runtime._exec._exec_helpers import (
    MissingErrorArg,
    QueryErrorContext,
    extract_query_error_context,
    pick_one,
    pick_one_or_none,
)
from pgdorm.runtime._exec._probe_wire import is_sql_cov_active, run_probed_on_conn
from pgdorm.runtime._primitives import (
    ColumnDesc,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    PgConnection,
    PoolEngine,
    PostgresError,
    RowFactoryBuilder,
    WireStmt,
    WireStmtResult,
    extract_scalar_row,
    hydrate_rows,
    parse_explain_plan,
    reraise_wire_error,
    rows_to_json_bytes,
    table_row_factory_for_target,
    translate_wire_error,
)


def compile_for_pool(
    stmt: Executable[object] | PreparedQuery[object], search_path: str | None
) -> CompiledQuery:
    return compile_statement(stmt, search_path=search_path)


def check_one[T](
    rows: list[T],
    *,
    op_tag: str | None = None,
    shape_hash: int | None = None,
    stmt: Executable[object] | PreparedQuery[object] | None = None,
    error: MissingErrorArg = None,
) -> T:
    ctx = (
        extract_query_error_context(stmt, shape_hash=shape_hash)
        if stmt is not None
        else QueryErrorContext(tag=op_tag, shape_hash=shape_hash)
    )
    if op_tag is not None and ctx.tag is None:
        ctx = QueryErrorContext(table=ctx.table, tag=op_tag, shape_hash=ctx.shape_hash)
    return pick_one(rows, ctx=ctx, error=error)


def check_one_or_none[T](
    rows: list[T],
    *,
    op_tag: str | None = None,
    shape_hash: int | None = None,
    stmt: Executable[object] | PreparedQuery[object] | None = None,
) -> T | None:
    ctx = (
        extract_query_error_context(stmt, shape_hash=shape_hash)
        if stmt is not None
        else QueryErrorContext(tag=op_tag, shape_hash=shape_hash)
    )
    if op_tag is not None and ctx.tag is None:
        ctx = QueryErrorContext(table=ctx.table, tag=op_tag, shape_hash=ctx.shape_hash)
    return pick_one_or_none(rows, ctx=ctx)


def hydrate_rows_typed[T](
    rows: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
) -> list[T]:
    # typing-boundary: hydrated rows match Executable[T] result type
    return cast("list[T]", hydrate_rows(rows, columns, target=target))


def hydrate_result[T](res: WireStmtResult, stmt: Executable[T]) -> list[T]:
    target = hydration_target(stmt)
    if target is None and hasattr(stmt, "__pg_nested_plan__"):
        target = stmt
    return hydrate_rows_typed(res.rows, res.columns, target=target)


def _row_factory_for_stmt(
    stmt: Executable[object], *, client_json: bool = False
) -> RowFactoryBuilder | None:
    if client_json:
        return None
    return table_row_factory_for_target(hydration_target(stmt))


async def run_pool_query(
    engine: PoolEngine,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    client_json: bool = False,
) -> WireStmtResult:
    if not is_sql_cov_active():
        return await execute_standalone_compiled(
            engine,
            compiled,
            read_only=read_only,
            local_settings=local_settings,
            client_json=client_json,
            row_factory_builder=_row_factory_for_stmt(stmt, client_json=client_json),
        )
    attempt = 0
    while True:
        conn = await engine.acquire()
        try:
            return await run_probed_on_conn(
                conn,
                engine,
                stmt,
                compiled,
                read_only=read_only,
                local_settings=local_settings,
                client_json=client_json,
            )
        except BaseException as exc:  # noqa: BLE001 — retry stale plan or re-raise translated
            err = translate_wire_error(exc)
            if (
                attempt < 2
                and isinstance(err, PostgresError)
                and err.sqlstate in ("0A000", "26000")
            ):
                conn.clear_prepared_cache()
                attempt += 1
                continue
            reraise_wire_error(exc)
        finally:
            engine.release(conn)


async def _run_server_json(
    engine: PoolEngine,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    single: bool,
    allow_none: bool,
    read_only: bool,
    local_settings: Sequence[tuple[str, str]],
) -> bytes | None:
    wrapped = compiled.wrap_server_json(single=single)
    if is_sql_cov_active():
        conn = await engine.acquire()
        try:
            res = await run_probed_on_conn(
                conn,
                engine,
                stmt,
                compiled,
                read_only=read_only,
                local_settings=local_settings,
                wire_compiled=wrapped,
            )
        except BaseException as exc:  # noqa: BLE001 — translate & re-raise error
            reraise_wire_error(exc)
        finally:
            engine.release(conn)
    else:
        res = await execute_standalone_compiled(
            engine,
            wrapped,
            read_only=read_only,
            local_settings=local_settings,
            raw_json=True,
        )
    return _extract_server_json(res, single=single, allow_none=allow_none, compiled=compiled)


def _check_single_raw_rows(count: int, *, allow_none: bool, compiled: CompiledQuery) -> bool:
    if count > 1:
        raise MultipleResultsError(
            f"Expected {'at most' if allow_none else 'exactly'} 1 row, got {count}",
            tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
        )
    if count == 0:
        if allow_none:
            return False
        raise NoResultError(
            "Expected exactly 1 row, got 0", tag=compiled.op_tag, shape_hash=compiled.shape_hash
        )
    return True


async def run_pool_json(
    engine: PoolEngine,
    stmt: Executable[object],
    compiled: CompiledQuery,
    *,
    mode: JsonMode = JsonMode.SERVER,
    single: bool = False,
    allow_none: bool = False,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> bytes | None:
    if not isinstance(mode, JsonMode):
        raise TypeError(f"mode must be a JsonMode enum member, got {mode!r}")
    if mode is JsonMode.SERVER:
        return await _run_server_json(
            engine,
            stmt,
            compiled,
            single=single,
            allow_none=allow_none,
            read_only=read_only,
            local_settings=local_settings,
        )
    target = hydration_target(stmt)
    res = await run_pool_query(
        engine,
        stmt,
        compiled,
        read_only=read_only,
        local_settings=local_settings,
        client_json=(target is None),
    )
    if single and not _check_single_raw_rows(
        len(res.rows), allow_none=allow_none, compiled=compiled
    ):
        return None
    return rows_to_json_bytes(
        res.rows,
        res.columns,
        target=target,
        single=single,
        shape_hash=compiled.shape_hash,
    )


def _cell_to_json_bytes(val: object) -> bytes | None:
    if val is None:
        return None
    if isinstance(val, (bytes, bytearray, memoryview)):
        return bytes(val)
    if isinstance(val, str):
        return val.encode("utf-8")
    return json.dumps(val, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _read_first_json_cell(res: WireStmtResult) -> bytes | None:
    if not res.rows:
        return None
    val = res.rows[0]
    if isinstance(val, tuple):
        val = val[0]
    return _cell_to_json_bytes(val)


def _extract_server_json(
    res: WireStmtResult,
    *,
    single: bool,
    allow_none: bool,
    compiled: CompiledQuery,
) -> bytes | None:
    if single and len(res.rows) > 1:
        raise MultipleResultsError(
            f"Expected {'at most' if allow_none else 'exactly'} 1 row, got {len(res.rows)}",
            tag=compiled.op_tag,
            shape_hash=compiled.shape_hash,
        )
    raw_bytes = _read_first_json_cell(res)
    if raw_bytes is not None:
        return raw_bytes
    if single and not allow_none:
        raise NoResultError(
            "Expected exactly 1 row, got 0", tag=compiled.op_tag, shape_hash=compiled.shape_hash
        )
    return None if single else b"[]"


def build_explain_sql(compiled_sql: str, options: ExplainOptions) -> str:
    opts = ["FORMAT JSON"]
    if options.analyze:
        opts.append("ANALYZE")
        if not options.timing:
            opts.append("TIMING OFF")
    if options.buffers:
        opts.append("BUFFERS")
    if options.settings:
        opts.append("SETTINGS")
    if options.wal:
        opts.append("WAL")
    if options.generic_plan:
        opts.append("GENERIC_PLAN")
    return f"EXPLAIN ({', '.join(opts)}) {compiled_sql}"


def _build_explain_batch(
    engine: PoolEngine,
    explain_wire: WireStmt,
    opts: ExplainOptions,
    *,
    in_tx: bool,
    force_read_only: bool,
    local_settings: Sequence[tuple[str, str]],
) -> tuple[list[WireStmt], int]:
    batch: list[WireStmt] = []
    if in_tx:
        batch.append(WireStmt(sql="SAVEPOINT _pgdorm_explain", cacheable=False, silent=True))
    else:
        ro_flag = True if force_read_only else (not opts.analyze)
        batch.append(WireStmt(sql=build_begin_sql(read_only=ro_flag)))
        batch.extend(make_search_path_prefix(engine))
        batch.extend(make_set_configs_stmt(local_settings))
    if opts.disable_seqscan:
        batch.append(make_set_config_stmt("enable_seqscan", "off", silent=in_tx))
    target_idx = len(batch)
    batch.append(explain_wire)
    if in_tx:
        batch.append(
            WireStmt(sql="ROLLBACK TO SAVEPOINT _pgdorm_explain", cacheable=False, silent=True)
        )
        batch.append(
            WireStmt(sql="RELEASE SAVEPOINT _pgdorm_explain", cacheable=False, silent=True)
        )
    else:
        batch.append(WireStmt(sql="ROLLBACK"))
    return batch, target_idx


async def _cleanup_failed_explain(conn: PgConnection, *, in_tx: bool) -> None:
    if conn.is_closed or conn.poisoned:
        return
    if in_tx and conn.tx_status == b"E":
        try:
            await conn.execute_batch(
                [
                    WireStmt(
                        sql="ROLLBACK TO SAVEPOINT _pgdorm_explain",
                        cacheable=False,
                        silent=True,
                    ),
                    WireStmt(
                        sql="RELEASE SAVEPOINT _pgdorm_explain",
                        cacheable=False,
                        silent=True,
                    ),
                ]
            )
        except BaseException:  # noqa: BLE001 — poison broken conn without masking error
            conn.poisoned = True
    elif not in_tx:
        await rollback_if_in_tx(conn)


def _make_explain_wire(compiled: CompiledQuery, opts: ExplainOptions) -> WireStmt:
    base_wire = compiled_to_wire(compiled)
    return WireStmt(
        sql=build_explain_sql(compiled.sql, opts),
        params=base_wire.params,
        param_oids=base_wire.param_oids,
        result_binary=False,
        cacheable=False,
        raw_json=True,
    )


async def _exec_explain_batch(
    conn: PgConnection,
    compiled_sql: str,
    batch: list[WireStmt],
    target_idx: int,
    *,
    in_tx: bool,
    policy: ExplainPolicy | None,
) -> ExplainPlan:
    try:
        results = await conn.execute_batch(batch)
    except BaseException:
        await _cleanup_failed_explain(conn, in_tx=in_tx)
        raise
    res = results[target_idx]
    if res.rows:
        val = res.rows[0]
        if isinstance(val, tuple):
            val = val[0]
        if isinstance(val, (bytes, bytearray, memoryview)):
            raw_json = bytes(val).decode("utf-8")
        else:
            raw_json = val if isinstance(val, str) else json.dumps(val)
    else:
        raw_json = "[]"
    return parse_explain_plan(compiled_sql, raw_json, policy=policy)


async def run_explain_on_conn(
    conn: PgConnection,
    engine: PoolEngine,
    compiled: CompiledQuery,
    *,
    options: ExplainOptions | None = None,
    policy: ExplainPolicy | None = None,
    in_tx: bool = False,
    force_read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> ExplainPlan:
    opts = options or ExplainOptions()
    explain_wire = _make_explain_wire(compiled, opts)
    batch, target_idx = _build_explain_batch(
        engine,
        explain_wire,
        opts,
        in_tx=in_tx,
        force_read_only=force_read_only,
        local_settings=local_settings,
    )
    return await _exec_explain_batch(
        conn, compiled.sql, batch, target_idx, in_tx=in_tx, policy=policy
    )


async def run_tx_explain_on_conn(
    conn: PgConnection,
    engine: PoolEngine,
    compiled: CompiledQuery,
    *,
    options: ExplainOptions | None = None,
    policy: ExplainPolicy | None = None,
    begin_prefix: Sequence[WireStmt] = (),
) -> ExplainPlan:
    opts = options or ExplainOptions()
    explain_wire = _make_explain_wire(compiled, opts)
    batch, target_idx = _build_explain_batch(
        engine,
        explain_wire,
        opts,
        in_tx=True,
        force_read_only=False,
        local_settings=(),
    )
    if begin_prefix:
        batch = [*begin_prefix, *batch]
        target_idx += len(begin_prefix)
    return await _exec_explain_batch(
        conn, compiled.sql, batch, target_idx, in_tx=True, policy=policy
    )


@overload
def unpack_scalar_list[V](rows: Sequence[tuple[V]]) -> list[V]: ...


@overload
def unpack_scalar_list(rows: Sequence[object]) -> list[object]: ...


def unpack_scalar_list(rows: Sequence[object]) -> list[object]:
    return [extract_scalar_row(r) for r in rows]


class _ReadExecutor:
    """Marker base class identifying read-only query executors."""

    __slots__ = ()
