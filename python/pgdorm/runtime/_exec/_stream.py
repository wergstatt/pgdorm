"""Server-side streaming cursor (`RowStream`) helpers for pools and transactions."""

import asyncio
from collections.abc import AsyncGenerator, Callable, Sequence
from typing import Self

from pgdorm.query import CompiledQuery, Executable
from pgdorm.query._internal import hydration_target
from pgdorm.runtime._exec._compile_wire import (
    TxEnvelope,
    compiled_to_wire,
    make_set_config_stmt,
)
from pgdorm.runtime._exec._exec_helpers import _RESTORE_ST_STMT, _SAVE_ST_STMT
from pgdorm.runtime._exec._read_executor import hydrate_rows_typed
from pgdorm.runtime._exec._runner import active_runner
from pgdorm.runtime._primitives import (
    BatchFlushSummary,
    ColumnDesc,
    PgConnection,
    PgWireError,
    PoolEngine,
    StreamInterruptedError,
    WireStmt,
    reraise_wire_error,
    stream_query_batches,
    table_row_factory_for_target,
)
from pgdorm.runtime._primitives import merge_flush_summaries as _merge_flushes


class RowStream[RetT]:
    """Server-side portal row-batch async iterator from `Pool.stream()` or `tx.stream()`."""

    __slots__ = ("_gen", "_interrupted", "_lock", "_on_del")

    def __init__(
        self,
        gen: AsyncGenerator[list[RetT]],
        *,
        on_del: list[object] | None = None,
        lock: asyncio.Lock | None = None,
    ) -> None:
        self._gen = gen
        self._interrupted = False
        self._lock = lock
        self._on_del = on_del

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> list[RetT]:
        try:
            if self._lock is not None:
                async with self._lock:
                    return await self._gen.__anext__()
            return await self._gen.__anext__()
        except StopAsyncIteration:
            if self._interrupted:
                raise StreamInterruptedError(
                    "Transaction stream ended early because another statement ran on the same "
                    "transaction; use a separate connection or keyset pagination when running "
                    "statements while iterating."
                ) from None
            raise

    async def _close_unlocked(self) -> None:
        try:
            await self._gen.aclose()
        finally:
            if self._on_del is not None:
                self._on_del.clear()

    async def interrupt(self) -> None:
        self._interrupted = True
        await self._close_unlocked()

    async def aclose(self) -> None:
        if self._lock is not None:
            async with self._lock:
                await self._close_unlocked()
        else:
            await self._close_unlocked()

    def __del__(self) -> None:
        state = self._on_del
        if state and len(state) == 2:
            engine, conn = state[0], state[1]
            state.clear()
            if isinstance(engine, PoolEngine) and isinstance(conn, PgConnection):
                conn.poisoned = True
                engine.release(conn)


async def _stream_from_pool_gen[T](
    engine: PoolEngine,
    stmt: Executable[T],
    compiled: CompiledQuery,
    *,
    batch_size: int = 1000,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
    del_state: list[object],
) -> AsyncGenerator[list[T]]:
    conn = await engine.acquire()
    del_state.extend((engine, conn))
    inner: AsyncGenerator[tuple[tuple[ColumnDesc, ...], list[object]]] | None = None
    try:
        await active_runner().prepare_stream(
            conn,
            engine,
            stmt,
            compiled,
            in_tx=False,
            read_only=read_only,
            local_settings=local_settings,
        )
        target = hydration_target(stmt)
        wire = compiled_to_wire(
            compiled, row_factory_builder=table_row_factory_for_target(target), engine=engine
        )
        env = TxEnvelope.for_standalone(
            engine,
            read_only=read_only,
            local_settings=local_settings,
            timeout_ms=compiled.timeout_ms,
            silent=True,
            silent_settings=False,
        )
        inner = stream_query_batches(
            conn,
            wire,
            batch_size=batch_size,
            prefix_stmts=list(env.prefix),
            suffix_stmts=list(env.suffix),
            on_flush=engine.record_flush,
        )
        async for cols, batch_rows in inner:
            yield hydrate_rows_typed(batch_rows, cols, target=target)
    except BaseException as exc:  # noqa: BLE001 — poison conn & re-raise translated error
        conn.poisoned = True
        reraise_wire_error(exc)
    finally:
        try:
            if inner is not None:
                await inner.aclose()
        except BaseException:
            conn.poisoned = True
            raise
        finally:
            if del_state:
                del_state.clear()
                engine.release(conn)


def stream_from_pool[T](
    engine: PoolEngine,
    stmt: Executable[T],
    compiled: CompiledQuery,
    *,
    batch_size: int = 1000,
    read_only: bool = False,
    local_settings: Sequence[tuple[str, str]] = (),
) -> RowStream[T]:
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


async def stream_from_tx[T](
    conn: PgConnection,
    engine: PoolEngine,
    stmt: Executable[T],
    compiled: CompiledQuery,
    *,
    batch_size: int,
    begin_prefix: list[WireStmt],
    local_settings: Sequence[tuple[str, str]],
    on_done: Callable[[], None],
) -> AsyncGenerator[list[T]]:
    prefix, pre_flushes = await active_runner().prepare_stream(
        conn,
        engine,
        stmt,
        compiled,
        in_tx=True,
        local_settings=local_settings,
        prefix=list(begin_prefix),
    )
    suffix: list[WireStmt] = []
    timeout_ms = compiled.timeout_ms
    if timeout_ms is not None:
        prefix.extend(
            (
                _SAVE_ST_STMT,
                make_set_config_stmt("statement_timeout", f"{timeout_ms}ms", silent=True),
            )
        )
        suffix.append(_RESTORE_ST_STMT)
    target = hydration_target(stmt)
    wire = compiled_to_wire(
        compiled, row_factory_builder=table_row_factory_for_target(target), engine=engine
    )

    def _on_stream_flush(summary: BatchFlushSummary) -> None:
        merged = _merge_flushes([*pre_flushes, summary])
        pre_flushes.clear()
        assert merged is not None
        engine.record_flush(
            BatchFlushSummary(
                sync_count=2,
                wall_us=merged.wall_us,
                statements=merged.statements,
                error_sqlstate=merged.error_sqlstate,
                error_message=merged.error_message,
            )
        )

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
        async for cols, batch_rows in inner:
            yield hydrate_rows_typed(batch_rows, cols, target=target)
    except PgWireError as exc:
        reraise_wire_error(exc)
    finally:
        try:
            await inner.aclose()
        except BaseException:
            conn.poisoned = True
            raise
        finally:
            on_done()
