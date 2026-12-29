"""Template-database provisioning, fast FILE_COPY cloning, and session `admin_pool` reuse."""

import asyncio
import contextlib
import inspect
import warnings
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Self
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from pgdorm.testing._root import pgd
from pgdorm.typing import FrozenRegistry, Pool, PoolMode, Registry, SqlCoverageRecorder, Table

type _TableOrType = type[Table | pgd.TypeTable]
type _SchemaInput = Registry | FrozenRegistry | Sequence[_TableOrType]
type _SetupCallback = Callable[[Pool], Awaitable[None]]


def _replace_dsn_db(dsn: str, db_name: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, parts.fragment))


def _normalize_schema_tables(tables: _SchemaInput) -> tuple[_TableOrType, ...]:
    if isinstance(tables, (Registry, FrozenRegistry)):
        return tuple(t for t in tables.tables if issubclass(t, (Table, pgd.TypeTable)))
    return tuple(tables)


def _check_pool_leaks(pool: Pool, *, check_leaks: bool, strict_leaks: bool, label: str) -> None:
    if not check_leaks or (in_use := pool.stats().connections_in_use) <= 0:
        return
    msg = f"{label} exited with {in_use} connection(s) still checked out."
    if strict_leaks:
        raise RuntimeError(msg)
    warnings.warn(msg, ResourceWarning, stacklevel=3)


async def _create_database_fast(admin: Pool, name: str, *, template: str | None = None) -> str:
    """Create a PostgreSQL database using `STRATEGY = FILE_COPY` when supported by `Pool`."""
    create_fn = admin.create_database
    if template is not None and "strategy" in inspect.signature(create_fn).parameters:
        return await create_fn(name, template=template, strategy="file_copy")
    return await create_fn(name, template=template)


class TestDB(Pool):
    """Test-scoped `Pool` subclass pinned to an isolated PostgreSQL database or schema."""

    __test__ = False
    __slots__ = ("_inner_pool", "dsn", "schema")

    def __init__(
        self,
        pool: Pool,
        schema: str | None = None,
        *,
        dsn: str = "",
        owns_pool: bool = False,
    ) -> None:
        self._engine = pool._engine
        self._search_path = pool._search_path if pool._search_path is not None else schema
        self._pool_mode = pool._pool_mode
        self._owns_pool = owns_pool
        self._registry = pool.registry if isinstance(pool, pgd.Pool) else None
        self._inner_pool = pool
        self.schema = schema
        self.dsn = dsn

    async def close(self) -> None:
        if self._owns_pool:
            await self._inner_pool.close()


@dataclass(frozen=True, kw_only=True, slots=True)
class _IsolationConfig:
    tables: tuple[_TableOrType, ...] = ()
    setup: _SetupCallback | None = None
    max_size: int = 4
    pool_mode: PoolMode = PoolMode.DIRECT
    keep_on_failure: bool = False
    check_leaks: bool = True
    strict_leaks: bool = False
    is_failed: Callable[[], bool] | None = None


class _SessionAdminPool:
    """Reuses one session-scoped admin `Pool` per active asyncio event loop."""

    __slots__ = ("_dsn", "_loop", "_pool")

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pool: Pool | None = None

    async def get(self) -> Pool:
        loop = asyncio.get_running_loop()
        if self._pool is not None and self._loop is loop and not loop.is_closed():
            return self._pool
        await self.close_if_same_loop()
        pool = await pgd.Pool.connect(self._dsn, max_size=2)
        self._loop = loop
        self._pool = pool
        return pool

    async def close_if_same_loop(self) -> None:
        pool, loop = self._pool, self._loop
        self._pool = None
        self._loop = None
        if (
            pool is not None
            and loop is not None
            and not loop.is_closed()
            and loop is asyncio.get_running_loop()
        ):
            with contextlib.suppress(Exception):
                await pool.close()


@dataclass(frozen=True, kw_only=True, slots=True)
class _TemplateSpec:
    dsn: str
    tables: tuple[_TableOrType, ...]
    setup: _SetupCallback | None
    pool_mode: PoolMode
    template_name: str | None
    can_create_db: bool
    admin_holder: _SessionAdminPool | None = field(default=None, compare=False, repr=False)


