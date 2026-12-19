import warnings
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from pgdorm.typing import FrozenRegistry, Pool, PoolMode, Registry, Table, TypeTable

type AnyTable = type[Table | TypeTable]
type _SetupCallback = Callable[[Pool], Awaitable[object]]
type _SchemaInput = Registry | FrozenRegistry | Sequence[AnyTable]
type _NormalizedSchema = Registry | FrozenRegistry | tuple[AnyTable, ...]


class _RuntimeHooks:
    __slots__ = ("insufficient_privilege_error",)

    def __init__(self) -> None:
        self.insufficient_privilege_error: type[BaseException] = RuntimeError


_HOOKS = _RuntimeHooks()


def _set_insufficient_privilege_error(exc_type: type[BaseException]) -> None:
    _HOOKS.insufficient_privilege_error = exc_type


class TestDB(Pool):
    """Test-scoped Pool pinned to an isolated PostgreSQL schema or database."""

    __test__ = False
    __slots__ = ("dsn", "schema")

    def __init__(self, pool: Pool, schema: str, *, dsn: str = "", owns_pool: bool = False) -> None:
        super().__init__(
            pool._rust,
            search_path=schema,
            pool_mode=pool._pool_mode,
            owns_pool=owns_pool,
        )
        self.schema = schema
        self.dsn = dsn


def _normalize_schema_input(tables: _SchemaInput) -> _NormalizedSchema:
    if isinstance(tables, (Registry, FrozenRegistry)):
        return tables
    return tuple(tables)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IsolationConfig:
    tables: _NormalizedSchema = ()
    setup: _SetupCallback | None = None
    template: str | None = None
    max_size: int = 4
    pool_mode: PoolMode = PoolMode.DIRECT
    keep_on_failure: bool = False
    check_leaks: bool = True
    strict_leaks: bool = False


