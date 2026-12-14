import asyncio
import hashlib
import heapq
import json
import os
import re
import time
import warnings
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from functools import singledispatch
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4
lazy import fcntl

lazy import pytest
lazy from syrupy.extensions.amber import AmberSnapshotExtension
lazy from testcontainers.community.postgres import PostgresContainer
lazy from testcontainers.core.config import testcontainers_config

import pgdorm
from pgdorm import (
    AnyTable,
    Executable,
    InsufficientPrivilegeError,
    PgValue,
    Pool,
    Range,
    Table,
    inspect_coverage,
)
from pgdorm import compile as compile_query
from pgdorm.typing import (
    CompiledQuery,
    ExplainPlan,
    FrozenRegistry,
    ProxyStats,
    Registry,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageProxy,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    Trace,
)

__all__ = [
    "PG18_IMAGE",
    "PgContainerInfo",
    "ProxyStats",
    "SnapshotValue",
    "SqlBranch",
    "SqlBranchKind",
    "SqlCallsite",
    "SqlCoverageProxy",
    "SqlCoverageRecorder",
    "SqlCoverageReport",
    "SqlQueryCoverage",
    "TemplateDatabase",
    "TestDB",
    "assert_compiles",
    "compile_query",
    "inspect_coverage",
    "isolated_db",
    "make_db_fixtures",
    "make_syrupy_extension",
    "normalize_sql_for_docs",
    "postgres_container",
    "reset_tables",
    "sql_coverage",
]

PG18_IMAGE = "postgres:18-alpine"

type _SnapshotAtom = Table | Trace | ExplainPlan | PgValue
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]


class _TestLocationProto(Protocol):
    @property
    def snapshot_name(self) -> str: ...


class _SnapshotExtensionProto(Protocol):
    def __init__(self) -> None: ...
    @classmethod
    def get_snapshot_name(
        cls, *, test_location: _TestLocationProto, index: int | str = 0
    ) -> str: ...
    def serialize(
        self,
        data: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize accepts any value
        **kwargs: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize kwargs
    ) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class PgContainerInfo:
    """Connection metadata for a running PostgreSQL test container or external `--dsn`."""

    major_version: int
    host: str
    port: int
    user: str
    password: str
    database: str
    pgbouncer: bool = False
    container_id: str | None = None
    dsn_override: str | None = None
    pool_mode_override: pgdorm.enums.PoolMode | None = None
    admin_dsn: str | None = None

    @property
    def dsn(self) -> str:
        return (
            self.dsn_override
            if self.dsn_override is not None
            else f"postgresql://{self.user}:{self.password}@{self.host}:{self.port}/{self.database}"
        )

    @property
    def pool_mode(self) -> pgdorm.enums.PoolMode:
        if self.pool_mode_override is not None:
            return self.pool_mode_override
        return pgdorm.enums.PoolMode.TRANSACTION if self.pgbouncer else pgdorm.enums.PoolMode.DIRECT

    @property
    def is_external(self) -> bool:
        return self.dsn_override is not None


class TestDB(Pool):
    """Test-scoped Pool pinned to an isolated PostgreSQL schema or database."""

    __test__ = False
    __slots__ = ("dsn", "schema")

    def __init__(self, pool: Pool, schema: str, *, dsn: str = "") -> None:
        super().__init__(pool._rust, search_path=schema, pool_mode=pool._pool_mode)
        self.schema = schema
        self.dsn = dsn