async def _apply_tables_and_setup(
    pool: Pool, tables: tuple[_TableOrType, ...], setup: _SetupCallback | None
) -> None:
    if tables:
        await pool.create_all(*tables)
    if setup is not None:
        await setup(pool)


@asynccontextmanager
async def _open_with_cleanup(
    pool_coro: Awaitable[Pool],
    cfg: _IsolationConfig,
    *,
    dsn: str,
    schema: str | None,
    label: str,
    run_setup: bool,
    cleanup: Callable[[], Awaitable[object]],
) -> AsyncGenerator[TestDB]:
    failed, pool = False, None
    try:
        pool = await pool_coro
        if run_setup:
            with SqlCoverageRecorder.pause():
                await _apply_tables_and_setup(pool, cfg.tables, cfg.setup)
        yield TestDB(pool, schema=schema, dsn=dsn, owns_pool=False)
    except BaseException:
        failed = True
        raise
    finally:
        if pool is not None:
            try:
                _check_pool_leaks(
                    pool, check_leaks=cfg.check_leaks, strict_leaks=cfg.strict_leaks, label=label
                )
            finally:
                await pool.close()
        if not (
            (failed or (cfg.is_failed is not None and cfg.is_failed())) and cfg.keep_on_failure
        ):
            with SqlCoverageRecorder.pause(), contextlib.suppress(Exception):
                await cleanup()


@asynccontextmanager
async def _open_isolated_schema(
    admin: Pool, dsn: str, schema_name: str, cfg: _IsolationConfig
) -> AsyncGenerator[TestDB]:
    with SqlCoverageRecorder.pause():
        await admin.create_schema(schema_name)
    coro = pgd.Pool.connect(
        dsn, max_size=cfg.max_size, search_path=schema_name, pool_mode=cfg.pool_mode
    )
    async with _open_with_cleanup(
        coro,
        cfg,
        dsn=dsn,
        schema=schema_name,
        label=f"TestDB(schema={schema_name})",
        run_setup=True,
        cleanup=lambda: admin.drop_schema(schema_name, cascade=True, if_exists=True),
    ) as db:
        yield db


@asynccontextmanager
async def _open_isolated_database(
    admin: Pool, dsn: str, db_name: str, cfg: _IsolationConfig, *, template: str | None = None
) -> AsyncGenerator[TestDB]:
    with SqlCoverageRecorder.pause():
        await _create_database_fast(admin, db_name, template=template)
    db_dsn = _replace_dsn_db(dsn, db_name)
    coro = pgd.Pool.connect(db_dsn, max_size=cfg.max_size, pool_mode=cfg.pool_mode)
    async with _open_with_cleanup(
        coro,
        cfg,
        dsn=db_dsn,
        schema=None,
        label=f"TestDB(db={db_name})",
        run_setup=template is None,
        cleanup=lambda: admin.drop_database(db_name, if_exists=True, force=True),
    ) as db:
        yield db


@asynccontextmanager
async def _open_clone(
    admin: Pool, dsn: str, cfg: _IsolationConfig, *, can_create_db: bool, template_name: str | None
) -> AsyncGenerator[TestDB]:
    suffix = uuid4().hex[:12]
    cm = (
        _open_isolated_database(admin, dsn, f"pgdorm_iso_{suffix}", cfg, template=template_name)
        if can_create_db and template_name is not None
        else _open_isolated_schema(admin, dsn, f"t_{suffix}", cfg)
    )
    async with cm as db:
        yield db


