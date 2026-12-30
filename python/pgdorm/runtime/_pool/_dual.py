"""DualPool combining a transaction-pooled Pool (`tx`) and a direct Pool (`direct`)."""

import asyncio
from collections.abc import Sequence
from types import TracebackType
from typing import Self

from pgdorm.enums import PoolMode
from pgdorm.model import FrozenRegistry, Registry, Role
from pgdorm.runtime._pool._pool import Pool
from pgdorm.runtime._pool._pool_mixins import (
    _PoolDdlMixin,
    _PoolInspectListenMixin,
    _PoolTxMixin,
)
from pgdorm.runtime._pool._read_pool import ReadPool
from pgdorm.runtime._pool._scoped import ScopedPool
from pgdorm.runtime._primitives import (
    DualPoolStats,
    DurationArg,
    LocalSettings,
    PoolConfig,
    PoolEngine,
    TelemetryHook,
    Trace,
    make_multi_pool_trace,
    validate_duration,
    validate_positive_int,
)


def _resolve_dual_registry(
    tx_config: PoolConfig | None,
    direct_config: PoolConfig | None,
) -> Registry | FrozenRegistry | None:
    tx_reg = tx_config.registry if tx_config is not None else None
    dir_reg = direct_config.registry if direct_config is not None else None
    if tx_reg is not None and dir_reg is not None and tx_reg is not dir_reg:
        raise ValueError("tx_config.registry and direct_config.registry must match when both set")
    return tx_reg if tx_reg is not None else dir_reg


class DualPool(_PoolDdlMixin, _PoolTxMixin, _PoolInspectListenMixin):
    """Dual pool routing transactional work to `tx` and session/DDL/LISTEN work to `direct`."""

    __slots__ = ("_direct", "_tx")

    def __init__(self, *args: object, **kwargs: object) -> None:
        _ = kwargs
        if args and isinstance(args[0], str):
            raise TypeError(
                "Use `await pg.DualPool.connect(tx_dsn, direct_dsn)` to open a DualPool "
                "instead of calling DualPool(tx_dsn, direct_dsn)"
            )
        arg_t = type(args[0]).__name__ if args else "no arguments"
        raise TypeError(f"DualPool() cannot be constructed directly from {arg_t}")

    @classmethod
    async def connect(
        cls,
        tx_dsn: str,
        direct_dsn: str,
        *,
        tx_max_size: int = 10,
        direct_max_size: int = 4,
        search_path: str | Sequence[str] | None = None,
        prepared_statements: bool = True,
        tx_config: PoolConfig | None = None,
        direct_config: PoolConfig | None = None,
    ) -> Self:
        validate_positive_int(tx_max_size, "max_size", min_val=1)
        validate_positive_int(direct_max_size, "max_size", min_val=1)
        eff_registry = _resolve_dual_registry(tx_config, direct_config)
        tx_pool = await Pool.connect(
            tx_dsn,
            max_size=tx_max_size,
            search_path=search_path,
            pool_mode=PoolMode.TRANSACTION,
            prepared_statements=prepared_statements,
            config=tx_config,
        )
        try:
            direct_pool = await Pool.connect(
                direct_dsn,
                max_size=direct_max_size,
                search_path=search_path,
                pool_mode=PoolMode.DIRECT,
                prepared_statements=prepared_statements,
                config=direct_config,
            )
        except BaseException:
            await tx_pool.close()
            raise
        if eff_registry is not None:
            tx_pool._registry = eff_registry
            direct_pool._registry = eff_registry
        inst = cls.__new__(cls)
        inst._tx = tx_pool
        inst._direct = direct_pool
        return inst

    @property
    def _exec_engine(self) -> PoolEngine:
        return self._tx._engine

    @property
    def _exec_pool_mode(self) -> PoolMode:
        return self._tx._pool_mode

    @property
    def _ddl_engine(self) -> PoolEngine:
        return self._direct._engine

    @property
    def _listen_engine(self) -> PoolEngine:
        return self._direct._engine

    @property
    def _bound_registry(self) -> Registry | FrozenRegistry | None:
        return self._tx._registry

    @property
    def _registry(self) -> Registry | FrozenRegistry | None:
        return self._direct._registry

    @property
    def _search_path(self) -> str | None:
        return self._tx._search_path

    @property
    def registry(self) -> Registry | FrozenRegistry | None:
        return self._tx.registry

    @property
    def tx(self) -> Pool:
        return self._tx

    @property
    def direct(self) -> Pool:
        return self._direct

    @property
    def dsn(self) -> str:
        return self._tx.dsn

    @property
    def search_path(self) -> str | None:
        return self._tx.search_path

    @property
    def prepared_statements(self) -> bool:
        return self._tx.prepared_statements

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

    def __repr__(self) -> str:
        return (
            f"DualPool(tx={self._tx._engine.redacted_dsn!r}, "
            f"direct={self._direct._engine.redacted_dsn!r})"
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def close(self, *, grace: DurationArg = 10.0) -> None:
        """Refuse new work on both pools, let in-flight work finish up to `grace`, then close."""
        grace_s = validate_duration(grace, "grace", allow_zero=True)
        assert grace_s is not None
        tx_task = asyncio.create_task(self._tx.close(grace=grace_s))
        dir_task = asyncio.create_task(self._direct.close(grace=grace_s))
        try:
            await asyncio.gather(tx_task, dir_task)
        except BaseException:
            for t in (tx_task, dir_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(tx_task, dir_task, return_exceptions=True)
            raise

    def drain(self) -> None:
        """Close currently idle (unused) connections on both pools without affecting in-use ones."""
        self._tx.drain()
        self._direct.drain()

    def stats(self) -> DualPoolStats:
        return DualPoolStats(tx=self._tx.stats(), direct=self._direct.stats())

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._tx.set_telemetry(hook)
        self._direct.set_telemetry(hook)

    def trace(self, *, per_statement_timing: bool = False) -> Trace:
        return make_multi_pool_trace(
            [self._tx._engine.pool_id, self._direct._engine.pool_id],
            per_statement_timing=per_statement_timing,
        )

    def read_only(self) -> ReadPool:
        return self._tx.read_only()

    def as_role(self, role: Role, *, local_settings: LocalSettings | None = None) -> ScopedPool:
        return self._tx.as_role(role, local_settings=local_settings)