type _SetupCallback = Callable[[Pool], Awaitable[object]]
type _SchemaInput = Registry | FrozenRegistry | Sequence[AnyTable]
type _NormalizedSchema = Registry | FrozenRegistry | tuple[AnyTable, ...]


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
    pool_mode: pgdorm.enums.PoolMode = pgdorm.enums.PoolMode.DIRECT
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
        pool_mode: pgdorm.enums.PoolMode = pgdorm.enums.PoolMode.DIRECT,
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
        except InsufficientPrivilegeError:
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
    pool_mode: pgdorm.enums.PoolMode = pgdorm.enums.PoolMode.DIRECT,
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
        except InsufficientPrivilegeError:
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
    deps = {
        ref_idx
        for fk in tbl.__pg_resolved_fks__
        if (ref_idx := index_by_key.get((fk.ref_schema or default_schema, fk.ref_table)))
        is not None
        and ref_idx != idx
    }
    parent = getattr(tbl.__pg_inheritance__, "parent", None)
    if parent is not None:
        parent_idx = index_by_key.get(_table_schema_key(parent, default_schema))
        if parent_idx is not None and parent_idx != idx:
            deps.add(parent_idx)
    return deps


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


async def reset_tables(
    pool: Pool,
    *tables: AnyTable,
    exclude: Sequence[AnyTable] = (),
) -> list[str]:
    """Delete all rows from `tables` in reverse FK/CTI order inside a single 1-RTT pipeline.

    Skips `View`s, `TypeTable`s, and `read_only=True` tables, and nulls nullable self-FKs first.
    """
    default_schema = pool._search_path
    reset_order = _order_tables_for_reset(tables, exclude, default_schema=default_schema)
    if not reset_order:
        return []
    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        for tbl in reset_order:
            for fk_cols in _nullable_self_fk_cols(tbl, default_schema):
                pipe.add(
                    pgdorm.update(tbl)
                    .set(**dict.fromkeys(fk_cols))
                    .unfiltered(reason="reset_tables")
                    .allow_full_table(reason="reset_tables")
                )
        for tbl in reset_order:
            pipe.add(
                pgdorm.delete(tbl)
                .unfiltered(reason="reset_tables")
                .allow_full_table(reason="reset_tables")
            )
    return [tbl.__pg_table__ for tbl in reset_order]


@contextmanager
def sql_coverage(
    *,
    sources: Sequence[str] = (),
    include_internal: bool = False,
) -> Generator[SqlCoverageRecorder]:
    """Collect structural SQL AST branch coverage for queries executed inside this block."""
    recorder = SqlCoverageRecorder(sources=sources, include_internal=include_internal)
    with recorder:
        yield recorder


_SCHEMA_QUAL_RE = re.compile(r'"?(?:t_[0-9a-f]{12}|dorm_(?:ro|rw)_[a-z0-9_]+)"?\.')
_SCHEMA_NAME_RE = re.compile(r'"?\b(?:t_[0-9a-f]{12}|dorm_(?:ro|rw)_[a-z0-9_]+)\b"?')
_PG_PARAM_SUFFIX_RE = re.compile(r"\[pg\d+\]")
_SNAPSHOT_TYPES = (Table, Trace, ExplainPlan, Range, UUID, datetime, tuple)
_SNAPSHOT_LIST_ELEMS = (Table, ExplainPlan, Range, tuple)


def normalize_sql_for_docs(sql: str) -> str:
    """Strip ephemeral per-test schema prefixes (`\"t_<hex>\".`) and name bare ones `<schema>`."""
    return _SCHEMA_NAME_RE.sub("<schema>", _SCHEMA_QUAL_RE.sub("", sql))


def assert_compiles(
    stmt: Executable[object],
    expected_sql: str,
    *,
    param_types: Sequence[str] | None = None,
    search_path: str | None = None,
    cacheable: bool | None = None,
    requires_pg19: bool | None = None,
) -> CompiledQuery:
    """Compile `stmt` and assert canonical SQL plus optional parameter/capability metadata."""
    compiled = compile_query(stmt, search_path=search_path)
    assert compiled.sql == expected_sql, (
        f"Compiled SQL mismatch:\n--- actual ---\n{compiled.sql}\n--- expected ---\n{expected_sql}"
    )
    if param_types is not None:
        assert tuple(compiled.param_types) == tuple(param_types), (
            f"param_types mismatch: {compiled.param_types!r} != {tuple(param_types)!r}"
        )
    if cacheable is not None:
        assert compiled.cacheable is cacheable
    if requires_pg19 is not None:
        assert compiled.requires_pg19 is requires_pg19
    return compiled


