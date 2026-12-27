"""DDL & partition management passthrough mixin for `DualPool`."""

from collections.abc import Sequence
from typing import Literal

from pgdorm.model import PartitionBounds, Table
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._pool._pool import Pool


class _DualDdlMixin:
    """DDL, schema, database, partition, and catalog-stats passthroughs to `DualPool.direct`."""

    __slots__ = ()
    _direct: Pool

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        await self._direct._execute_ddl(ddl)

    async def create_all(self, *targets: object) -> list[str]:
        return await self._direct.create_all(*targets)

    async def drop_all(self, *targets: object, cascade: bool = False) -> list[str]:
        return await self._direct.drop_all(*targets, cascade=cascade)

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> str:
        return await self._direct.create_schema(name, if_not_exists=if_not_exists)

    async def drop_schema(self, name: str, *, if_exists: bool = True, cascade: bool = False) -> str:
        return await self._direct.drop_schema(name, if_exists=if_exists, cascade=cascade)

    async def create_database(
        self,
        name: str,
        *,
        template: str | None = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> str:
        return await self._direct.create_database(name, template=template, strategy=strategy)

    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str:
        return await self._direct.drop_database(name, if_exists=if_exists, force=force)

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

    async def detach_partition(
        self,
        parent: type[Table],
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> str:
        return await self._direct.detach_partition(
            parent, name, concurrently=concurrently, finalize=finalize
        )

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str:
        return await self._direct.attach_partition(parent, partition, bounds=bounds)

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        await self._direct.simulate_scale(table, relpages=relpages, reltuples=reltuples)
