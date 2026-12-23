from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from typing import ClassVar, Literal, overload

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.enums import JsonMode, OnCommit
from pgdorm.model import (
    BoundCol,
    ColBase,
    Create,
    Expr,
    OptimisticLockError,
    Patch,
    QueryBuildError,
    SchemaLintError,
    Table,
    xmin,
)
from pgdorm.query import (
    BoundQuery,
    Delete,
    Executable,
    InsertFromSelect,
    InsertMany,
    Merge,
    Returning,
    Update,
    WriteWithQuery,
    delete,
    func,
    select_expr,
    update,
)
from pgdorm.query import insert_many as build_insert_many
from pgdorm.query._internal import prepare_copy_in, table_has_covered_unique_key
from pgdorm.runtime._exec._exec_helpers import (
    MissingRowError,
    exec_compiled_affected,
    pick_one,
)
from pgdorm.runtime._exec._read_executor import _MISSING, _ReadExecutor
from pgdorm.runtime._primitives import (
    PgKeyValue,
    build_delete_stmt,
    build_insert_stmt,
    build_update_stmt,
)
lazy from pgdorm.runtime._primitives import Channel, NotifyPayload, resolve_notify


def reject_temp_drop_copy_outside_tx(table: type[Table]) -> None:
    if table.__pg_temp_mode__ is OnCommit.DROP:
        raise QueryBuildError(
            f"copy_in({table.__name__}, ...) on a temp=OnCommit.DROP table requires an explicit "
            "transaction; use `async with pool.transaction() as tx: await tx.copy_in(...)`."
        )


_PK_SINGLE_ORIGINS = frozenset({"shortcut_update_by_pk", "optimistic_lock_update"})


def _single_row_where(table: type[Table], pred: Expr[bool] | None) -> bool:
    if pred is None:
        return False
    bound = set(pred._rust.equality_bound_columns(table.__pg_table__))
    return bool(bound) and table_has_covered_unique_key(table, bound)


def _is_multi_row_capable_dml(stmt: object) -> bool:
    """Return True for DML that can mutate >1 row and needs atomic cardinality rollback."""
    if isinstance(stmt, Returning):
        return _is_multi_row_capable_dml(stmt._stmt)
    if isinstance(stmt, BoundQuery):
        return _is_multi_row_capable_dml(stmt._prepared._stmt)
    if isinstance(stmt, Update):
        if stmt._origin in _PK_SINGLE_ORIGINS:
            return False
        return bool(stmt._from_tables) or not _single_row_where(stmt._table, stmt._filter)
    if isinstance(stmt, Delete):
        return bool(stmt._using_tables) or not _single_row_where(stmt._table, stmt._filter)
    return isinstance(stmt, (InsertMany, InsertFromSelect, Merge, WriteWithQuery))


