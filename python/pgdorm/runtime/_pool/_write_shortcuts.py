"""Typed CRUD shortcut mixin (`insert`, `update`, `delete`, versioned) shared by write pools."""

from collections.abc import Sequence
from typing import overload

from pgdorm.model import BoundCol, Create, OptimisticLockError, Patch, Table
from pgdorm.query import Executable, insert_many
from pgdorm.runtime._exec import MissingErrorArg
from pgdorm.runtime._primitives import (
    MISSING_ARG,
    PgKeyValue,
    build_delete_stmt,
    build_insert_many_stmt,
    build_insert_stmt,
    build_update_stmt,
    build_versioned_delete_stmt,
    build_versioned_update_stmt,
    is_insert_row_sequence,
    optimistic_lock_conflict_msg,
)

_MISSING = MISSING_ARG


class _WriteShortcutsMixin:
    """Shared typed CRUD shortcut methods delegating to `all`/`one`/`one_or_none`/`execute`."""

    __slots__ = ()

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        raise NotImplementedError

    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        raise NotImplementedError

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        raise NotImplementedError

    async def execute(self, stmt: Executable[object]) -> int:
        raise NotImplementedError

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

    async def insert(self, row: object, *, into: object = None, tag: str | None = None) -> object:
        if is_insert_row_sequence(row):
            assert isinstance(row, Sequence)
            if not row:
                return []
            return await self.all(build_insert_many_stmt(row, into=into, tag=tag))
        return await self.one(build_insert_stmt(row, into=into, tag=tag))

    async def insert_many[T: Table](self, rows: Sequence[T | Create[T]]) -> list[T]:
        if not rows:
            return []
        first = rows[0]
        tbl: type[T] = first._target if isinstance(first, Create) else type(first)
        return await self.all(insert_many(tbl, rows).returning(tbl))

    @overload
    async def update[T: Table](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: None = None,
        tag: str | None = None,
    ) -> T: ...

    @overload
    async def update[T: Table, Out](
        self,
        target: T,
        patch: Patch[T],
        *,
        by: None = None,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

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
    async def update[T: Table, Out](
        self,
        target: PgKeyValue,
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

    async def update(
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

    @overload
    async def update_versioned[T: Table](
        self, instance: T, patch: Patch[T], *, into: None = None, tag: str | None = None
    ) -> T: ...

    @overload
    async def update_versioned[T: Table, Out](
        self, instance: T, patch: Patch[T], *, into: type[Out], tag: str | None = None
    ) -> Out: ...

    async def update_versioned(
        self, instance: object, patch: object, *, into: object = None, tag: str | None = None
    ) -> object:
        ret_stmt, cur_ver = build_versioned_update_stmt(instance, patch, into=into, tag=tag)  # ty: ignore[invalid-argument-type]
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
        self,
        target: type[Table],
        pk_value: PgKeyValue,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    @overload
    async def delete[V](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: None = None,
        tag: str | None = None,
    ) -> bool: ...

    @overload
    async def delete[V, Out](
        self,
        target: BoundCol[Table, V],
        pk_value: V,
        *,
        into: type[Out],
        tag: str | None = None,
    ) -> Out: ...

    async def delete(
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

    async def delete_versioned[T: Table](self, instance: T, *, tag: str | None = None) -> None:
        stmt, cur_ver = build_versioned_delete_stmt(instance, tag=tag)
        if await self.execute(stmt) == 0:
            raise OptimisticLockError(
                f"Concurrent modification (optimistic lock conflict) deleting "
                f"{type(instance).__name__} at version {cur_ver}"
            )
