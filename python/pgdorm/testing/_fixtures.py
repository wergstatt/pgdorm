"""Database-clone, reset, and rollback test fixtures (`isolated_db`, `make_db_fixtures`)."""

import asyncio
import contextlib
import importlib
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pgdorm.testing._containers import PG18_IMAGE
from pgdorm.testing._providers import _shared_postgres_dsn
from pgdorm.testing._reset import _flatten_reset_items, reset_tables
from pgdorm.testing._rollback import RollbackTestDB, open_rollback_db
from pgdorm.testing._root import pgd
from pgdorm.testing._template import (
    TemplateDatabase,
    TestDB,
    _apply_tables_and_setup,
    _clone_template_spec,
    _drop_template_spec,
    _IsolationConfig,
    _normalize_schema_tables,
    _open_isolated_database,
    _open_isolated_schema,
    _open_with_cleanup,
    _replace_dsn_db,
    _SchemaInput,
    _SessionAdminPool,
    _SetupCallback,
    _TemplateSpec,
)
from pgdorm.typing import PoolMode, SqlCoverageRecorder

type IsolationMode = Literal["template", "reset", "rollback"]

_VALID_ISOLATIONS: frozenset[str] = frozenset({"template", "reset", "rollback"})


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
    cfg = _IsolationConfig(
        tables=_normalize_schema_tables(tables),
        setup=setup,
        max_size=max_size,
        pool_mode=pool_mode,
        keep_on_failure=keep_on_failure,
        check_leaks=check_leaks,
    )
    suffix = uuid4().hex[:12]
    async with await pgd.Pool.connect(dsn, max_size=2) as admin:
        if pool_mode is PoolMode.DIRECT:
            try:
                async with _open_isolated_database(
                    admin, dsn, f"pgdorm_iso_{suffix}", cfg, template=template
                ) as db:
                    yield db
            except pgd.InsufficientPrivilegeError:
                pass
            else:
                return
        async with _open_isolated_schema(admin, dsn, f"t_{suffix}", cfg) as db:
            yield db


def _get_cli_flag[T](config: object, flag: str, default: T) -> T:
    getoption = getattr(config, "getoption", None)
    if not callable(getoption):
        return default
    try:
        val = getoption(flag)
    except ValueError, KeyError, AttributeError:
        return default
    return default if val is None else val


@asynccontextmanager
async def _open_shared_worker_db(spec: _TemplateSpec, *, max_size: int) -> AsyncGenerator[TestDB]:
    if spec.can_create_db and spec.template_name is not None:
        db_dsn = _replace_dsn_db(spec.dsn, spec.template_name)
        pool = await pgd.Pool.connect(db_dsn, max_size=max_size, pool_mode=spec.pool_mode)
        try:
            yield TestDB(pool, schema=None, dsn=db_dsn, owns_pool=False)
        finally:
            await pool.close()
        return

    schema_name = f"t_{uuid4().hex[:12]}"
    async with await pgd.Pool.connect(spec.dsn, max_size=2) as admin:
        with SqlCoverageRecorder.pause():
            await admin.create_schema(schema_name)
        pool = await pgd.Pool.connect(
            spec.dsn, max_size=max_size, search_path=schema_name, pool_mode=spec.pool_mode
        )
        try:
            with SqlCoverageRecorder.pause():
                await _apply_tables_and_setup(pool, spec.tables, spec.setup)
            yield TestDB(pool, schema=schema_name, dsn=spec.dsn, owns_pool=False)
        finally:
            await pool.close()
            with SqlCoverageRecorder.pause(), contextlib.suppress(Exception):
                await admin.drop_schema(schema_name, cascade=True, if_exists=True)