def _format_type_name(val: SnapshotValue) -> str:
    match val:
        case list() if not val:
            return "list"
        case list():
            elem_types = sorted({type(x).__name__ for x in val})
            return f"list[{' | '.join(elem_types)}]"
        case _:
            return type(val).__name__


@singledispatch
def _format_value(val: SnapshotValue, _indent: int = 0) -> str:
    return repr(val)


@_format_value.register(Table)
def _(val: Table, indent: int = 0) -> str:
    pad, inner = " " * indent, " " * (indent + 2)
    cls = type(val)
    body = [
        f"{inner}{n}: {_format_type_name(v := getattr(val, cls.__pg_columns__[n].slot_name))} "
        f"= {_format_value(v, indent + 2)},"
        for n in cls.__pg_column_order__
    ]
    return "\n".join([f"{cls.__name__}(", *body, f"{pad})"])


@_format_value.register(Range)
def _(val: Range[PgValue], indent: int = 0) -> str:
    if val.empty:
        return "Range(empty)"
    lb, ub = "[" if val.lower_inc else "(", "]" if val.upper_inc else ")"
    return f"Range({lb}{_format_value(val.lower, indent)}, {_format_value(val.upper, indent)}{ub})"


@_format_value.register(Enum)
def _(val: Enum, _indent: int = 0) -> str:
    return f"{type(val).__name__}.{val.name}"


@_format_value.register(UUID)
def _(val: UUID, _indent: int = 0) -> str:
    return f"<UUID(v{val.version})>"


@_format_value.register(datetime)
def _(val: datetime, _indent: int = 0) -> str:
    if val.tzinfo is None:
        return "<datetime(naive)>"
    return f"<datetime({'UTC' if val.tzinfo == UTC else val.tzinfo})>"


@_format_value.register(ExplainPlan)
def _(val: ExplainPlan, indent: int = 0) -> str:
    pad, inner = " " * indent, " " * (indent + 2)
    sql_lines = "\n".join(
        f"{inner}  {ln}" if ln else "" for ln in normalize_sql_for_docs(val.sql).splitlines()
    )
    tree_lines = "\n".join(f"{inner}  {ln}" for ln in val.format_structure().splitlines())
    return f"ExplainPlan(\n{inner}sql:\n{sql_lines}\n{inner}plan:\n{tree_lines}\n{pad})"


@_format_value.register(Trace)
def _(val: Trace, indent: int = 0) -> str:
    pad, inner = " " * indent, " " * (indent + 2)
    lines = [f"Trace(rtts={val.rtts}, statements={val.statement_count}, flushes=["]
    for ev in val.events:
        lines.append(f"{inner}Wave(sync={ev.sync_count}, sql=[")
        for st in ev.statements:
            indented = "\n".join(
                f"{inner}    {ln}" if ln else ""
                for ln in normalize_sql_for_docs(st.sql).splitlines()
            )
            lines.extend((f"{inner}  ---", indented))
        lines.append(f"{inner}]),")
    lines.append(f"{pad}])")
    return "\n".join(lines)


@_format_value.register(list)
def _(val: list[SnapshotValue], indent: int = 0) -> str:
    if not val:
        return "[]"
    if isinstance(val[0], Table):
        pad, inner = " " * indent, " " * (indent + 2)
        return "\n".join(
            ["[", *(f"{inner}{_format_value(x, indent + 2)}," for x in val), f"{pad}]"]
        )
    return "[" + ", ".join(_format_value(x, indent) for x in val) + "]"


@_format_value.register(tuple)
def _(val: tuple[SnapshotValue, ...], indent: int = 0) -> str:
    return "(" + ", ".join(_format_value(x, indent) for x in val) + ")"


