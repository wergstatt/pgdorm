"""DDL & partition management mixin shared by `Pool`."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from pgdorm.model import PartitionBounds, Table
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._exec import (
    Connection,
    execute_attach_partition,
    execute_create_all,
    execute_create_database,
    execute_create_partitions,
    execute_create_schema,
    execute_detach_partition,
    execute_drop_all,
    execute_drop_database,
    execute_drop_schema,
    execute_simulate_scale,
    execute_standalone_ddl,
)
from pgdorm.runtime._primitives import PgConnection, PoolEngine, format_search_path


def make_after_connect_adapter(
    after_hook: Callable[[object], Awaitable[None]] | None,
    search_path: str | None,
) -> Callable[[PgConnection, PoolEngine], Awaitable[None]] | None:
    if after_hook is None:
        return None

    async def _run_after(conn: PgConnection, eng: PoolEngine) -> None:
        await after_hook(Connection(conn, engine=eng, search_path=search_path))

    return _run_after


def normalize_search_path_arg(
    search_path: str | Sequence[str] | None,
) -> tuple[str | None, str | None]:
    if search_path is None:
        return None, None
    if isinstance(search_path, str):
        parts = [p.strip() for p in search_path.split(",") if p.strip()]
        primary = parts[0] if len(parts) == 1 else None
        return primary, format_search_path(search_path)
    items = list(search_path)
    if not items:
        return None, None
    primary = items[0] if len(items) == 1 else None
    return primary, format_search_path(items)


class _PoolDdlMixin:
    """DDL, schema, database, partition, and catalog-stats helpers on `Pool`."""

    __slots__ = ()
    _engine: PoolEngine
    _search_path: str | None

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        await execute_standalone_ddl(self._engine, ddl)

    async def _deallocate_all(self) -> None:
        await self._engine.deallocate_all()

    async def _debug_leave_conn_in_tx(self) -> None:
        await self._engine.debug_leave_conn_in_tx()

    async def create_all(self, *targets: object) -> list[str]:
        return await execute_create_all(self._engine, targets, search_path=self._search_path)

    async def drop_all(self, *targets: object, cascade: bool = False) -> list[str]:
        return await execute_drop_all(self._engine, targets, cascade=cascade)

    async def create_schema(self, name: str, *, if_not_exists: bool = True) -> str:
        return await execute_create_schema(self._engine, name, if_not_exists=if_not_exists)

    async def drop_schema(self, name: str, *, if_exists: bool = True, cascade: bool = False) -> str:
        return await execute_drop_schema(self._engine, name, if_exists=if_exists, cascade=cascade)

    async def create_database(
        self,
        name: str,
        *,
        template: str | None = None,
        strategy: Literal["wal_log", "file_copy"] | None = None,
    ) -> str:
        return await execute_create_database(
            self._engine, name, template=template, strategy=strategy
        )

    async def drop_database(self, name: str, *, if_exists: bool = True, force: bool = False) -> str:
        return await execute_drop_database(self._engine, name, if_exists=if_exists, force=force)

    async def create_partition(
        self,
        parent: type[Table],
        *,
        name: str,
        bounds: PartitionBounds,
        if_not_exists: bool = True,
    ) -> str:
        sqls = await execute_create_partitions(
            self._engine, parent, [(name, bounds)], if_not_exists=if_not_exists
        )
        return sqls[0]

    async def create_partitions(
        self,
        parent: type[Table],
        specs: Sequence[tuple[str, PartitionBounds]],
        *,
        if_not_exists: bool = True,
    ) -> list[str]:
        return await execute_create_partitions(
            self._engine, parent, specs, if_not_exists=if_not_exists
        )

    async def detach_partition(
        self,
        parent: type[Table],
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
    ) -> str:
        return await execute_detach_partition(
            self._engine, parent, name, concurrently=concurrently, finalize=finalize
        )

    async def attach_partition(
        self,
        parent: type[Table],
        partition: type[Table] | str,
        *,
        bounds: PartitionBounds,
    ) -> str:
        return await execute_attach_partition(self._engine, parent, partition, bounds=bounds)

    async def simulate_scale(
        self,
        table: type[Table],
        *,
        relpages: int,
        reltuples: float,
    ) -> None:
        await execute_simulate_scale(self._engine, table, relpages=relpages, reltuples=reltuples)