class TemplateDatabase:
    """Session-scoped template database provisioning fast per-test clones."""

    def __init__(
        self,
        dsn: str,
        *,
        tables: _SchemaInput = (),
        setup: _SetupCallback | None = None,
        pool_mode: PoolMode = PoolMode.DIRECT,
    ) -> None:
        self._dsn, self._tables = dsn, _normalize_schema_tables(tables)
        self._setup, self._pool_mode = setup, pool_mode
        self._admin: Pool | None = None
        self._name: str | None = None
        self._can_create_db = self._entered = False

    @property
    def name(self) -> str | None:
        return self._name

    async def __aenter__(self) -> Self:
        admin = await pgd.Pool.connect(self._dsn, max_size=2)
        self._admin, tpl_name = admin, f"pgdorm_tpl_{uuid4().hex[:12]}"
        try:
            if self._pool_mode is PoolMode.DIRECT:
                try:
                    with SqlCoverageRecorder.pause():
                        await _create_database_fast(admin, tpl_name)
                    self._name = tpl_name
                    tpl_dsn = _replace_dsn_db(self._dsn, tpl_name)
                    async with await pgd.Pool.connect(tpl_dsn, max_size=2) as tpl_pool:
                        with SqlCoverageRecorder.pause():
                            await _apply_tables_and_setup(tpl_pool, self._tables, self._setup)
                except pgd.errors.InsufficientPrivilegeError:
                    self._name, self._can_create_db = None, False
                else:
                    self._can_create_db = True
        except BaseException:
            self._name = None
            with SqlCoverageRecorder.pause(), contextlib.suppress(Exception):
                await admin.drop_database(tpl_name, if_exists=True, force=True)
            await admin.close()
            self._admin = None
            raise
        else:
            self._entered = True
            return self

    async def __aexit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        admin, tpl_name = self._admin, self._name
        self._admin = self._name = None
        self._entered = False
        if admin is None:
            return
        try:
            if tpl_name is not None:
                with SqlCoverageRecorder.pause(), contextlib.suppress(Exception):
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
        if not self._entered or self._admin is None:
            raise RuntimeError("TemplateDatabase must be entered before calling .clone().")
        cfg = _IsolationConfig(
            tables=self._tables,
            setup=self._setup,
            max_size=max_size,
            pool_mode=self._pool_mode,
            keep_on_failure=keep_on_failure,
            check_leaks=check_leaks,
            strict_leaks=strict_leaks,
        )
        async with _open_clone(
            self._admin, self._dsn, cfg, can_create_db=self._can_create_db, template_name=self._name
        ) as db:
            yield db


@asynccontextmanager
async def _clone_template_spec(
    spec: _TemplateSpec,
    *,
    max_size: int = 4,
    keep_on_failure: bool = False,
    check_leaks: bool = True,
    strict_leaks: bool = False,
    is_failed: Callable[[], bool] | None = None,
    admin_pool: Pool | None = None,
) -> AsyncGenerator[TestDB]:
    cfg = _IsolationConfig(
        tables=spec.tables,
        setup=spec.setup,
        max_size=max_size,
        pool_mode=spec.pool_mode,
        keep_on_failure=keep_on_failure,
        check_leaks=check_leaks,
        strict_leaks=strict_leaks,
        is_failed=is_failed,
    )
    if admin_pool is not None:
        async with _open_clone(
            admin_pool,
            spec.dsn,
            cfg,
            can_create_db=spec.can_create_db,
            template_name=spec.template_name,
        ) as db:
            yield db
        return
    if spec.admin_holder is not None:
        shared_admin = await spec.admin_holder.get()
        async with _open_clone(
            shared_admin,
            spec.dsn,
            cfg,
            can_create_db=spec.can_create_db,
            template_name=spec.template_name,
        ) as db:
            yield db
        return
    async with (
        await pgd.Pool.connect(spec.dsn, max_size=2) as admin,
        _open_clone(
            admin, spec.dsn, cfg, can_create_db=spec.can_create_db, template_name=spec.template_name
        ) as db,
    ):
        yield db


async def _drop_template_spec(spec: _TemplateSpec) -> None:
    if spec.admin_holder is not None:
        await spec.admin_holder.close_if_same_loop()
    if not spec.can_create_db or spec.template_name is None:
        return
    async with await pgd.Pool.connect(spec.dsn, max_size=2) as admin:
        with SqlCoverageRecorder.pause(), contextlib.suppress(Exception):
            await admin.drop_database(spec.template_name, if_exists=True, force=True)


__all__ = [
    "TemplateDatabase",
    "TestDB",
    "_IsolationConfig",
    "_SchemaInput",
    "_SessionAdminPool",
    "_SetupCallback",
    "_TableOrType",
    "_TemplateSpec",
    "_apply_tables_and_setup",
    "_clone_template_spec",
    "_create_database_fast",
    "_drop_template_spec",
    "_normalize_schema_tables",
    "_open_clone",
    "_open_isolated_database",
    "_open_isolated_schema",
    "_open_with_cleanup",
    "_replace_dsn_db",
]
