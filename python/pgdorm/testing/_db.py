import asyncio
import heapq
import os
import warnings
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

lazy import pytest

from pgdorm.testing._container import PG18_IMAGE, _shared_postgres_dsn
from pgdorm.typing import Delete, FrozenRegistry, Pool, PoolMode, Registry, Table, TypeTable, Update

type AnyTable = type[Table | TypeTable]
type _ResetItem = AnyTable | Registry | FrozenRegistry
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


def _table_schema_key(tbl: AnyTable, default_schema: str | None) -> tuple[str | None, str]:
    return (tbl.__pg_schema__ or default_schema, tbl.__pg_table__)


def _collect_reset_tables(
    tables: Sequence[AnyTable],
    exclude: Sequence[AnyTable],
    *,
    default_schema: str | None,
) -> tuple[list[type[Table]], dict[tuple[str | None, str], int]]:
    excluded_keys = {
        _table_schema_key(getattr(t.__pg_inheritance__, "root", None) or t, default_schema)
        for t in exclude
        if issubclass(t, Table)
    }
    unique: list[type[Table]] = []
    index_by_key: dict[tuple[str | None, str], int] = {}
    for raw_tbl in tables:
        if not issubclass(raw_tbl, Table) or raw_tbl.__pg_abstract__ or raw_tbl.__pg_read_only__:
            continue
        root_tbl: object = getattr(raw_tbl.__pg_inheritance__, "root", None)
        tbl: type[Table] = (
            root_tbl if isinstance(root_tbl, type) and issubclass(root_tbl, Table) else raw_tbl
        )
        key = _table_schema_key(tbl, default_schema)
        if key in excluded_keys or key in index_by_key:
            continue
        index_by_key[key] = len(unique)
        unique.append(tbl)
    return unique, index_by_key


def _reset_table_deps(
    tbl: type[Table],
    idx: int,
    index_by_key: dict[tuple[str | None, str], int],
    default_schema: str | None,
) -> set[int]:
    return {
        ref_idx
        for fk in tbl.__pg_resolved_fks__
        if (ref_idx := index_by_key.get((fk.ref_schema or default_schema, fk.ref_table)))
        is not None
        and ref_idx != idx
    }


def _build_reset_dep_graph(
    unique: Sequence[type[Table]],
    index_by_key: dict[tuple[str | None, str], int],
    default_schema: str | None,
) -> tuple[list[list[int]], list[int]]:
    n = len(unique)
    dependents: list[list[int]] = [[] for _ in range(n)]
    in_degree = [0] * n
    for idx, tbl in enumerate(unique):
        for dep in _reset_table_deps(tbl, idx, index_by_key, default_schema):
            dependents[dep].append(idx)
            in_degree[idx] += 1
    return dependents, in_degree


def _order_tables_for_reset(
    tables: Sequence[AnyTable],
    exclude: Sequence[AnyTable],
    *,
    default_schema: str | None,
) -> tuple[type[Table], ...]:
    unique, index_by_key = _collect_reset_tables(tables, exclude, default_schema=default_schema)
    n = len(unique)
    dependents, in_degree = _build_reset_dep_graph(unique, index_by_key, default_schema)
    ready = [i for i, deg in enumerate(in_degree) if deg == 0]
    heapq.heapify(ready)
    ordered_idx: list[int] = []
    ordered_set: set[int] = set()
    while len(ordered_idx) < n:
        if not ready:
            breaker = next(i for i in range(n) if i not in ordered_set)
            in_degree[breaker] = 0
            heapq.heappush(ready, breaker)
        cur = heapq.heappop(ready)
        ordered_idx.append(cur)
        ordered_set.add(cur)
        for nxt in dependents[cur]:
            if nxt not in ordered_set:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    heapq.heappush(ready, nxt)
    return tuple(unique[i] for i in reversed(ordered_idx))


def _nullable_self_fk_cols(
    tbl: type[Table], default_schema: str | None
) -> tuple[tuple[str, ...], ...]:
    tbl_key = _table_schema_key(tbl, default_schema)
    return tuple(
        fk.columns
        for fk in tbl.__pg_resolved_fks__
        if (fk.ref_schema or default_schema, fk.ref_table) == tbl_key
        and all(tbl.__pg_columns__[c].nullable for c in fk.columns)
    )


def _flatten_reset_items(items: Sequence[_ResetItem]) -> tuple[AnyTable, ...]:
    out: dict[AnyTable, None] = {}
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            out.update(dict.fromkeys(item.tables))
        else:
            out[item] = None
    return tuple(out)


async def reset_tables(
    pool: Pool,
    *tables: _ResetItem,
    exclude: Sequence[_ResetItem] = (),
) -> list[str]:
    """Delete all rows from `tables` in reverse FK order inside a single 1-RTT pipeline.

    Accepts `Table`/`TypeTable` classes and `Registry`/`FrozenRegistry` manifests.
    Skips `TypeTable`s and `read_only=True` tables, and nulls nullable self-FKs first.
    """
    default_schema = pool.search_path
    flat_tables = _flatten_reset_items(tables)
    flat_exclude = _flatten_reset_items(exclude)
    reset_order = _order_tables_for_reset(flat_tables, flat_exclude, default_schema=default_schema)
    if not reset_order:
        return []
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for tbl in reset_order:
            for fk_cols in _nullable_self_fk_cols(tbl, default_schema):
                pipe.add(
                    Update(_table=tbl)
                    .set(**dict.fromkeys(fk_cols))
                    .unfiltered(reason="reset_tables")
                    .allow_full_table(reason="reset_tables")
                )
        for tbl in reset_order:
            pipe.add(
                Delete(_table=tbl)
                .unfiltered(reason="reset_tables")
                .allow_full_table(reason="reset_tables")
            )
    return [tbl.__pg_table__ for tbl in reset_order]