def make_syrupy_extension() -> type[_SnapshotExtensionProto]:
    """Build a `syrupy` `AmberSnapshotExtension` tailored for typed `pgdorm` models & traces."""

    class PgdormSnapshotExtension(AmberSnapshotExtension):
        @classmethod
        def get_snapshot_name(
            cls, *, test_location: _TestLocationProto, index: int | str = 0
        ) -> str:
            base = _PG_PARAM_SUFFIX_RE.sub("", str(test_location.snapshot_name))
            match index:
                case str():
                    return f"{base}[{index}]"
                case _ if index:
                    return f"{base}.{index}"
                case _:
                    return base

        def serialize(
            self,
            data: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize override
            **kwargs: Any,  # typing-boundary: syrupy AmberSnapshotExtension.serialize override
        ) -> str:
            if isinstance(data, _SNAPSHOT_TYPES) or (
                isinstance(data, list) and bool(data) and isinstance(data[0], _SNAPSHOT_LIST_ELEMS)
            ):
                return _format_value(data)
            return super().serialize(data, **kwargs)

    return PgdormSnapshotExtension


class _LazyPostgresContainer:
    """Composition proxy deferring `PostgresContainer` (and `DockerClient`) creation until use."""

    def __init__(
        self,
        *,
        image: str,
        username: str,
        password: str,
        dbname: str,
        command: str | None,
        port: int = 5432,
    ) -> None:
        self._raw_image = image
        self.image = testcontainers_config.hub_image_name_prefix + image
        self.username = username
        self.password = password
        self.dbname = dbname
        self.port = port
        self.driver = ""
        self._command = command
        self._inner: PostgresContainer | None = None
        self._pending: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def _materialize(self) -> PostgresContainer:
        if self._inner is None:
            ctr = PostgresContainer(
                image=self._raw_image,
                username=self.username,
                password=self.password,
                dbname=self.dbname,
                port=self.port,
                driver=None,
            )
            if self._command is not None:
                ctr = ctr.with_command(self._command)
            for method_name, args, kwargs in self._pending:
                getattr(ctr, method_name)(*args, **kwargs)
            self._pending.clear()
            self._inner = ctr
        return self._inner

    def stop(self, *, force: bool = True, delete_volume: bool = True) -> None:
        if self._inner is not None:
            self._inner.stop(force=force, delete_volume=delete_volume)

    def __enter__(self) -> PostgresContainer:
        return self._materialize().__enter__()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.stop()

    def __getattr__(
        self, name: str
    ) -> Any:  # typing-boundary: delegates testcontainers container attributes and fluent builders
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        if self._inner is None and (name.startswith("with_") or name == "waiting_for"):
            if not hasattr(PostgresContainer, name):
                raise AttributeError(name)

            def _defer(
                *args: Any,  # typing-boundary: forwards fluent testcontainers method args
                **kwargs: Any,  # typing-boundary: forwards fluent testcontainers method kwargs
            ) -> Self:
                self._pending.append((name, args, kwargs))
                return self

            return _defer
        return getattr(self._materialize(), name)


def postgres_container(
    *,
    image: str = PG18_IMAGE,
    username: str = "postgres",
    password: str = "pgdorm_test_password",  # noqa: S107 — local testcontainer default
    dbname: str = "pgdorm",
    command: str | None = None,
) -> PostgresContainer:
    """Build a configured `testcontainers` PostgreSQL container (`driver=None`, `PG18_IMAGE`).

    Defers connecting to the Docker daemon until `get_docker_client()` / `start()` is invoked,
    so callers can construct and inspect the container config even when no daemon is reachable.
    """
    return _LazyPostgresContainer(  # ty: ignore[invalid-explicit-return]
        image=image,
        username=username,
        password=password,
        dbname=dbname,
        command=command,
    )


def _start_postgres_container(image: str, command: str | None) -> tuple[str, Callable[[], None]]:
    ctr = postgres_container(image=image, command=command)
    ctr.start()
    host = ctr.get_container_host_ip()
    port = int(ctr.get_exposed_port(5432))
    url = f"postgresql://{ctr.username}:{ctr.password}@{host}:{port}/{ctr.dbname}"
    return url, ctr.stop


