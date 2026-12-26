import asyncio
import heapq
import os
from collections.abc import AsyncGenerator, Callable, Generator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from pgdorm.testing._container import PG18_IMAGE, _shared_postgres_dsn
from pgdorm.testing._db import (
    AnyTable,
    TemplateDatabase,
    TestDB,
    _IsolationConfig,
    _normalize_schema_input,
    _NormalizedSchema,
    _open_isolated_database,
    _open_isolated_schema,
    _SchemaInput,
    _SetupCallback,
)
from pgdorm.typing import Delete, FrozenRegistry, Pool, PoolMode, Registry, Table, Update

type _ResetItem = AnyTable | Registry | FrozenRegistry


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
    import pytest  # noqa: PLC0415 — optional pytest dependency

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