def make_db_fixtures(
    tables: _SchemaInput = (),
    *,
    setup: _SetupCallback | None = None,
    image: str = PG18_IMAGE,
    dsn: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
    max_size: int = 4,
    keep_on_failure: bool = False,
    isolation: IsolationMode = "template",
) -> dict[str, object]:
    if isolation not in _VALID_ISOLATIONS:
        raise ValueError(
            f"Unknown isolation mode {isolation!r}; expected 'template', 'reset', or 'rollback'."
        )
    pytest_mod = importlib.import_module("pytest")
    norm_tables = _normalize_schema_tables(tables)

    @pytest_mod.fixture(scope="session")
    def pg_dsn(tmp_path_factory: object, request: object) -> Iterator[str]:
        cfg_obj = getattr(request, "config", None)
        cli_dsn = _get_cli_flag(cfg_obj, "--pgdorm-dsn", dsn)
        fresh = bool(_get_cli_flag(cfg_obj, "--pgdorm-fresh-container", False))
        wi = getattr(cfg_obj, "workerinput", None)
        worker_id = str(wi.get("workerid", "master")) if isinstance(wi, dict) else "master"
        basetemp_fn = getattr(tmp_path_factory, "getbasetemp", None)
        if not callable(basetemp_fn):
            raise TypeError("tmp_path_factory.getbasetemp is not callable")
        with _shared_postgres_dsn(
            Path(str(basetemp_fn())).parent,
            dsn=cli_dsn,
            image=image,
            worker_id=worker_id,
            fresh_container=fresh,
        ) as active_dsn:
            yield active_dsn

    @pytest_mod.fixture(scope="session")
    def pg_template(pg_dsn: str) -> Iterator[_TemplateSpec]:
        tpl = TemplateDatabase(pg_dsn, tables=norm_tables, setup=setup, pool_mode=pool_mode)
        holder = _SessionAdminPool(pg_dsn)

        async def _enter() -> _TemplateSpec:
            await tpl.__aenter__()
            return _TemplateSpec(
                dsn=pg_dsn,
                tables=norm_tables,
                setup=setup,
                pool_mode=pool_mode,
                template_name=tpl.name,
                can_create_db=tpl._can_create_db,
                admin_holder=holder,
            )

        async def _exit() -> None:
            await holder.close_if_same_loop()
            await tpl.__aexit__(None, None, None)

        try:
            yield asyncio.run(_enter())
        finally:
            asyncio.run(_exit())

    @pytest_mod.fixture
    async def db(
        pg_template: _TemplateSpec, request: object
    ) -> AsyncGenerator[TestDB | RollbackTestDB]:
        cfg = getattr(request, "config", None)
        keep = bool(_get_cli_flag(cfg, "--pgdorm-keep-db-on-failure", keep_on_failure))
        node = getattr(request, "node", None)
        if isolation == "template":
            async with _clone_template_spec(
                pg_template,
                max_size=max_size,
                keep_on_failure=keep,
                is_failed=lambda: bool(getattr(node, "_pgdorm_test_failed", False)),
            ) as cloned:
                yield cloned
            return
        if isolation == "reset":
            async with _open_shared_worker_db(pg_template, max_size=max_size) as shared:
                try:
                    yield shared
                finally:
                    failed = bool(getattr(node, "_pgdorm_test_failed", False))
                    if not (failed and keep) and norm_tables:
                        with SqlCoverageRecorder.pause():
                            await reset_tables(shared, *norm_tables)
            return
        async with (
            _open_shared_worker_db(pg_template, max_size=1) as shared,
            open_rollback_db(shared._inner_pool, schema=shared.schema, dsn=shared.dsn) as rb_db,
        ):
            yield rb_db

    return {"pg_dsn": pg_dsn, "pg_template": pg_template, "db": db}


__all__ = [
    "IsolationMode",
    "RollbackTestDB",
    "TemplateDatabase",
    "TestDB",
    "_IsolationConfig",
    "_TemplateSpec",
    "_clone_template_spec",
    "_drop_template_spec",
    "_flatten_reset_items",
    "_get_cli_flag",
    "_open_isolated_schema",
    "_open_with_cleanup",
    "isolated_db",
    "make_db_fixtures",
]