@contextmanager
def _interprocess_lock(lock_path: Path) -> Generator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@dataclass(frozen=True, kw_only=True, slots=True)
class _SharedPgState:
    refs: int
    dsn: str

    def to_json(self) -> str:
        return json.dumps({"refs": self.refs, "dsn": self.dsn})

    @classmethod
    def from_json(cls, text: str) -> _SharedPgState:
        raw: object = json.loads(text)
        if not isinstance(raw, dict):
            raise TypeError(f"Expected JSON object in shared PG state file, got {type(raw)}")
        return cls(refs=int(raw.get("refs", 0)), dsn=str(raw.get("dsn", "")))


def _acquire_shared_dsn(
    lock_path: Path,
    state_file: Path,
    starter: Callable[[], tuple[str, Callable[[], None]]],
) -> tuple[str, Callable[[], None] | None]:
    with _interprocess_lock(lock_path):
        if state_file.is_file():
            state = _SharedPgState.from_json(state_file.read_text(encoding="utf-8"))
            updated = _SharedPgState(refs=state.refs + 1, dsn=state.dsn)
            state_file.write_text(updated.to_json(), encoding="utf-8")
            return state.dsn, None
        dsn, stop_fn = starter()
        state_file.write_text(_SharedPgState(refs=1, dsn=dsn).to_json(), encoding="utf-8")
        return dsn, stop_fn


def _release_shared_dsn(
    lock_path: Path,
    state_file: Path,
    owner_stop: Callable[[], None] | None,
    *,
    drain_timeout: float = 300.0,
) -> None:
    with _interprocess_lock(lock_path):
        state = _SharedPgState.from_json(state_file.read_text(encoding="utf-8"))
        remaining = max(0, state.refs - 1)
        state_file.write_text(
            _SharedPgState(refs=remaining, dsn=state.dsn).to_json(), encoding="utf-8"
        )
    if owner_stop is None:
        return
    deadline = time.monotonic() + drain_timeout
    while remaining > 0 and time.monotonic() < deadline:
        time.sleep(0.05)
        with _interprocess_lock(lock_path):
            remaining = _SharedPgState.from_json(state_file.read_text(encoding="utf-8")).refs
    try:
        owner_stop()
    finally:
        state_file.unlink(missing_ok=True)


@contextmanager
def _shared_postgres_dsn(
    tmp_dir: Path,
    *,
    image: str = PG18_IMAGE,
    command: str | None = None,
    dsn: str | None = None,
    worker_id: str = "master",
    _starter: Callable[[], tuple[str, Callable[[], None]]] | None = None,
) -> Generator[str]:
    """Yield one PostgreSQL DSN shared across pytest-xdist workers (or an external DSN)."""
    resolved = dsn or os.environ.get("PGDORM_TEST_DSN") or None
    if resolved is not None:
        yield resolved
        return
    starter = _starter or (lambda: _start_postgres_container(image, command))
    if worker_id == "master":
        started_dsn, stop_fn = starter()
        try:
            yield started_dsn
        finally:
            stop_fn()
        return
    key = hashlib.sha256(f"{image}\0{command or ''}".encode()).hexdigest()[:12]
    lock_path = tmp_dir / f"pgdorm_pg_{key}.lock"
    state_file = tmp_dir / f"pgdorm_pg_{key}.json"
    shared_dsn, owner_stop = _acquire_shared_dsn(lock_path, state_file, starter)
    try:
        yield shared_dsn
    finally:
        _release_shared_dsn(lock_path, state_file, owner_stop)


@dataclass(frozen=True, kw_only=True, slots=True)
class _TemplateSpec:
    dsn: str
    tables: _NormalizedSchema
    setup: _SetupCallback | None
    pool_mode: pgdorm.enums.PoolMode
    template_name: str | None
    can_create_db: bool


async def _create_template_spec(
    dsn: str,
    tables: _NormalizedSchema,
    setup: _SetupCallback | None,
    pool_mode: pgdorm.enums.PoolMode,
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
    pool_mode: pgdorm.enums.PoolMode = pgdorm.enums.PoolMode.DIRECT,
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
