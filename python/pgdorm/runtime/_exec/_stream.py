"""Server-side streaming cursor (`RowStream`) helpers for pools and transactions."""

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from typing import Self

from pgdorm.query import CompiledQuery
from pgdorm.query._internal import hydration_target
from pgdorm.runtime._exec._compile_wire import (
    build_begin_sql,
    compiled_to_wire,
    make_search_path_prefix,
    make_set_config_stmt,
    make_set_configs_stmt,
)
from pgdorm.runtime._exec._exec_helpers import _RESTORE_ST_STMT, _SAVE_ST_STMT
from pgdorm.runtime._exec._probe_pipeline import run_stream_probe_before_portal
from pgdorm.runtime._exec._probe_wire import _merge_flushes, is_sql_cov_active
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    PgConnection,
    PgWireError,
    PoolEngine,
    WireStmt,
    hydrate_rows,
    stream_query_batches,
    translate_wire_error,
)


class RowStream[RetT]:
    """Server-side portal row-batch async iterator returned by `Pool.stream(...)`."""

    __slots__ = ("_gen", "_on_del")

    def __init__(
        self,
        gen: AsyncGenerator[list[RetT]],
        *,
        on_del: list[object] | None = None,
    ) -> None:
        self._gen = gen
        self._on_del = on_del

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> list[RetT]:
        return await self._gen.__anext__()

    async def aclose(self) -> None:
        try:
            await self._gen.aclose()
        finally:
            if self._on_del is not None:
                self._on_del.clear()

    def __del__(self) -> None:
        state = self._on_del
        if state and len(state) == 2:
            engine, conn = state[0], state[1]
            state.clear()
            if isinstance(engine, PoolEngine) and isinstance(conn, PgConnection):
                conn.poisoned = True
                engine.release(conn)


async def _stream_from_pool_gen(
    engine: PoolEngine,
    stmt: object,
    compiled: CompiledQuery,
    *,
    batch_size: int = 1000,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    del_state: list[object],
) -> AsyncGenerator[list[object]]:
    conn = await engine.acquire()
    del_state.extend((engine, conn))
    inner: AsyncGenerator[tuple[tuple[object, ...], list[bytes]]] | None = None
    try:
        if is_sql_cov_active():
            await run_stream_probe_before_portal(
                conn,
                engine,
                stmt,
                compiled,
                in_tx=False,
                read_only=read_only,
                local_settings=local_settings,
            )
        wire = compiled_to_wire(compiled)
        timeout_ms: int | None = getattr(compiled, "timeout_ms", None)
        prefix: list[WireStmt] = []
        suffix: list[WireStmt] = []
        sp_prefix = make_search_path_prefix(engine)
        need_tx = read_only or bool(local_settings) or bool(sp_prefix) or timeout_ms is not None
        if need_tx:
            prefix.append(WireStmt(sql=build_begin_sql(read_only=True if read_only else None)))
            prefix.extend(sp_prefix)
            pairs = list(local_settings)
            if timeout_ms is not None:
                pairs.append(("statement_timeout", f"{timeout_ms}ms"))
            prefix.extend(make_set_configs_stmt(pairs))
            suffix.append(WireStmt(sql="COMMIT"))
        target = hydration_target(stmt)
        inner = stream_query_batches(  # ty: ignore[invalid-assignment]
            conn,
            wire,
            batch_size=batch_size,
            prefix_stmts=prefix,
            suffix_stmts=suffix,
            on_flush=engine.record_flush,
        )
        assert inner is not None
        async for cols, raw_batch in inner:
            yield hydrate_rows(raw_batch, cols, target=target)  # ty: ignore[invalid-argument-type]
    except BaseException as exc:
        conn.poisoned = True
        if isinstance(exc, Exception):
            raise translate_wire_error(exc) from exc
        raise
    finally:
        if inner is not None:
            await inner.aclose()
        if del_state:
            del_state.clear()
            engine.release(conn)


def stream_from_pool(
    engine: PoolEngine,
    stmt: object,
    compiled: CompiledQuery,
    *,
    batch_size: int = 1000,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> RowStream[object]:
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}")
    del_state: list[object] = []
    return RowStream(
        _stream_from_pool_gen(
            engine,
            stmt,
            compiled,
            batch_size=batch_size,
            read_only=read_only,
            local_settings=local_settings,
            del_state=del_state,
        ),
        on_del=del_state,
    )


async def stream_from_tx(
    conn: PgConnection,
    engine: PoolEngine,
    stmt: object,
    compiled: CompiledQuery,
    *,
    batch_size: int,
    begin_prefix: list[WireStmt],
    local_settings: Sequence[tuple[str, str]],
    on_done: Callable[[], None],
) -> AsyncIterator[list[object]]:
    prefix = list(begin_prefix)
    suffix: list[WireStmt] = []
    pre_flushes: list[BatchFlushSummary] = []
    if is_sql_cov_active():
        if prefix:
            await conn.execute_batch(prefix, on_flush=pre_flushes.append)
            prefix = []
        await run_stream_probe_before_portal(
            conn,
            engine,
            stmt,
            compiled,
            in_tx=True,
            local_settings=local_settings,
        )
    timeout_ms: int | None = getattr(compiled, "timeout_ms", None)
    if timeout_ms is not None:
        prefix.extend(
            (
                _SAVE_ST_STMT,
                make_set_config_stmt("statement_timeout", f"{timeout_ms}ms", silent=True),
            )
        )
        suffix.append(_RESTORE_ST_STMT)
    wire = compiled_to_wire(compiled)
    target = hydration_target(stmt)

    def _on_stream_flush(summary: BatchFlushSummary) -> None:
        if pre_flushes:
            merged = _merge_flushes([*pre_flushes, summary])
            pre_flushes.clear()
            if merged is not None:
                engine.record_flush(merged)
            return
        engine.record_flush(summary)

    inner = stream_query_batches(
        conn,
        wire,
        batch_size=batch_size,
        prefix_stmts=prefix,
        suffix_stmts=suffix,
        on_flush=_on_stream_flush if pre_flushes else engine.record_flush,
        keep_conn_alive=True,
    )
    try:
        async for cols, raw_batch in inner:
            yield hydrate_rows(raw_batch, cols, target=target)
    except PgWireError as exc:
        raise translate_wire_error(exc) from exc
    finally:
        await inner.aclose()  # ty: ignore[missing-attribute]
        on_done()
