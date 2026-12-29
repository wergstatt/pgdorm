"""1-RTT read-write pipeline (`Pipeline`) supporting DML shortcuts, staging, locks, and NOTIFY."""

from collections.abc import Sequence
from datetime import timedelta
from typing import overload

from pgdorm.enums import OnCommit, TableLockMode
from pgdorm.model import BoundCol, Create, Expr, ExprBase, Patch, Table
from pgdorm.query import Executable, StageOptions, select_expr
from pgdorm.query._internal import (
    compile_lock_table_batch,
    compile_statement,
)
from pgdorm.runtime._exec._ddl_ops import ensure_temp_table_initialized
from pgdorm.runtime._exec._read_pipeline import _MISSING, ReadPipeline
from pgdorm.runtime._exec._write_executor import prepare_stage_batch
from pgdorm.runtime._primitives import (
    AdvisoryLockKey,
    Channel,
    PgKeyValue,
    PipeHandle,
    VersionedWritePlan,
    build_advisory_lock_stmt,
    build_delete_plan,
    build_insert_many_stmt,
    build_insert_stmt,
    build_notify_stmt,
    build_update_plan,
    is_insert_row_sequence,
    resolve_notify,
)

_ = ReadPipeline  # re-exported from _pipeline.py
type _Tag = str | None
type _PH[T] = PipeHandle[T]


class Pipeline(ReadPipeline):
    """1-RTT read-write pipeline supporting DML shortcuts, temp staging, locks, and NOTIFY."""

    __slots__ = ()

    def add[T](self, stmt: Executable[T]) -> _PH[T]:
        compiled = compile_statement(stmt, search_path=self._search_path)
        return self._enqueue_for(stmt, compiled, PipeHandle[T]())

    def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> _PH[V]:
        q = select_expr(stmt) if isinstance(stmt, ExprBase) else stmt
        compiled = compile_statement(q, search_path=self._search_path)
        return self._enqueue_for(q, compiled, PipeHandle[V](unwrap_scalar=True))

    @overload
    def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: _Tag = None
    ) -> _PH[T]: ...
    @overload
    def insert[T: Table, Out](
        self, row: T | Create[T], *, into: type[Out], tag: _Tag = None
    ) -> _PH[Out]: ...
    @overload
    def insert[T: Table](
        self, row: Sequence[T | Create[T]], *, into: None = None, tag: _Tag = None
    ) -> _PH[T]: ...
    @overload
    def insert[T: Table, Out](
        self, row: Sequence[T | Create[T]], *, into: type[Out], tag: _Tag = None
    ) -> _PH[Out]: ...
    def insert(self, row: object, *, into: object = None, tag: _Tag = None) -> _PH[object]:
        if is_insert_row_sequence(row):
            assert isinstance(row, Sequence)
            if not row:
                empty: PipeHandle[object] = PipeHandle()
                empty._resolve([], 0)
                return empty
            return self.add(build_insert_many_stmt(row, into=into, tag=tag))
        return self.add(build_insert_stmt(row, into=into, tag=tag))

    def _enqueue_write_plan(self, plan: VersionedWritePlan) -> PipeHandle[object]:
        compiled = compile_statement(plan.stmt, search_path=self._search_path)
        direct_msg = plan.conflict_msg if plan.key_exists_stmt is None else None
        handle = self._enqueue(plan.stmt, compiled, optimistic_lock_msg=direct_msg)
        if plan.key_exists_stmt is not None and plan.conflict_msg is not None:
            self._enqueue_conflict_probe(handle, plan.key_exists_stmt, plan.conflict_msg)
        return handle

    @overload
    def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: _Tag = None,
    ) -> _PH[T]: ...
    @overload
    def update[T: Table, Out](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: _Tag = None,
    ) -> _PH[Out]: ...
    @overload
    def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        version: int | None = ...,
        into: None = None,
        tag: _Tag = None,
    ) -> _PH[T]: ...
    @overload
    def update[T: Table, Out](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        version: int | None = ...,
        into: type[Out],
        tag: _Tag = None,
    ) -> _PH[Out]: ...
    @overload
    def update[T: Table, V](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        version: int | None = ...,
        into: None = None,
        tag: _Tag = None,
    ) -> _PH[T]: ...
    @overload
    def update[T: Table, V, Out](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        version: int | None = ...,
        into: type[Out],
        tag: _Tag = None,
    ) -> _PH[Out]: ...
    def update(
        self,
        target: object,
        patch: object,
        *,
        by: object = None,
        version: object = _MISSING,
        into: object = None,
        tag: _Tag = None,
    ) -> _PH[object]:
        plan = build_update_plan(target, patch, by=by, version=version, into=into, tag=tag)
        return self._enqueue_write_plan(plan)

    @overload
    def delete(
        self, target: Table, *, into: None = None, tag: _Tag = None
    ) -> PipeHandle[object]: ...
    @overload
    def delete[Out](self, target: Table, *, into: type[Out], tag: _Tag = None) -> _PH[Out]: ...
    @overload
    def delete(
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        version: int | None = ...,
        into: None = None,
        tag: _Tag = None,
    ) -> PipeHandle[object]: ...
    @overload
    def delete[Out](
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        version: int | None = ...,
        into: type[Out],
        tag: _Tag = None,
    ) -> _PH[Out]: ...
    @overload
    def delete[T: Table, V](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        version: int | None = ...,
        into: None = None,
        tag: _Tag = None,
    ) -> PipeHandle[object]: ...
    @overload
    def delete[T: Table, V, Out](
        self,
        target: BoundCol[T, V],
        pk_value: V,
        *,
        version: int | None = ...,
        into: type[Out],
        tag: _Tag = None,
    ) -> _PH[Out]: ...
    def delete(
        self,
        target: object,
        pk_value: object = _MISSING,
        *,
        version: object = _MISSING,
        into: object = None,
        tag: _Tag = None,
    ) -> PipeHandle[object]:
        plan = build_delete_plan(
            target,
            None if pk_value is _MISSING else pk_value,
            has_value=(pk_value is not _MISSING),
            version=version,
            into=into,
            tag=tag,
        )
        return self._enqueue_write_plan(plan)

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
        tx = self._tx
        needs_create = (
            None
            if tx is None
            else (
                lambda k: (
                    ensure_temp_table_initialized(tx._conn, table)
                    and k not in tx._tx_temp_tables
                    and k not in self._pending_tx_temps
                )
            )
        )
        key, create_ddl, compiled_batch = prepare_stage_batch(
            table,
            rows,
            options=options,
            pool_mode=self._pool_mode,
            needs_create=needs_create,
        )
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
    def notify(self, channel: Channel[str], payload: str = "") -> None: ...

    @overload
    def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    def notify(self, channel: Channel[object], payload: object = "") -> None:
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
