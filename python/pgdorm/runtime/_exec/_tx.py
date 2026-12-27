"""Read-write `Transaction` supporting DML, COPY IN, staging, locks, and keyed fixpoint loops."""

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from typing import overload

from pgdorm.enums import JsonMode, OnCommit, PoolMode, TableLockMode
from pgdorm.model import (
    BoundCol,
    Create,
    Expr,
    ExprBase,
    OptimisticLockError,
    PartitionBounds,
    Patch,
    Table,
)
from pgdorm.query import (
    Executable,
    KeyedSeed,
    KeyedStepInput,
    StageOptions,
    insert_many,
    select_expr,
)
from pgdorm.query._internal import (
    compile_lock_table_batch,
    compile_stage_batch,
)
from pgdorm.runtime._exec._compile_wire import compiled_to_wire
from pgdorm.runtime._exec._ddl_ops import (
    ensure_temp_table_initialized,
    execute_attach_partition,
    execute_create_partitions,
)
from pgdorm.runtime._exec._exec_helpers import MissingErrorArg
from pgdorm.runtime._exec._keyed_fixpoint import run_iterate_keyed
from pgdorm.runtime._exec._pipeline import Pipeline, ReadPipeline
from pgdorm.runtime._exec._read_executor import unpack_scalar_list
from pgdorm.runtime._exec._read_tx import _MISSING, OnCommitCb, ReadTransaction
from pgdorm.runtime._exec._savepoint import Savepoint
from pgdorm.runtime._exec._tx_settings import _TxContext as _BaseTxContext
from pgdorm.runtime._exec._write_executor import (
    reject_temp_delete_rows_in_tx_pooler,
    run_copy_in_on_conn,
)
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    Channel,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    KeyedFixpointResult,
    NotifyPayload,
    PgKeyValue,
    PgWireError,
    PoolEngine,
    TxOptions,
    build_advisory_lock_stmt,
    build_delete_stmt,
    build_insert_many_stmt,
    build_insert_stmt,
    build_notify_stmt,
    build_update_stmt,
    build_versioned_delete_stmt,
    build_versioned_update_stmt,
    extract_scalar_row,
    hydrate_rows,
    is_insert_row_sequence,
    optimistic_lock_conflict_msg,
    resolve_notify,
    translate_wire_error,
)

_PipelineContext = ReadPipeline
_ = Savepoint  # re-exported via _tx.py


