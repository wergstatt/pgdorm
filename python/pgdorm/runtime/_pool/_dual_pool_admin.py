"""Direct-connection DDL, partition, and LISTEN delegation mixin for `DualPool`."""

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from typing import overload

from pgdorm.model import PartitionBounds, RegistryItem, Table
from pgdorm.runtime._pool._pool import Pool
lazy from pgdorm.runtime._primitives import Channel, Listener


class _DualPoolDirectMixin:
    """Routes server properties, LISTEN, and DDL/partition admin methods for `DualPool`."""

    __slots__ = ()
    _direct: Pool
    _tx: Pool

    @property
    def server_version(self) -> str:
        return self._tx.server_version

    @property
    def server_version_num(self) -> int:
        return self._tx.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._tx.is_pg19

    @property
    def tls_active(self) -> bool:
        return self._tx.tls_active

    @property
    def channel_binding(self) -> bool:
        return self._tx.channel_binding

    @property
    def search_path(self) -> str | None:
        return self._tx.search_path

    @property
    def prepared_statements(self) -> bool:
        return self._tx.prepared_statements

    @overload
    def listen[T](
        self,
        channel: Channel[T],
        *,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]]: ...

    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[str]]: ...

    @overload
    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T],
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]]: ...

    @overload
    def listen(
        self,
        channel: str,
        *extra_channels: str,
        into: object,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[object]]: ...

    def listen(
        self,
        channel: str | Channel[object],
        *extra_channels: str,
        into: object = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[object]]:
        return self._direct._open_listen(channel, extra_channels, into, auto_reconnect)

    async def create_database(self, name: str, *, template: str | None = None) -> None:
        await self._direct.create_database(name, template=template)

    async def drop_database(
        self, name: str, *, if_exists: bool = True, force: bool = False
    ) -> None:
        await self._direct.drop_database(name, if_exists=if_exists, force=force)

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> None:
        await self._direct.create_schema(name, if_not_exists=if_not_exists)

    async def drop_schema(
        self, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> None:
        await self._direct.drop_schema(name, if_exists=if_exists, cascade=cascade)

    async def create_all(self, *tables: RegistryItem) -> list[str]:
        return await self._direct.create_all(*tables)

    async def drop_all(self, *tables: RegistryItem, cascade: bool = False) -> list[str]:
        return await self._direct.drop_all(*tables, cascade=cascade)

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        await self._direct.simulate_scale(table, relpages=relpages, reltuples=reltuples)

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str:
        return await self._direct.create_partition(
            parent, name=name, bounds=bounds, if_not_exists=if_not_exists
        )

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        return await self._direct.create_partitions(parent, specs, if_not_exists=if_not_exists)

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str:
        return await self._direct.attach_partition(parent, partition, bounds=bounds)

    async def detach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        concurrently: bool = True,
        finalize: bool = False,
    ) -> str:
        return await self._direct.detach_partition(
            parent, partition, concurrently=concurrently, finalize=finalize
        )