class _WriteExecutor(_ReadExecutor):
    """Read-write typed query execution mixin for `Pool` and `Transaction`."""

    __slots__ = ()
    _in_transaction: ClassVar[bool] = False

    def _atomic_write_tx(self) -> AbstractAsyncContextManager[_WriteExecutor]:
        raise NotImplementedError  # pragma: no cover - implemented on Pool and ScopedPool

    async def _run_atomic_if_multi_dml[R](
        self,
        stmt: object,
        exec_fn: Callable[[_WriteExecutor], Awaitable[R]],
    ) -> R:
        if self._in_transaction or not _is_multi_row_capable_dml(stmt):
            return await exec_fn(self)
        async with self._atomic_write_tx() as tx:
            return await exec_fn(tx)

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._exec_all(stmt)

    async def one[RetT](
        self, stmt: Executable[RetT], *, error: MissingRowError | None = None
    ) -> RetT:
        return await self._run_atomic_if_multi_dml(
            stmt, lambda ex: ex._exec_one_direct(stmt, error=error)
        )

    async def _exec_one_direct[RetT](
        self, stmt: Executable[RetT], *, error: MissingRowError | None = None
    ) -> RetT:
        rows, ctx = await self._exec_all_with_ctx(stmt)
        return pick_one(rows, ctx=ctx, error=error)

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._run_atomic_if_multi_dml(stmt, lambda ex: ex._exec_one_or_none(stmt))

    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        return await self._run_atomic_if_multi_dml(target, lambda ex: ex._exec_scalar(target))

    async def scalar_or_none[T](self, target: Expr[T] | Executable[tuple[T]]) -> T | None:
        return await self._run_atomic_if_multi_dml(
            target, lambda ex: ex._exec_scalar_or_none(target)
        )

    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]:
        return await self._exec_scalars(stmt)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT) -> bytes:
        return await self._exec_json(stmt, single_object=False, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes:
        return await self._run_atomic_if_multi_dml(
            stmt, lambda ex: ex._exec_json(stmt, single_object=True, mode=mode)
        )

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.CLIENT
    ) -> bytes | None:
        return await self._run_atomic_if_multi_dml(
            stmt, lambda ex: ex._exec_json_one_or_none(stmt, mode=mode)
        )

    async def _exec_notify(self, channel: str | Channel[object], payload: object) -> None:
        ch_name, encoded = resolve_notify(channel, payload)
        await self._rust.execute_compiled(
            self._compile(select_expr(func("pg_notify", ch_name, encoded)))
        )

    @overload
    async def notify(self, channel: str, payload: NotifyPayload = "") -> None: ...

    @overload
    async def notify[T](self, channel: Channel[T], payload: T) -> None: ...

    async def notify(self, channel: str | Channel[object], payload: object = "") -> None:
        await self._exec_notify(channel, payload)

    async def execute(self, stmt: Executable[object]) -> int:
        self._ensure_open()
        return await exec_compiled_affected(self._rust, stmt, search_path=self._search_path)

    async def _exec_insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
    ) -> T | OutT:
        return await self.one(build_insert_stmt(row, into=into, tag=tag))

    @overload
    async def insert[T: Table](
        self, row: T | Create[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...

    async def insert[T: Table, OutT](
        self, row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
    ) -> T | OutT:
        return await self._exec_insert(row, into=into, tag=tag)

    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, OutT](
        self,
        target: T,
        patch: Patch[T],
        *,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    @overload
    async def update[T: Table](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, OutT](
        self,
        target: PgKeyValue,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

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
    async def update[T: Table, V, OutT](
        self,
        target: V,
        patch: Patch[T],
        *,
        by: BoundCol[T, V],
        into: type[OutT],
        tag: str | None = None,
    ) -> OutT: ...

    async def _exec_update(
        self,
        target: object,
        patch: Patch[Table],
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self.one(build_update_stmt(target, patch, by=by, into=into, tag=tag))

    async def update(
        self,
        target: object,
        patch: Patch[Table],
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self._exec_update(target, patch, by=by, into=into, tag=tag)

    async def _exec_delete(
        self,
        target: object,
        value: object,
        *,
        has_value: bool,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        stmt = build_delete_stmt(target, value, has_value=has_value, into=into, tag=tag)
        if into is not None:
            return await self.one(stmt)
        return await self.execute(stmt) > 0

    @overload
    async def delete[T: Table](
        self, target: T, /, *, into: None = None, tag: str | None = None
    ) -> bool: ...

    @overload
    async def delete[T: Table, OutT](
        self, target: T, /, *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...

    @overload
    async def delete[T: Table](
        self, target: type[T], pk_value: PgKeyValue, /, *, into: None = None, tag: str | None = None
    ) -> bool: ...

    @overload
    async def delete[T: Table, OutT](
        self, target: type[T], pk_value: PgKeyValue, /, *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...

    @overload
    async def delete[T: Table, V](
        self, target: BoundCol[T, V], value: V, /, *, into: None = None, tag: str | None = None
    ) -> bool: ...

    @overload
    async def delete[T: Table, V, OutT](
        self, target: BoundCol[T, V], value: V, /, *, into: type[OutT], tag: str | None = None
    ) -> OutT: ...

    async def delete(
        self,
        target: object,
        value: object = _MISSING,
        /,
        *,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self._exec_delete(
            target, value, has_value=(value is not _MISSING), into=into, tag=tag
        )

    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]:
        self._ensure_open()
        if not rows:
            return []
        tbl = type(rows[0])
        return await self.all(build_insert_many(tbl, rows).returning(tbl))

    async def _exec_copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> int:
        self._ensure_open()
        if not self._in_transaction:
            reject_temp_drop_copy_outside_tx(table)
        payload = prepare_copy_in(
            table,
            rows,
            by_name=by_name,
            exclude=exclude,
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )
        if payload is None:
            return 0
        return await self._rust.copy_in(
            payload.schema,
            payload.table,
            payload.columns,
            payload.column_types,
            payload.column_arrays,
        )

    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[T],
        *,
        by_name: Literal[False] = False,
    ) -> int: ...

    @overload
    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: Literal[True],
        exclude: Sequence[ColBase | str] = (),
    ) -> int: ...

    async def copy_in[T: Table](
        self,
        table: type[T],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[ColBase | str] = (),
    ) -> int:
        """Bulk-load rows via PostgreSQL `COPY FROM STDIN` (binary PGCOPY with text fallback)."""
        return await self._exec_copy_in(table, rows, by_name=by_name, exclude=exclude)

    def _versioned_xmin_pred[T: Table](
        self, instance: T, *, op: str
    ) -> tuple[type[T], int, Expr[bool]]:
        cls = type(instance)
        if not cls.__pg_optimistic_lock__:
            raise SchemaLintError(
                f"{cls.__name__} does not enable optimistic_lock=True; "
                "declare `class MyTable(pg.Table, optimistic_lock=True):` to use xmin locking."
            )
        expected_xmin = instance.xmin
        if expected_xmin is None:
            raise OptimisticLockError(
                f"Cannot run {op} on {cls.__name__} without a hydrated xmin token"
            )
        pk_cols = [c for c in cls.__pg_columns__.values() if c.primary_key]
        pred: Expr[bool] = Expr((xmin(cls) == expected_xmin)._rust.with_origin("optimistic_lock"))
        for pk_col in pk_cols:
            pk_eq: Expr[bool] = Expr(
                pk_col._eq_raw(getattr(instance, pk_col.slot_name))._rust.with_origin(
                    "shortcut_pk_match"
                )
            )
            pred = pred & pk_eq
        return cls, expected_xmin, pred

    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T:
        """Apply a `Patch[T]` guarded by PostgreSQL `xmin` optimistic concurrency in 1 RTT (E9)."""
        cls, expected_xmin, pred = self._versioned_xmin_pred(instance, op="update_versioned")
        stmt = replace(update(cls), _origin="optimistic_lock_update").patch(patch).where(pred)
        rows = await self.all(stmt.returning(cls))
        if not rows:
            raise OptimisticLockError(
                f"Concurrent modification detected on {cls.__name__} (stale xmin={expected_xmin})"
            )
        return rows[0]

    async def delete_versioned[T: Table](self, instance: T) -> None:
        """Delete an `optimistic_lock=True` row guarded by PostgreSQL `xmin` in 1 RTT."""
        cls, expected_xmin, pred = self._versioned_xmin_pred(instance, op="delete_versioned")
        affected = await self.execute(delete(cls).where(pred))
        if affected == 0:
            raise OptimisticLockError(
                f"Concurrent modification detected on {cls.__name__} (stale xmin={expected_xmin})"
            )

    async def _execute_ddl(self, ddl: RustCompiledDdl) -> None:
        self._ensure_open()
        await self._rust.execute_ddl(ddl)

    async def _execute_compiled(self, query: RustCompiledQuery) -> None:
        self._ensure_open()
        await self._rust.execute_compiled(query)
