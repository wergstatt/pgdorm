"""Read-only PostgreSQL connection pool facade (`ReadPool`)."""

from collections.abc import Awaitable, Callable, Sequence
from types import TracebackType
from typing import Self

from pgdorm.enums import PoolMode
from pgdorm.model import FrozenRegistry, Registry, Role, SchemaLintError
from pgdorm.runtime._exec import Connection, prepare_tx_settings
from pgdorm.runtime._pool._pool_mixins import _PoolDdlMixin, _PoolInspectListenMixin
from pgdorm.runtime._pool._scoped import ScopedReadPool
from pgdorm.runtime._primitives import (
    AfterConnectHook,
    DurationArg,
    LocalSettings,
    PgConnection,
    PoolConfig,
    PoolEngine,
    PoolStats,
    TelemetryHook,
    format_search_path,
    validate_positive_int,
)

_ = _PoolDdlMixin  # re-exported for pool & unit tests


def make_after_connect_adapter(
    after_hook: AfterConnectHook | None,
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
        if len(parts) == 1:
            return parts[0], format_search_path(parts[0])
        return None, format_search_path(parts)
    items = list(search_path)
    if not items:
        return None, None
    primary = items[0] if len(items) == 1 else None
    return primary, format_search_path(items)


async def _verify_schema_on_connect(pool: ReadPool) -> None:
    report = await pool.verify_schema()
    if not report.ok:
        raise SchemaLintError(report.format_text())


class ReadPool(_PoolInspectListenMixin):
    """Read-only async PostgreSQL connection pool enforcing `BEGIN READ ONLY`."""

    __slots__ = ("_engine", "_owns_pool", "_pool_mode", "_registry", "_search_path")
    _read_only_pool: bool = True

    def __init__(self, *args: object, **kwargs: object) -> None:
        _ = kwargs
        cls_name = type(self).__name__
        if args and isinstance(args[0], str):
            raise TypeError(
                f"Use `await pg.{cls_name}.connect(dsn)` to open a {cls_name} "
                f"instead of calling {cls_name}(dsn)"
            )
        arg_t = type(args[0]).__name__ if args else "no arguments"
        raise TypeError(f"{cls_name}() cannot be constructed directly from {arg_t}")

    @classmethod
    def _from_engine(
        cls,
        engine: PoolEngine,
        *,
        search_path: str | None,
        pool_mode: PoolMode,
        owns_pool: bool = True,
        registry: Registry | FrozenRegistry | None = None,
    ) -> Self:
        inst = cls.__new__(cls)
        inst._engine = engine
        inst._search_path = search_path
        inst._pool_mode = pool_mode
        inst._owns_pool = owns_pool
        inst._registry = registry
        return inst

    @classmethod
    async def connect(
        cls,
        dsn: str,
        *,
        max_size: int = 10,
        search_path: str | Sequence[str] | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
        prepared_statements: bool = True,
        telemetry: TelemetryHook | None = None,
        config: PoolConfig | None = None,
    ) -> Self:
        validate_positive_int(max_size, "max_size", min_val=1)
        cfg = config or PoolConfig()
        if not isinstance(pool_mode, PoolMode):
            raise TypeError(f"pool_mode must be a PoolMode enum member, got {pool_mode!r}")
        mode = pool_mode
        if cfg.after_connect is not None and mode is PoolMode.TRANSACTION:
            raise ValueError(
                "after_connect is incompatible with pool_mode=PoolMode.TRANSACTION "
                "(session state does not persist across transactions)"
            )
        if cfg.startup_timeout_pairs() and mode is PoolMode.TRANSACTION:
            raise ValueError(
                "PoolConfig timeout settings (statement_timeout, lock_timeout, "
                "idle_in_transaction_session_timeout) are incompatible with "
                "pool_mode=PoolMode.TRANSACTION (session GUCs do not persist across "
                "transactions and are rejected by PgBouncer); pass them via TxOptions(...) instead"
            )
        sp_str, sp_sql = normalize_search_path_arg(search_path)
        after_adapter = make_after_connect_adapter(cfg.after_connect, sp_str)

        eff_prepared = (
            cfg.prepared_statements if cfg.prepared_statements is not None else prepared_statements
        )
        engine = await PoolEngine.create(
            dsn,
            max_size=max_size,
            search_path_sql=sp_sql,
            pool_mode=mode,
            prepared_statements=eff_prepared,
            config=cfg,
            after_connect_adapter=after_adapter,
        )
        if telemetry is not None:
            engine.set_telemetry(telemetry)
        pool = cls._from_engine(
            engine,
            search_path=sp_str,
            pool_mode=mode,
            owns_pool=True,
            registry=cfg.registry,
        )
        if cfg.verify_schema_on_connect:
            try:
                await _verify_schema_on_connect(pool)
            except BaseException:
                await pool.close()
                raise
        return pool

    @property
    def registry(self) -> Registry | FrozenRegistry | None:
        return self._registry

    @property
    def dsn(self) -> str:
        return self._engine.dsn

    @property
    def search_path(self) -> str | None:
        return self._search_path

    @property
    def pool_mode(self) -> PoolMode:
        return self._pool_mode

    @property
    def prepared_statements(self) -> bool:
        return self._engine.prepared_statements

    @property
    def server_version(self) -> str:
        return self._engine.server_version

    @property
    def server_version_num(self) -> int:
        return self._engine.server_version_num

    @property
    def is_pg19(self) -> bool:
        return self._engine.server_version_num >= 190_000

    @property
    def tls_active(self) -> bool:
        return self._engine.tls_active

    @property
    def channel_binding(self) -> bool:
        return self._engine.channel_binding

    def __repr__(self) -> str:
        mode = self._pool_mode.value
        return f"{type(self).__name__}(mode={mode!r}, dsn={self._engine.redacted_dsn!r})"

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
        """Refuse new work, wait up to `grace` for in-flight work, then close."""
        if self._owns_pool:
            await self._engine.close(grace=grace)

    def drain(self) -> None:
        """Close currently idle (unused) connections without affecting in-use connections."""
        self._engine.drain()

    def stats(self) -> PoolStats:
        return self._engine.stats()

    def set_telemetry(self, hook: TelemetryHook | None) -> None:
        self._engine.set_telemetry(hook)

    def as_role(
        self,
        role: Role,
        *,
        local_settings: LocalSettings | None = None,
    ) -> ScopedReadPool:
        prepared = prepare_tx_settings(local_settings, role=role)
        assert prepared is not None
        return ScopedReadPool(
            self._engine,
            role=role,
            base_settings=tuple(prepared.items()),
            search_path=self._search_path,
            pool_mode=self._pool_mode,
        )
