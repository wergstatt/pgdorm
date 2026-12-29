"""DualPool combining a transaction-pooled Pool (`tx`) and a direct Pool (`direct`)."""

from collections.abc import Awaitable, Callable, Sequence
from types import TracebackType
from typing import Literal, Self, overload

from pgdorm.enums import JsonMode, PoolMode
from pgdorm.model import (
    BoundCol,
    Col,
    Expr,
    FrozenRegistry,
    PartitionBounds,
    Registry,
    RegistryItem,
    Role,
    Table,
)
from pgdorm.query import CompiledQuery, Executable, PreparedQuery, Select
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime._exec import (
    MissingErrorArg,
    Pipeline,
    ReadTransaction,
    RowStream,
    Transaction,
    _TxContext,
)
from pgdorm.runtime._pool._listener import _ListenContext
from pgdorm.runtime._pool._pool import Pool
from pgdorm.runtime._pool._read_pool import ReadPool
from pgdorm.runtime._pool._scoped import _MISSING, ScopedPool
from pgdorm.runtime._pool._write_shortcuts import _WriteShortcutsMixin
from pgdorm.runtime._primitives import (
    Channel,
    DualPoolStats,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    LocalSettings,
    PgKeyValue,
    PoolConfig,
    PreparedVerifyReport,
    QueryDescription,
    RawDescribeOutcome,
    RetryPolicy,
    TelemetryHook,
    Trace,
    TxOptions,
    make_multi_pool_trace,
    validate_positive_int,
)


class _DualDdlMixin:
    """DDL, schema, database, partition, and catalog-stats passthroughs to `DualPool.direct`."""

    __slots__ = ()
    _direct: Pool

    async def _execute_ddl(self, ddl: CompiledDdl) -> None:
        await self._direct._execute_ddl(ddl)

    async def create_all(self, *targets: RegistryItem) -> list[str]:
        return await self._direct.create_all(*targets)

    async def drop_all(self, *targets: RegistryItem, cascade: bool = False) -> list[str]:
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
        name: type[Table] | str,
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


def _resolve_dual_registry(
    tx_config: PoolConfig | None,
    direct_config: PoolConfig | None,
) -> Registry | FrozenRegistry | None:
    tx_reg = tx_config.registry if tx_config is not None else None
    dir_reg = direct_config.registry if direct_config is not None else None
    if tx_reg is not None and dir_reg is not None and tx_reg is not dir_reg:
        raise ValueError("tx_config.registry and direct_config.registry must match when both set")
    return tx_reg if tx_reg is not None else dir_reg