def _replace_dsn_database(dsn: str, database: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{database}", parts.query, parts.fragment))


def _check_pool_leaks(pool: Pool, *, strict: bool = False) -> int:
    in_use = pool.stats().connections_in_use
    if in_use > 0:
        msg = (
            f"Test exited with {in_use} connection(s) still checked out; "
            "ensure all transactions and row streams are closed before teardown"
        )
        if strict:
            raise RuntimeError(msg)
        warnings.warn(msg, ResourceWarning, stacklevel=3)
    return in_use


async def _apply_setup(pool: Pool, tables: _NormalizedSchema, setup: _SetupCallback | None) -> None:
    if isinstance(tables, (Registry, FrozenRegistry)):
        await pool.create_all(tables)
    elif tables:
        await pool.create_all(*tables)
    if setup is not None:
        await setup(pool)


async def _teardown_isolated_pool(
    pool: Pool,
    *,
    cfg: _IsolationConfig,
    failed: bool,
    cleanup: Callable[[], Awaitable[None]],
) -> None:
    if cfg.check_leaks:
        _check_pool_leaks(pool, strict=cfg.strict_leaks and not failed)
    await pool.close()
    if not (failed and cfg.keep_on_failure):
        await cleanup()


@asynccontextmanager
async def _yield_isolated_pool(
    pool: Pool,
    *,
    schema: str,
    dsn: str,
    cfg: _IsolationConfig,
    apply_setup: bool,
    cleanup: Callable[[], Awaitable[None]],
    is_failed: Callable[[], bool] | None = None,
) -> AsyncGenerator[TestDB]:
    failed = False
    try:
        if apply_setup:
            await _apply_setup(pool, cfg.tables, cfg.setup)
        yield TestDB(pool, schema, dsn=dsn)
    except BaseException:
        failed = True
        raise
    finally:
        if not failed and is_failed is not None:
            failed = bool(is_failed())
        await _teardown_isolated_pool(pool, cfg=cfg, failed=failed, cleanup=cleanup)


@asynccontextmanager
async def _open_isolated_schema(
    admin: Pool,
    dsn: str,
    schema: str,
    cfg: _IsolationConfig,
    *,
    is_failed: Callable[[], bool] | None = None,
) -> AsyncGenerator[TestDB]:
    await admin.create_schema(schema, if_not_exists=False)
    try:
        pool = await Pool.connect(
            dsn, max_size=cfg.max_size, search_path=schema, pool_mode=cfg.pool_mode
        )
    except BaseException:
        await admin.drop_schema(schema, if_exists=True, cascade=True)
        raise
    async with _yield_isolated_pool(
        pool,
        schema=schema,
        dsn=dsn,
        cfg=cfg,
        apply_setup=True,
        cleanup=lambda: admin.drop_schema(schema, if_exists=True, cascade=True),
        is_failed=is_failed,
    ) as db:
        yield db


@asynccontextmanager
async def _open_isolated_database(
    admin: Pool,
    dsn: str,
    db_name: str,
    cfg: _IsolationConfig,
    *,
    apply_setup: bool,
    is_failed: Callable[[], bool] | None = None,
) -> AsyncGenerator[TestDB]:
    db_dsn = _replace_dsn_database(dsn, db_name)
    try:
        pool = await Pool.connect(
            db_dsn, max_size=cfg.max_size, search_path="public", pool_mode=cfg.pool_mode
        )
    except BaseException:
        await admin.drop_database(db_name, if_exists=True, force=True)
        raise
    async with _yield_isolated_pool(
        pool,
        schema="public",
        dsn=db_dsn,
        cfg=cfg,
        apply_setup=apply_setup,
        cleanup=lambda: admin.drop_database(db_name, if_exists=True, force=True),
        is_failed=is_failed,
    ) as db:
        yield db


class TemplateDatabase:
    """Session-scoped template database cloned in one native DDL per test.

    Runs `tables` (`create_all`) and `setup(pool)` once on a dedicated template database, then
    exposes `clone()` for fast per-test isolated databases with automatic schema fallback when
    `CREATE DATABASE` is restricted (`42501`).
    """

    __test__ = False
    __slots__ = (
        "_admin_pool",
        "_can_create_db",
        "_dsn",
        "_pool_mode",
        "_setup",
        "_tables",
        "_template_name",
    )

    def __init__(
        self,
        dsn: str,
        *,
        tables: _SchemaInput = (),
        setup: _SetupCallback | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
    ) -> None:
        self._dsn = dsn
        self._tables = _normalize_schema_input(tables)
        self._setup = setup
        self._pool_mode = pool_mode
        self._admin_pool: Pool | None = None
        self._template_name: str | None = None
        self._can_create_db = False

    @property
    def name(self) -> str | None:
        return self._template_name

    async def __aenter__(self) -> Self:
        admin = await Pool.connect(self._dsn, max_size=2, pool_mode=self._pool_mode)
        self._admin_pool = admin
        tpl_name = f"pgdorm_tpl_{uuid4().hex[:12]}"
        try:
            await admin.create_database(tpl_name)
        except _HOOKS.insufficient_privilege_error:
            self._can_create_db = False
            self._template_name = None
            return self
        except BaseException:
            await admin.close()
            self._admin_pool = None
            raise

        self._can_create_db = True
        self._template_name = tpl_name
        tpl_dsn = _replace_dsn_database(self._dsn, tpl_name)
        setup_pool = await Pool.connect(
            tpl_dsn, max_size=2, search_path="public", pool_mode=self._pool_mode
        )
        try:
            await _apply_setup(setup_pool, self._tables, self._setup)
        except BaseException:
            await setup_pool.close()
            await admin.drop_database(tpl_name, if_exists=True, force=True)
            await admin.close()
            self._admin_pool = None
            self._template_name = None
            self._can_create_db = False
            raise
        await setup_pool.close()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        admin = self._admin_pool
        tpl_name = self._template_name
        self._admin_pool = None
        self._template_name = None
        self._can_create_db = False
        if admin is None:
            return
        try:
            if tpl_name is not None:
                await admin.drop_database(tpl_name, if_exists=True, force=True)
        finally:
            await admin.close()

    @asynccontextmanager
    async def clone(
        self,
        *,
        max_size: int = 4,
        keep_on_failure: bool = False,
        check_leaks: bool = True,
        strict_leaks: bool = False,
    ) -> AsyncGenerator[TestDB]:
        if self._admin_pool is None:
            raise RuntimeError("TemplateDatabase must be entered with `async with` before clone()")
        target_name = f"t_{uuid4().hex[:12]}"
        cfg = _IsolationConfig(
            tables=self._tables,
            setup=self._setup,
            template=self._template_name,
            max_size=max_size,
            pool_mode=self._pool_mode,
            keep_on_failure=keep_on_failure,
            check_leaks=check_leaks,
            strict_leaks=strict_leaks,
        )
        if self._can_create_db and self._template_name is not None:
            await self._admin_pool.create_database(target_name, template=self._template_name)
            async with _open_isolated_database(
                self._admin_pool, self._dsn, target_name, cfg, apply_setup=False
            ) as db:
                yield db
        else:
            async with _open_isolated_schema(self._admin_pool, self._dsn, target_name, cfg) as db:
                yield db


@asynccontextmanager
async def isolated_db(
    dsn: str,
    *,
    tables: _SchemaInput = (),
    setup: _SetupCallback | None = None,
    template: str | None = None,
    max_size: int = 4,
    pool_mode: PoolMode = PoolMode.DIRECT,
    keep_on_failure: bool = False,
    check_leaks: bool = True,
) -> AsyncGenerator[TestDB]:
    """Provision an isolated database (or fallback schema) for a single test and clean it up."""
    target_name = f"t_{uuid4().hex[:12]}"
    cfg = _IsolationConfig(
        tables=_normalize_schema_input(tables),
        setup=setup,
        template=template,
        max_size=max_size,
        pool_mode=pool_mode,
        keep_on_failure=keep_on_failure,
        check_leaks=check_leaks,
    )
    async with await Pool.connect(dsn, max_size=2, pool_mode=pool_mode) as admin:
        try:
            await admin.create_database(target_name, template=template)
        except _HOOKS.insufficient_privilege_error:
            async with _open_isolated_schema(admin, dsn, target_name, cfg) as db:
                yield db
            return
        async with _open_isolated_database(admin, dsn, target_name, cfg, apply_setup=True) as db:
            yield db
