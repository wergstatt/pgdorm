"""1-RTT read-write pipeline (`Pipeline`) supporting DML shortcuts, staging, locks, and NOTIFY."""

import dataclasses
from collections.abc import Sequence
from datetime import timedelta
from typing import overload

from pgdorm.enums import OnCommit, PoolMode, TableLockMode
from pgdorm.model import BoundCol, Create, Expr, ExprBase, Patch, Table
from pgdorm.query import Executable, StageOptions, select_expr
from pgdorm.query._internal import (
    compile_lock_table_batch,
    compile_stage_batch,
    compile_statement,
)
from pgdorm.runtime._exec._ddl_ops import ensure_temp_table_initialized
from pgdorm.runtime._exec._read_pipeline import _MISSING, ReadPipeline
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    Channel,
    NotifyPayload,
    PgKeyValue,
    PipeHandle,
    build_advisory_lock_stmt,
    build_delete_stmt,
    build_insert_many_stmt,
    build_insert_stmt,
    build_notify_stmt,
    build_update_stmt,
    is_insert_row_sequence,
    optimistic_lock_conflict_msg,
    resolve_notify,
)

_ = ReadPipeline  # re-exported from _pipeline.py


class Pipeline(ReadPipeline):
    """1-RTT read-write pipeline supporting DML shortcuts, temp staging, locks, and NOTIFY."""

    __slots__ = ()

    def add[T](self, stmt: Executable[T]) -> PipeHandle[T]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue_for(stmt, compiled, PipeHandle[T]())

    def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> PipeHandle[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        compiled = compile_statement(q, search_path=self._search_path)
        return self._enqueue_for(q, compiled, PipeHandle[V](unwrap_scalar=True))

    @overload
    def insert[T: Table](
        self,
        row: T | Create[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def insert[T: Table, Out](
        self,
        row: T | Create[T],
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    @overload
    def insert[T: Table](
        self,
        row: Sequence[T | Create[T]],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def insert[T: Table, Out](
        self,
        row: Sequence[T | Create[T]],
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    def insert(
        self,
        row: object,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> PipeHandle[object]:
        if is_insert_row_sequence(row):
            assert isinstance(row, Sequence)
            if not row:
                empty: PipeHandle[object] = PipeHandle()
                empty._resolve([], 0)
                return empty
            return self.add(build_insert_many_stmt(row, into=into, tag=tag))
        stmt = build_insert_stmt(row, into=into, tag=tag)
        return self.add(stmt)

    @overload
    def update[T: Table](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, Out](
        self,
        target: T | PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    @overload
    def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[T]: ...

    @overload
    def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    def update(
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        into: object = None,
        tag: str | None = None,
    ) -> PipeHandle[object]:
        stmt = build_update_stmt(target, patch, by=by, into=into, tag=tag)
        conflict_msg = optimistic_lock_conflict_msg(target, action="updating")
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue(stmt, compiled, optimistic_lock_msg=conflict_msg)

    @overload
    def delete(
        self,
        target: Table,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]: ...

    @overload
    def delete[Out](
        self,
        target: Table,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    @overload
    def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]: ...

    @overload
    def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    @overload
    def delete[T: Table, V](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> PipeHandle[object]: ...

    @overload
    def delete[T: Table, V, Out](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> PipeHandle[Out]: ...

    def delete(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        into: object = None,
        tag: str | None = None,
    ) -> PipeHandle[object]:
        stmt = build_delete_stmt(
            target,
            None if pk_value is _MISSING else pk_value,
            has_value=(pk_value is not _MISSING),
            into=into,
            tag=tag,
        )
        conflict_msg = optimistic_lock_conflict_msg(target, action="deleting")
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue(stmt, compiled, optimistic_lock_msg=conflict_msg)

    def _record_stage_temp(self, table: type[Table], key: str, *, create_ddl: bool) -> None:
        is_delete_rows = table.__pg_meta__.temp_mode is OnCommit.DELETE_ROWS
        if self._tx is not None:
            self._pending_tx_temps.add(key)
            if create_ddl and is_delete_rows:
                self._pending_tx_delete_temps.add(key)
        else:
            self._has_stage = True
            if is_delete_rows:
                self._standalone_temps.add(key)

    def stage(
        self,
        table: type[Table],
        rows: Sequence[object],
        options: StageOptions | None = None,
    ) -> None:
        meta = table.__pg_meta__
        if self._pool_mode is PoolMode.TRANSACTION and meta.temp_mode is OnCommit.DELETE_ROWS:
            raise ValueError(
                f"stage() on {table.__name__} requires temp=OnCommit.DROP under "
                "pool_mode=PoolMode.TRANSACTION"
            )
        key = f"{meta.schema or 'pg_temp'}.{meta.table}"
        create_ddl = True
        if self._tx is not None:
            create_ddl = (
                ensure_temp_table_initialized(self._tx._conn, table)
                and (key not in self._tx._tx_temp_tables)
                and (key not in self._pending_tx_temps)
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
        self._record_stage_temp(table, key, create_ddl=create_ddl)
        for q in compiled_batch:
            self._enqueue(None, q, with_handle=False)

    def lock(
        self,
        *tables: type[Table],
        mode: TableLockMode = TableLockMode.SHARE_UPDATE_EXCLUSIVE,
        timeout: float | timedelta | None = None,
        nowait: bool = False,
        reason: str | None = None,
    ) -> None:
        if self._tx is None:
            raise RuntimeError("lock() requires a transaction pipeline")
        compiled_batch = compile_lock_table_batch(
            tables, mode=mode, timeout=timeout, nowait=nowait, reason=reason
        )
        for q in compiled_batch:
            self._enqueue(None, q, with_handle=False)

    @overload
    def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    @overload
    def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...

    def notify(self, channel: str | Channel[object], payload: object = "") -> None:
        ch_name, wire_payload = resolve_notify(channel, payload)
        stmt = build_notify_stmt(ch_name, wire_payload)
        compiled = compile_statement(stmt, search_path=self._search_path)
        self._enqueue(stmt, compiled, with_handle=False)

    def advisory_xact_lock(
        self,
        key: AdvisoryLockKey,
        *,
        shared: bool = False,
    ) -> None:
        if self._tx is None:
            raise RuntimeError(
                "advisory_xact_lock() requires a transaction "
                "(use inside tx.pipeline() or await tx.advisory_xact_lock())"
            )
        stmt = build_advisory_lock_stmt(key, shared=shared, try_lock=False)
        compiled = compile_statement(stmt, search_path=self._search_path)
        self._enqueue(stmt, compiled, with_handle=False)
