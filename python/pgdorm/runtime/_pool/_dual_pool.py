from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import TracebackType
from typing import Literal, Self, overload

from pgdorm.enums import IsolationLevel, PoolMode
from pgdorm.model import Expr, Role
from pgdorm.query import Executable
from pgdorm.runtime._exec import (
    LocalSettings,
    Pipeline,
    ReadTransaction,
    ScopedPool,
    Transaction,
)
from pgdorm.runtime._pool._pool import Pool
from pgdorm.runtime._pool._read_pool import PoolConfig
from pgdorm.runtime._primitives import PoolStats, TelemetryHook
lazy from pgdorm.runtime._primitives import Listener


@dataclass(frozen=True, kw_only=True, slots=True)
class DualPoolStats:
    """Combined pool counter snapshot for `DualPool.stats()`."""

    tx: PoolStats
    direct: PoolStats


class DualPool:
    """Paired transaction-pooled (`tx`) and direct (`direct`) pools for PgBouncer deployments."""

    __slots__ = ("_direct", "_tx")

    def __init__(self, tx: Pool, direct: Pool) -> None:
        if not isinstance(tx, Pool) or not isinstance(direct, Pool):
            raise TypeError(
                "Use `await pg.DualPool.connect(tx_dsn, direct_dsn)` to open a DualPool "
                "instead of passing non-Pool handles directly."
            )
        self._tx = tx
        self._direct = direct

    @classmethod
    async def connect(
        cls,
        tx_dsn: str,
        direct_dsn: str,
        *,
        tx_config: PoolConfig | None = None,
        direct_config: PoolConfig | None = None,
        search_path: str | Sequence[str] | None = None,
        telemetry: TelemetryHook | None = None,
        tx_max_size: int = 8,
        direct_max_size: int = 4,
    ) -> Self:
        tx_pool = await Pool.connect(
            tx_dsn,
            max_size=tx_max_size,
            search_path=search_path,
            pool_mode=PoolMode.TRANSACTION,
            telemetry=telemetry,
            config=tx_config,
        )
        try:
            direct_pool = await Pool.connect(
                direct_dsn,
                max_size=direct_max_size,
                search_path=search_path,
                pool_mode=PoolMode.DIRECT,
                telemetry=telemetry,
                config=direct_config,
            )
        except BaseException:
            await tx_pool.close()
            raise
        return cls(tx_pool, direct_pool)

    @property
    def tx(self) -> Pool:
        """Transaction-pooled `Pool` (`PoolMode.TRANSACTION`) for queries and transactions."""
        return self._tx

    @property
    def direct(self) -> Pool:
        """Direct `Pool` (`PoolMode.DIRECT`) for `listen()`, DDL, migrations, and session locks."""
        return self._direct

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    def drain(self) -> None:
        self._tx.drain()
        self._direct.drain()

    async def close(self) -> None:
        try:
            await self._tx.close()
        finally:
            await self._direct.close()

    def stats(self) -> DualPoolStats:
        return DualPoolStats(tx=self._tx.stats(), direct=self._direct.stats())

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._tx.set_telemetry(hook)
        self._direct.set_telemetry(hook)

    async def one[RetT](self, stmt: Executable[RetT]) -> RetT:
        return await self._tx.one(stmt)

    async def one_or_none[RetT](self, stmt: Executable[RetT]) -> RetT | None:
        return await self._tx.one_or_none(stmt)

    async def all[RetT](self, stmt: Executable[RetT]) -> list[RetT]:
        return await self._tx.all(stmt)

    async def scalar[T](self, target: Expr[T] | Executable[tuple[T]]) -> T:
        return await self._tx.scalar(target)

    async def scalars[T](self, stmt: Executable[tuple[T]]) -> list[T]:
        return await self._tx.scalars(stmt)

    async def execute(self, stmt: Executable[object]) -> int:
        return await self._tx.execute(stmt)

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[True],
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: Literal[False] = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[Transaction]: ...

    @overload
    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]: ...

    def transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        read_only: bool = False,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        max_savepoints: int = 64,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._tx.transaction(
            isolation=isolation,
            read_only=read_only,
            deferrable=deferrable,
            local_settings=local_settings,
            max_savepoints=max_savepoints,
            role=role,
        )

    def read_transaction(
        self,
        *,
        isolation: IsolationLevel | None = None,
        deferrable: bool = False,
        local_settings: LocalSettings | None = None,
        role: Role | None = None,
    ) -> AbstractAsyncContextManager[ReadTransaction]:
        return self._tx.read_transaction(
            isolation=isolation,
            deferrable=deferrable,
            local_settings=local_settings,
            role=role,
        )

    def pipeline(self) -> AbstractAsyncContextManager[Pipeline]:
        return self._tx.pipeline()

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedPool:
        return self._tx.as_role(role, local_settings=local_settings)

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

    def listen[T](
        self,
        channel: str,
        *extra_channels: str,
        into: type[T] | None = None,
        auto_reconnect: bool = False,
    ) -> AbstractAsyncContextManager[Listener[T]] | AbstractAsyncContextManager[Listener[str]]:
        if into is None:
            return self._direct.listen(channel, *extra_channels, auto_reconnect=auto_reconnect)
        return self._direct.listen(
            channel, *extra_channels, into=into, auto_reconnect=auto_reconnect
        )