class Transaction(ReadTransaction):
    """Read-write transactional handle supporting DML, COPY IN, staging, locks, and on_commit."""

    __slots__ = ()

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        return await self._exec_all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        return await self._exec_one(stmt, error=error)

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        return await self._exec_one_or_none(stmt)

    async def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return extract_scalar_row(await self.one(q))

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        row = await self.one_or_none(q)
        return None if row is None else extract_scalar_row(row)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        return unpack_scalar_list(await self.all(q))

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._exec_json(stmt, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        return await self._exec_json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        return await self._exec_json_one_or_none(stmt, mode=mode)

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._exec_explain(stmt, options, policy=policy)

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> AsyncIterator[list[T]]:
        return self._exec_stream(stmt, batch_size=batch_size)

    def on_commit(self, callback: OnCommitCb) -> None:
        self._require_open()
        if not callable(callback):
            raise TypeError(f"on_commit() expects a callable, got {type(callback).__name__}")
        self._on_commit_cbs.append(callback)

    async def execute(self, stmt: Executable[object]) -> int:
        compiled = self._compile(stmt)
        res = await self._execute_compiled(compiled, stmt=stmt)
        return res.rows_affected

    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def insert[T: Table](
        self, row: Sequence[T | Create[T]], *, into: None = None, tag: str | None = None
    ) -> list[T]: ...

    @overload
    async def insert[T: Table, Out](
        self, row: Sequence[T | Create[T]], *, into: type[Out], tag: str | None = None
    ) -> list[Out]: ...

    async def _insert_impl(
        self, row: object, *, into: object = None, tag: str | None = None
    ) -> object:
        if is_insert_row_sequence(row):
            assert isinstance(row, Sequence)
            self._require_open()
            if not row:
                return []
            return await self.all(build_insert_many_stmt(row, into=into, tag=tag))
        return await self.one(build_insert_stmt(row, into=into, tag=tag))

    async def insert(self, row: object, *, into: object = None, tag: str | None = None) -> object:
        return await self._insert_impl(row, into=into, tag=tag)

    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]:
        self._require_open()
        if not rows:
            return []
        first = rows[0]
        tbl: type[T] = first._target if isinstance(first, Create) else type(first)
        return await self.all(insert_many(tbl, rows).returning(tbl))

    @overload
    async def update[T: Table](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, Out](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    @overload
    async def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    async def _update_impl(
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        stmt = build_update_stmt(target, patch, by=by, into=into, tag=tag)
        if (conflict_msg := optimistic_lock_conflict_msg(target, action="updating")) is not None:
            res = await self.one_or_none(stmt)
            if res is None:
                raise OptimisticLockError(conflict_msg)
            return res
        return await self.one(stmt)

    async def update(
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        return await self._update_impl(target, patch, by=by, into=into, tag=tag)

    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    async def update_versioned(
        self,
        instance: Table,
        patch: Patch[Table],
        *,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        ret_stmt, cur_ver = build_versioned_update_stmt(instance, patch, into=into, tag=tag)
        res = await self.one_or_none(ret_stmt)
        if res is None:
            raise OptimisticLockError(
                f"Concurrent modification (optimistic lock conflict) updating "
                f"{type(instance).__name__} at version {cur_ver}"
            )
        return res

    @overload
    async def delete(self, target: Table, *, into: None = None, tag: str | None = None) -> bool: ...

    @overload
    async def delete[Out](
        self, target: Table, *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...

    @overload
    async def delete[Out](
        self, target: type[Table], pk_value: PgKeyValue, *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    @overload
    async def delete[T: Table, V](
        self, target: BoundCol[T, V], pk_value: V, *, into: None = None, tag: str | None = None
    ) -> bool: ...

    @overload
    async def delete[T: Table, V, Out](
        self, target: BoundCol[T, V], pk_value: V, *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    async def _delete_impl(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        stmt = build_delete_stmt(
            target,
            None if pk_value is _MISSING else pk_value,
            has_value=(pk_value is not _MISSING),
            into=into,
            tag=tag,
        )
        conflict_msg = optimistic_lock_conflict_msg(target, action="deleting")
        if into is not None:
            if conflict_msg is not None:
                res = await self.one_or_none(stmt)
                if res is None:
                    raise OptimisticLockError(conflict_msg)
                return res
            return await self.one(stmt)
        affected = await self.execute(stmt)
        if affected == 0 and conflict_msg is not None:
            raise OptimisticLockError(conflict_msg)
        return affected > 0

    async def delete(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> object:
        return await self._delete_impl(target, pk_value, into=into, tag=tag)

    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None:
        stmt, cur_ver = build_versioned_delete_stmt(instance, tag=tag)
        if await self.execute(stmt) == 0:
            raise OptimisticLockError(
                f"Concurrent modification (optimistic lock conflict) deleting "
                f"{type(instance).__name__} at version {cur_ver}"
            )

    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int:
        self._require_open()
        await self._drain_active_stream()
        reject_temp_delete_rows_in_tx_pooler(table, self._pool_mode)
        if not rows:
            return 0
        if not self._begun:
            await self._exec_raw(self._build_begin_prefix())
            self._begun = True
        try:
            return await run_copy_in_on_conn(
                self._conn,
                self._engine,
                table,
                rows,
                by_name=by_name,
                exclude=exclude,
                search_path=self._search_path,
            )
        except asyncio.CancelledError:
            self._aborted = True
            self._conn.poisoned = True
            raise
        except PgWireError as exc:
            raise translate_wire_error(exc) from exc

    async def stage(
        self,
        table: type[Table],
        rows: Sequence[object],
        options: StageOptions | None = None,
    ) -> None:
        self._require_open()
        await self._drain_active_stream()
        meta = table.__pg_meta__
        if self._pool_mode is PoolMode.TRANSACTION and meta.temp_mode is OnCommit.DELETE_ROWS:
            raise ValueError(
                f"stage() on {table.__name__} requires temp=OnCommit.DROP under "
                "pool_mode=PoolMode.TRANSACTION"
            )
        key = f"{meta.schema or 'pg_temp'}.{meta.table}"
        create_ddl = ensure_temp_table_initialized(self._conn, table) and (
            key not in self._tx_temp_tables
        )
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
            pool_mode=self._pool_mode,
        )
        if not create_ddl and compiled_batch:
            compiled_batch = compiled_batch[1:]
        await self._ensure_begun_and_exec([compiled_to_wire(q) for q in compiled_batch])
        self._tx_temp_tables.add(key)
        if create_ddl and meta.temp_mode is OnCommit.DELETE_ROWS:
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
        await self._ensure_begun_and_exec([compiled_to_wire(q) for q in batch])

    @overload
    async def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    @overload
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...

    async def notify(self, channel: str | Channel[object], payload: object = "") -> None:
        self._require_open()
        ch_name, wire_payload = resolve_notify(channel, payload)
        await self.execute(build_notify_stmt(ch_name, wire_payload))

    async def advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> None:
        self._require_open()
        await self._drain_active_stream()
        compiled = self._compile(build_advisory_lock_stmt(key, shared=shared, try_lock=False))
        await self._ensure_begun_and_exec([compiled_to_wire(compiled)])

    async def try_advisory_xact_lock(self, key: AdvisoryLockKey, *, shared: bool = False) -> bool:
        self._require_open()
        await self._drain_active_stream()
        compiled = self._compile(build_advisory_lock_stmt(key, shared=shared, try_lock=True))
        res = (await self._ensure_begun_and_exec([compiled_to_wire(compiled)]))[0]
        return bool(extract_scalar_row(hydrate_rows(res.rows, res.columns)[0]))

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        self._require_open()
        await self._drain_active_stream()
        if not self._begun:
            await self._exec_raw(self._build_begin_prefix())
            self._begun = True
        return await execute_create_partitions(
            self._engine, parent, specs, if_not_exists=if_not_exists, conn=self._conn
        )

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str:
        self._require_open()
        await self._drain_active_stream()
        if not self._begun:
            await self._exec_raw(self._build_begin_prefix())
            self._begun = True
        return await execute_attach_partition(
            self._engine, parent, partition, bounds=bounds, conn=self._conn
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


class _TxContext[TxT: ReadTransaction](_BaseTxContext[TxT]):
    """Transaction context manager selecting ReadTransaction or Transaction from read_only."""

    __slots__ = ()

    def __init__(
        self,
        engine: PoolEngine,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        options: TxOptions,
        read_only: bool = False,
    ) -> None:
        super().__init__(
            engine,
            search_path=search_path,
            pool_mode=pool_mode,
            options=options,
            tx_cls=ReadTransaction if read_only else Transaction,
        )