@dataclass(frozen=True, kw_only=True, slots=True)
class _TemplateSpec:
    dsn: str
    tables: _NormalizedSchema
    setup: _SetupCallback | None
    pool_mode: PoolMode
    template_name: str | None
    can_create_db: bool


async def _create_template_spec(
    dsn: str,
    tables: _NormalizedSchema,
    setup: _SetupCallback | None,
    pool_mode: PoolMode,
) -> _TemplateSpec:
    async with TemplateDatabase(dsn, tables=tables, setup=setup, pool_mode=pool_mode) as tpl:
        tpl_name = tpl.name
        can_create = tpl._can_create_db
        tpl._template_name = None  # keep template DB alive for session lifetime
    return _TemplateSpec(
        dsn=dsn,
        tables=tables,
        setup=setup,
        pool_mode=pool_mode,
        template_name=tpl_name,
        can_create_db=can_create,
    )


async def _drop_template_spec(spec: _TemplateSpec) -> None:
    if spec.template_name is None:
        return
    async with await Pool.connect(spec.dsn, max_size=1, pool_mode=spec.pool_mode) as admin:
        await admin.drop_database(spec.template_name, if_exists=True, force=True)


@asynccontextmanager
async def _clone_template_spec(
    spec: _TemplateSpec,
    *,
    max_size: int,
    keep_on_failure: bool,
    strict_leaks: bool,
    is_failed: Callable[[], bool] | None = None,
) -> AsyncGenerator[TestDB]:
    target_name = f"t_{uuid4().hex[:12]}"
    cfg = _IsolationConfig(
        tables=spec.tables,
        setup=spec.setup,
        template=spec.template_name,
        max_size=max_size,
        pool_mode=spec.pool_mode,
        keep_on_failure=keep_on_failure,
        check_leaks=True,
        strict_leaks=strict_leaks,
    )
    async with await Pool.connect(spec.dsn, max_size=2, pool_mode=spec.pool_mode) as admin:
        if spec.can_create_db and spec.template_name is not None:
            await admin.create_database(target_name, template=spec.template_name)
            async with _open_isolated_database(
                admin, spec.dsn, target_name, cfg, apply_setup=False, is_failed=is_failed
            ) as test_db:
                yield test_db
        else:
            async with _open_isolated_schema(
                admin, spec.dsn, target_name, cfg, is_failed=is_failed
            ) as test_db:
                yield test_db


def _get_cli_flag(config: object, name: str, default: object) -> object:
    getoption = getattr(config, "getoption", None)
    if not callable(getoption):
        return default
    try:
        return getoption(name)
    except ValueError:
        return default


def make_db_fixtures(
    tables: _SchemaInput = (),
    *,
    setup: _SetupCallback | None = None,
    image: str = PG18_IMAGE,
    command: str | None = None,
    dsn: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
    max_size: int = 4,
    keep_on_failure: bool = False,
) -> dict[str, object]:
    """Return xdist-safe `pg_dsn`, `pg_template`, and per-test `db` fixtures for `conftest.py`.

    Usage (3-line `conftest.py`)::

        from pgdorm.testing import make_db_fixtures
        from myapp.models import SCHEMA

        globals().update(make_db_fixtures(SCHEMA))
    """
    frozen_tables = _normalize_schema_input(tables)

    @pytest.fixture(scope="session")
    def pg_dsn(
        tmp_path_factory: pytest.TempPathFactory,
        request: pytest.FixtureRequest,
    ) -> Generator[str]:
        cli_dsn = _get_cli_flag(request.config, "--pgdorm-dsn", None)
        resolved_dsn = str(cli_dsn) if cli_dsn else dsn
        worker_input = getattr(request.config, "workerinput", None)
        worker_id = (
            str(worker_input.get("workerid", "master"))
            if isinstance(worker_input, dict)
            else "master"
        )
        with _shared_postgres_dsn(
            tmp_path_factory.getbasetemp().parent,
            image=image,
            command=command,
            dsn=resolved_dsn,
            worker_id=worker_id,
        ) as active_dsn:
            yield active_dsn

    @pytest.fixture(scope="session")
    def pg_template(pg_dsn: str) -> Generator[_TemplateSpec]:
        spec = asyncio.run(_create_template_spec(pg_dsn, frozen_tables, setup, pool_mode))
        try:
            yield spec
        finally:
            asyncio.run(_drop_template_spec(spec))

    @pytest.fixture
    async def db(
        pg_template: _TemplateSpec,
        request: pytest.FixtureRequest,
    ) -> AsyncGenerator[TestDB]:
        cli_keep = bool(_get_cli_flag(request.config, "--pgdorm-keep-db-on-failure", False))
        cli_strict = bool(_get_cli_flag(request.config, "--pgdorm-strict-leaks", False))
        env_strict = os.environ.get("PGDORM_STRICT_LEAKS", "").lower() in ("1", "true", "yes")
        node = request.node
        async with _clone_template_spec(
            pg_template,
            max_size=max_size,
            keep_on_failure=keep_on_failure or cli_keep,
            strict_leaks=cli_strict or env_strict,
            is_failed=lambda: bool(node.__dict__.get("_pgdorm_call_failed", False)),
        ) as test_db:
            yield test_db

    return {
        "pg_dsn": pg_dsn,
        "pg_template": pg_template,
        "db": db,
    }
