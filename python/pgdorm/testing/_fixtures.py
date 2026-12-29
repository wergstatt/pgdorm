"""Database-clone, reset, and rollback test fixtures (`isolated_db`, `make_db_fixtures`)."""

import asyncio
import contextlib
import importlib
from collections import deque
from collections.abc import AsyncGenerator, Iterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pgdorm.testing._containers import PG18_IMAGE
from pgdorm.testing._providers import _shared_postgres_dsn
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
from pgdorm.typing import FrozenRegistry, Pool, PoolMode, Registry, SqlCoverageRecorder, Table

type _AnyTable = type[object]

type _ResetItem = _AnyTable | Registry | FrozenRegistry


def _flatten_reset_items(items: Sequence[_ResetItem]) -> tuple[_AnyTable, ...]:
    out: list[_AnyTable] = []
    seen: set[_AnyTable] = set()
    for item in items:
        tables: Sequence[_AnyTable] = (
            item.tables if isinstance(item, (Registry, FrozenRegistry)) else (item,)
        )
        for tbl in tables:
            if tbl not in seen:
                seen.add(tbl)
                out.append(tbl)
    return tuple(out)


def _physical_root(tbl: _AnyTable) -> _AnyTable:
    if isinstance(tbl, type) and issubclass(tbl, Table):
        root = tbl.__pg_meta__.sti_root
        return root if isinstance(root, type) and issubclass(root, Table) else tbl
    return tbl


def _table_schema_key(tbl: _AnyTable, default_schema: str) -> tuple[str, str]:
    assert isinstance(tbl, type) and issubclass(tbl, (Table, pgd.TypeTable))
    meta = tbl.__pg_meta__
    return (str(meta.schema or default_schema), str(meta.table))


def _is_resettable_table(tbl: _AnyTable) -> bool:
    if not (isinstance(tbl, type) and issubclass(tbl, Table)):
        return False
    meta = tbl.__pg_meta__
    return not meta.abstract and not meta.read_only


def _dedup_resettable(
    tables: Sequence[_AnyTable],
    excluded_keys: set[tuple[str, str]],
    default_schema: str,
) -> dict[tuple[str, str], type[Table]]:
    by_key: dict[tuple[str, str], type[Table]] = {}
    for raw in tables:
        root = _physical_root(raw)
        if not _is_resettable_table(root):
            continue
        assert isinstance(root, type) and issubclass(root, Table)
        key = _table_schema_key(root, default_schema)
        if key in excluded_keys or key in by_key:
            continue
        by_key[key] = root
    return by_key


def _build_delete_graph(
    by_key: dict[tuple[str, str], type[Table]],
    default_schema: str,
) -> tuple[dict[tuple[str, str], list[tuple[str, str]]], dict[tuple[str, str], int]]:
    dependents: dict[tuple[str, str], list[tuple[str, str]]] = {k: [] for k in by_key}
    in_degree: dict[tuple[str, str], int] = dict.fromkeys(by_key, 0)
    for child_key, tbl in by_key.items():
        for fk in tbl.__pg_meta__.resolved_fks:
            ref_schema = fk.ref_schema or default_schema
            parent_key = (str(ref_schema), str(fk.ref_table))
            if (
                parent_key != child_key
                and parent_key in by_key
                and parent_key not in dependents[child_key]
            ):
                dependents[child_key].append(parent_key)
                in_degree[parent_key] += 1
    return dependents, in_degree


def _order_tables_for_reset(
    tables: Sequence[_ResetItem],
    exclude: Sequence[_ResetItem],
    *,
    default_schema: str = "public",
) -> tuple[type[Table], ...]:
    flat_tables = _flatten_reset_items(tables)
    flat_exclude = _flatten_reset_items(exclude)
    excluded_keys = {_table_schema_key(_physical_root(t), default_schema) for t in flat_exclude}
    by_key = _dedup_resettable(flat_tables, excluded_keys, default_schema)
    if not by_key:
        return ()

    dependents, in_degree = _build_delete_graph(by_key, default_schema)
    queue: deque[tuple[str, str]] = deque(sorted(k for k, deg in in_degree.items() if deg == 0))
    ordered_keys: list[tuple[str, str]] = []
    while queue:
        curr = queue.popleft()
        ordered_keys.append(curr)
        for nxt in sorted(dependents[curr]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(ordered_keys) < len(by_key):
        ordered_set = set(ordered_keys)
        ordered_keys.extend(sorted(k for k in by_key if k not in ordered_set))
    return tuple(by_key[k] for k in ordered_keys)


def _nullable_self_fk_cols(tbl: type[Table], default_schema: str) -> tuple[str, ...]:
    meta = tbl.__pg_meta__
    self_key = (str(meta.schema or default_schema), str(meta.table))
    cols_map = meta.columns
    nullable_cols: list[str] = []
    for fk in meta.resolved_fks:
        ref_schema = fk.ref_schema or default_schema
        if (str(ref_schema), str(fk.ref_table)) != self_key:
            continue
        for col_name in fk.columns:
            col = cols_map.get(col_name)
            if col is not None and col.nullable and col_name not in nullable_cols:
                nullable_cols.append(col_name)
    return tuple(nullable_cols)


async def reset_tables(
    pool: Pool,
    *tables: _ResetItem,
    exclude: Sequence[_ResetItem] = (),
) -> list[str]:
    default_schema = pool.search_path or "public"
    ordered = _order_tables_for_reset(tables, exclude, default_schema=default_schema)
    if not ordered:
        return []

    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for tbl in ordered:
            self_cols = _nullable_self_fk_cols(tbl, default_schema)
            if self_cols:
                null_updates = dict.fromkeys(self_cols, None)
                pipe.add(
                    pgd.update(tbl)
                    .set(**null_updates)
                    .allow_full_table(reason="reset_tables clears nullable self-FKs")
                )
            pipe.add(pgd.delete(tbl).allow_full_table(reason="reset_tables clears test table"))
    return [str(tbl.__pg_table__) for tbl in ordered]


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
            except pgd.errors.InsufficientPrivilegeError:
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
    "_ResetItem",
    "_TemplateSpec",
    "_clone_template_spec",
    "_drop_template_spec",
    "_flatten_reset_items",
    "_get_cli_flag",
    "_open_isolated_schema",
    "_open_with_cleanup",
    "_order_tables_for_reset",
    "isolated_db",
    "make_db_fixtures",
    "reset_tables",
]
