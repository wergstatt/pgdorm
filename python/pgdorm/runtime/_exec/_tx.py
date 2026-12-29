"""Read-write `Transaction` supporting DML, COPY IN, staging, locks, and keyed fixpoint loops."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from types import TracebackType
from typing import cast

from pgdorm.enums import OnCommit, PoolMode, TableLockMode
from pgdorm.model import PartitionBounds, Table
from pgdorm.query import Executable, KeyedSeed, KeyedStepInput, StageOptions
from pgdorm.query._internal import compile_lock_table_batch
from pgdorm.runtime._exec._compile_wire import compiled_to_wire
from pgdorm.runtime._exec._ddl_ops import (
    ensure_temp_table_initialized,
    execute_attach_partition,
    execute_create_partitions,
)
from pgdorm.runtime._exec._exec_api import _WriteExecutor
from pgdorm.runtime._exec._keyed_fixpoint import run_iterate_keyed
from pgdorm.runtime._exec._pipeline import Pipeline, ReadPipeline
from pgdorm.runtime._exec._read_tx import OnCommitCb, ReadTransaction
from pgdorm.runtime._exec._savepoint import Savepoint
from pgdorm.runtime._exec._tx_settings import (
    _commit_tx_on_exit,
    _commit_tx_with_callbacks_shielded,
    _rollback_tx_on_exit,
    materialize_tx_local_settings,
)
from pgdorm.runtime._exec._write_executor import (
    prepare_stage_batch,
    reject_temp_delete_rows_in_tx_pooler,
    run_copy_in_on_conn,
)
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    KeyedFixpointResult,
    PgErrorFields,
    PoolEngine,
    TransactionTimeoutError,
    TxOptions,
    build_advisory_lock_stmt,
    duration_to_seconds,
    extract_scalar_row,
    hydrate_rows,
    pg_error_from_fields,
)

_PipelineContext = ReadPipeline
_ = Savepoint  # re-exported via _tx.py


class Transaction(_WriteExecutor, ReadTransaction):
    """Read-write transactional handle supporting DML, COPY IN, staging, locks, and on_commit."""

    __slots__ = ()

    def _before_write(self) -> None:
        self._require_open()

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]:
        return self._exec_stream(stmt, batch_size=batch_size)

    def on_commit(self, callback: OnCommitCb) -> None:
        self._require_open()
        if not callable(callback):
            raise TypeError(f"on_commit() expects a callable, got {type(callback).__name__}")
        self._on_commit_cbs.append(callback)

    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int:
        reject_temp_delete_rows_in_tx_pooler(table, self._pool_mode)
        async with self._op_lock:
            self._require_open()
            await self._drain_active_stream_unlocked()
            if not rows:
                return 0
            if not self._begun:
                await self._exec_raw_unlocked(self._build_begin_prefix())
            return await self._guarded(
                run_copy_in_on_conn(
                    self._conn,
                    self._engine,
                    table,
                    rows,
                    by_name=by_name,
                    exclude=exclude,
                    search_path=self._search_path,
                )
            )

    async def stage(
        self,
        table: type[Table],
        rows: Sequence[object],
        options: StageOptions | None = None,
    ) -> None:
        self._require_open()
        await self._drain_active_stream()
        key, create_ddl, compiled_batch = prepare_stage_batch(
            table,
            rows,
            options=options,
            pool_mode=self._pool_mode,
            needs_create=lambda k: (
                ensure_temp_table_initialized(self._conn, table) and k not in self._tx_temp_tables
            ),
        )
        await self._ensure_begun_and_exec(
            [compiled_to_wire(q, engine=self._engine) for q in compiled_batch]
        )
        self._tx_temp_tables.add(key)
        if create_ddl and table.__pg_meta__.temp_mode is OnCommit.DELETE_ROWS:
            self._pending_temp_tables.add(key)

    async def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode = TableLockMode.SHARE_UPDATE_EXCLUSIVE,
        timeout: float | timedelta | None = None,  # noqa: ASYNC109 — PG lock_timeout API
        nowait: bool = False,
        reason: str | None = None,
    ) -> None:
        self._require_open()
        await self._drain_active_stream()
        batch = compile_lock_table_batch(
            tables, mode=mode, timeout=timeout, nowait=nowait, reason=reason
        )
        await self._ensure_begun_and_exec([compiled_to_wire(q, engine=self._engine) for q in batch])

    async def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None:
        self._require_open()
        await self._drain_active_stream()
        compiled = self._compile(build_advisory_lock_stmt(key, shared=shared, try_lock=False))
        await self._ensure_begun_and_exec([compiled_to_wire(compiled, engine=self._engine)])

    async def try_advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> bool:
        self._require_open()
        await self._drain_active_stream()
        compiled = self._compile(build_advisory_lock_stmt(key, shared=shared, try_lock=True))
        res = (
            await self._ensure_begun_and_exec([compiled_to_wire(compiled, engine=self._engine)])
        )[0]
        return bool(extract_scalar_row(hydrate_rows(res.rows, res.columns)[0]))

    async def _begin_unlocked(self) -> None:
        self._require_open()
        await self._drain_active_stream_unlocked()
        if not self._begun:
            await self._exec_raw_unlocked(self._build_begin_prefix())

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        async with self._op_lock:
            await self._begin_unlocked()
            return await self._guarded(
                execute_create_partitions(
                    self._engine, parent, specs, if_not_exists=if_not_exists, conn=self._conn
                )
            )

    async def attach_partition(
        self, parent: type[Table], partition: type[Table] | str, *, bounds: PartitionBounds
    ) -> str:
        async with self._op_lock:
            await self._begin_unlocked()
            return await self._guarded(
                execute_attach_partition(
                    self._engine, parent, partition, bounds=bounds, conn=self._conn
                )
            )

    async def iterate_keyed[T: Table](
        self,
        state_table: type[T],
        *,
        seed: KeyedSeed = None,
        step: KeyedStepInput[T],
        max_rounds: int = 64,
    ) -> KeyedFixpointResult[T]:
        self._require_open()
        await self._drain_active_stream()
        return await run_iterate_keyed(
            self, state_table, seed=seed, step=step, max_rounds=max_rounds
        )

    def pipeline(self, *, commit: bool = False) -> Pipeline:
        self._require_open()
        if commit and self._savepoint_depth > 0:
            raise RuntimeError("Cannot use pipeline(commit=True) inside an active savepoint")
        return Pipeline(
            self._engine,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            tx=self,
            commit=commit,
            read_only=False,
        )


class _TxContext[TxT: ReadTransaction]:
    """Async context manager acquiring a connection and managing Transaction lifecycle."""

    __slots__ = (
        "_engine",
        "_local_settings",
        "_options",
        "_pool_mode",
        "_search_path",
        "_tx",
        "_tx_cls",
    )

    def __init__(
        self,
        engine: PoolEngine,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        options: TxOptions,
        read_only: bool = False,
        tx_cls: type[ReadTransaction] | None = None,
    ) -> None:
        self._engine = engine
        self._search_path = search_path
        self._pool_mode = pool_mode
        self._options = options
        self._local_settings = materialize_tx_local_settings(options)
        self._tx_cls = (
            tx_cls if tx_cls is not None else (ReadTransaction if read_only else Transaction)
        )
        self._tx: ReadTransaction | None = None

    async def __aenter__(self) -> TxT:
        conn = await self._engine.acquire()
        timeout_s = duration_to_seconds(self._options.timeout)
        deadline = asyncio.get_running_loop().time() + timeout_s if timeout_s is not None else None
        tx = self._tx_cls(
            self._engine,
            conn,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
            options=self._options,
            local_settings=self._local_settings,
            deadline=deadline,
        )
        self._tx = tx
        return cast(TxT, tx)  # typing-boundary: _tx_cls is type[TxT] bound to ReadTransaction

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        tx = self._tx
        if tx is None:
            return  # pragma: no cover  # _TxContext.__aexit__ called without prior __aenter__
        try:
            if exc_type is not None:
                try:
                    await tx._drain_active_stream()
                except Exception:  # noqa: BLE001 — never mask original unwinding exception
                    tx._conn.poisoned = True
                except BaseException:
                    tx._conn.poisoned = True
                    raise
                if not tx._committed:
                    await _rollback_tx_on_exit(tx, unwinding=True)
                return
            await tx._drain_active_stream()
            if tx._committed:
                return
            if tx._aborted or tx._conn.tx_status == b"E":
                await _rollback_tx_on_exit(tx, unwinding=False)
                raise pg_error_from_fields(
                    PgErrorFields(
                        sqlstate="25P02",
                        message=(
                            "current transaction is aborted, commands ignored until end of "
                            "transaction block"
                        ),
                    )
                )
            if tx._deadline is not None and (
                tx._deadline - asyncio.get_running_loop().time() <= 0.0
            ):
                await _rollback_tx_on_exit(tx, unwinding=True)
                raise TransactionTimeoutError(
                    f"Transaction exceeded wall-clock timeout ({tx._options.timeout})"
                )
            if tx._on_commit_cbs:
                await _commit_tx_with_callbacks_shielded(tx)
            else:
                await _commit_tx_on_exit(tx)
                await tx._finish_fused_commit()
        finally:
            self._engine.release(tx._conn)
            self._tx = None
