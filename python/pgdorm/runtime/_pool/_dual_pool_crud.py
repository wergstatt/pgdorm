"""CRUD and write-shortcut delegation mixin for `DualPool`."""

from collections.abc import Sequence
from typing import Literal, overload

from pgdorm.model import BoundCol, ColBase, Create, Patch, Table
from pgdorm.runtime._exec import _MISSING
from pgdorm.runtime._pool._pool import Pool
from pgdorm.runtime._primitives import PgKeyValue


class _DualPoolCrudMixin:
    """Routes single-row CRUD shortcuts, `copy_in`, and optimistic-locking writes to `self._tx`."""

    __slots__ = ()
    _tx: Pool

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
        return await self._tx._exec_insert(row, into=into, tag=tag)

    async def insert_many[T: Table](self, rows: Sequence[T]) -> list[T]:
        return await self._tx.insert_many(rows)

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
        return await self._tx._exec_copy_in(table, rows, by_name=by_name, exclude=exclude)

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

    async def update(
        self,
        target: object,
        patch: Patch[Table],
        *,
        by: ColBase | None = None,
        into: type[object] | None = None,
        tag: str | None = None,
    ) -> object:
        return await self._tx._exec_update(target, patch, by=by, into=into, tag=tag)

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
        return await self._tx._exec_delete(
            target, value, has_value=(value is not _MISSING), into=into, tag=tag
        )

    async def update_versioned[T: Table](self, instance: T, patch: Patch[T]) -> T:
        return await self._tx.update_versioned(instance, patch)

    async def delete_versioned[T: Table](self, instance: T) -> None:
        await self._tx.delete_versioned(instance)