class DualPool(_DualDdlMixin, _WriteShortcutsMixin):
    """Dual pool routing transactional work to `tx` and session/LISTEN work to `direct`."""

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

    async def close(self) -> None:
        try:
            await self._tx.close()
        finally:
            await self._direct.close()

    def drain(self) -> None:
        self._tx.drain()
        self._direct.drain()

    def stats(self) -> DualPoolStats:
        return DualPoolStats(tx=self._tx.stats(), direct=self._direct.stats())

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._tx.set_telemetry(hook)
        self._direct.set_telemetry(hook)

    def trace(self) -> Trace:
        return make_multi_pool_trace([self._tx._engine.pool_id, self._direct._engine.pool_id])

    def compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return self._tx.compile(stmt)

    def _compile(self, stmt: Executable[object] | PreparedQuery[object]) -> CompiledQuery:
        return self._tx._compile(stmt)

    def read_only(self) -> ReadPool:
        return self._tx.read_only()

    def as_role(self, role: Role, *, local_settings: LocalSettings | None = None) -> ScopedPool:
        return self._tx.as_role(role, local_settings=local_settings)

    async def all[T](self, stmt: Executable[T]) -> list[T]:
        return await self._tx.all(stmt)

    async def one[T](self, stmt: Executable[T], *, error: MissingErrorArg = None) -> T:
        return await self._tx.one(stmt, error=error)

    async def one_or_none[T](self, stmt: Executable[T]) -> T | None:
        return await self._tx.one_or_none(stmt)

    async def scalar[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V:
        return await self._tx.scalar(stmt)

    async def scalar_or_none[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> V | None:
        return await self._tx.scalar_or_none(stmt)

    async def scalars[V](self, stmt: Executable[tuple[V]] | Expr[V]) -> list[V]:
        return await self._tx.scalars(stmt)

    async def json(self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER) -> bytes:
        return await self._tx.json(stmt, mode=mode)

    async def json_one(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes:
        return await self._tx.json_one(stmt, mode=mode)

    async def json_one_or_none(
        self, stmt: Executable[object], *, mode: JsonMode = JsonMode.SERVER
    ) -> bytes | None:
        return await self._tx.json_one_or_none(stmt, mode=mode)

    @overload
    async def get[T: Table](self, target: type[T], pk_value: PgKeyValue) -> T | None: ...

    @overload
    async def get[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> T | None: ...

    async def get(self, target: object, pk_value: object) -> object:
        return await self._tx.get(target, pk_value)

    @overload
    async def exists(self, target: Select[object]) -> bool: ...

    @overload
    async def exists(self, target: type[Table], pk_value: PgKeyValue) -> bool: ...

    @overload
    async def exists[T: Table, V](self, target: BoundCol[T, V], pk_value: V) -> bool: ...

    @overload
    async def exists[V](self, target: Col[V], pk_value: V) -> bool: ...

    async def exists(self, target: object, value: object = _MISSING) -> bool:
        return await self._tx.exists(target, value)

    def stream[T](self, stmt: Executable[T], *, batch_size: int = 1000) -> RowStream[T]:
        return self._tx.stream(stmt, batch_size=batch_size)

    async def explain(
        self,
        stmt: Executable[object],
        options: ExplainOptions | None = None,
        *,
        policy: ExplainPolicy | None = None,
    ) -> ExplainPlan:
        return await self._tx.explain(stmt, options, policy=policy)

    async def describe[T](self, stmt: Executable[T] | PreparedQuery[T]) -> QueryDescription:
        """Describe parameter and result column metadata via PG `Describe` with zero execution."""
        return await self._tx.describe(stmt)

    async def verify_prepared[T](
        self,
        queries: Sequence[Executable[T] | PreparedQuery[T]] | None = None,
    ) -> PreparedVerifyReport:
        """Verify prepared/compiled query contracts in 1 RTT via zero-execution PG `Describe`."""
        return await self._tx.verify_prepared(queries)

    async def verify_schema(
        self,
        registry: Registry | FrozenRegistry | None = None,
    ) -> PreparedVerifyReport:
        """Verify bound or explicit `Registry` tables/columns in 1 RTT via PG `Describe`."""
        return await self._tx.verify_schema(registry)

    async def _describe_raw(
        self, stmts: Sequence[tuple[str, tuple[int, ...]]]
    ) -> list[RawDescribeOutcome]:
        return await self._tx._describe_raw(stmts)

    async def execute(self, stmt: Executable[object]) -> int:
        return await self._tx.execute(stmt)

    async def copy_in(
        self,
        table: type[Table],
        rows: Sequence[object],
        *,
        by_name: bool = False,
        exclude: Sequence[str] | None = None,
    ) -> int:
        return await self._tx.copy_in(table, rows, by_name=by_name, exclude=exclude)

    @overload
    async def notify(self, channel: Channel[str], payload: str = "") -> None: ...

    @overload
    async def notify[P](self, channel: Channel[P], payload: P) -> None: ...

    async def notify(self, channel: Channel[object], payload: object = "") -> None:
        await self._tx._notify_impl(channel, payload)

    @overload
    def listen[P1](
        self, channel: Channel[P1], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1]: ...

    @overload
    def listen[P1, P2](
        self, ch1: Channel[P1], ch2: Channel[P2], /, *, auto_reconnect: bool = False
    ) -> _ListenContext[P1 | P2]: ...

    @overload
    def listen[P1, P2, P3](
        self,
        ch1: Channel[P1],
        ch2: Channel[P2],
        ch3: Channel[P3],
        /,
        *,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P1 | P2 | P3]: ...

    @overload
    def listen[P1, P2, P3, P4](
        self,
        ch1: Channel[P1],
        ch2: Channel[P2],
        ch3: Channel[P3],
        ch4: Channel[P4],
        /,
        *,
        auto_reconnect: bool = False,
    ) -> _ListenContext[P1 | P2 | P3 | P4]: ...

    @overload
    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: Channel[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]: ...

    def listen[P](
        self,
        channel: Channel[P],
        *extra_channels: Channel[P],
        auto_reconnect: bool = False,
    ) -> _ListenContext[P]:
        return self._direct._listen_impl(channel, extra_channels, auto_reconnect=auto_reconnect)

    def pipeline(self) -> Pipeline:
        return self._tx.pipeline()

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction]: ...

    @overload
    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> _TxContext[Transaction]: ...

    def transaction(
        self,
        options: TxOptions | None = None,
        *,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> _TxContext[ReadTransaction] | _TxContext[Transaction]:
        return self._tx.transaction(options, read_only=read_only, role=role)

    def read_transaction(
        self, options: TxOptions | None = None, *, role: Role | None = None
    ) -> _TxContext[ReadTransaction]:
        return self._tx.read_transaction(options, role=role)

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[True],
        role: Role | None = None,
    ) -> R: ...

    @overload
    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: Literal[False] | None = None,
        role: Role | None = None,
    ) -> R: ...

    async def retry_transaction[R](
        self,
        fn: Callable[[Transaction], Awaitable[R]] | Callable[[ReadTransaction], Awaitable[R]],
        *,
        retry: RetryPolicy | None = None,
        options: TxOptions | None = None,
        read_only: bool | None = None,
        role: Role | None = None,
    ) -> R:
        return await self._tx.retry_transaction(
            fn, retry=retry, options=options, read_only=read_only, role=role
        )
