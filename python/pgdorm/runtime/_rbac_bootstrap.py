"""Declarative RBAC and RLS bootstrap for `Pool.create_all(...)`."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never

from pgdorm._pgdorm import PostgresError, RustCompiledDdl, RustPool, ddl_as_query
from pgdorm.enums import PoolMode
from pgdorm.model import (
    AnyTable,
    FrozenRegistry,
    Grant,
    Registry,
    RegistryItem,
    Role,
    SchemaLintError,
)
from pgdorm.query import compile_statement, func, select_expr
from pgdorm.runtime._tx import _TxContext

_DUPLICATE_OBJECT_SQLSTATE = "42710"
_DEFAULT_SEQUENCE_PRIVS: tuple[str, ...] = ("USAGE", "SELECT")


@dataclass(frozen=True, kw_only=True, slots=True)
class _PolicyDdlSpec:
    schema: str
    table: str
    name: str
    using_sql: str | None
    with_check_sql: str | None
    cmd: str
    permissive: bool
    roles: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class RbacBootstrapPlan:
    """Ordered DDL batches emitted by `Pool.create_all(...)` for RBAC roles, grants, and RLS."""

    role_ddls: tuple[RustCompiledDdl, ...]
    grant_and_rls_ddls: tuple[RustCompiledDdl, ...]
    policy_ddls: tuple[RustCompiledDdl, ...]


def extract_registry_roles(args: Sequence[RegistryItem]) -> tuple[Role, ...]:
    """Collect and deduplicate declarative `pg.Role` definitions from Registry arguments."""
    by_name: dict[str, Role] = {}
    for item in args:
        if not isinstance(item, (Registry, FrozenRegistry)):
            continue
        for role in item.roles:
            prev = by_name.get(role.name)
            if prev is None:
                by_name[role.name] = role
            elif prev != role:
                raise SchemaLintError(
                    f"Conflicting pg.Role definitions for {role.name!r} in create_all()."
                )
    return tuple(by_name.values())


def needs_rbac_bootstrap(tables: Sequence[AnyTable], roles: Sequence[Role]) -> bool:
    """Return True when `create_all` must emit RBAC roles/grants or table RLS/policies."""
    return bool(roles) or any(
        tbl.__pg_rls_enabled__ or tbl.__pg_rls_forced__ or tbl.__pg_resolved_policies__
        for tbl in tables
    )


def _append_unique(ddls: list[RustCompiledDdl], seen: set[str], ddl: RustCompiledDdl) -> None:
    if ddl.sql not in seen:
        seen.add(ddl.sql)
        ddls.append(ddl)


def _permanent_tables_by_schema(
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
) -> dict[str, tuple[str, ...]]:
    grouped: dict[str, list[str]] = {}
    for tbl in tables:
        if tbl.__pg_temp_mode__ is not None or tbl.__pg_read_only__:
            continue
        schema = tbl.__pg_schema__ or search_path or "public"
        grouped.setdefault(schema, []).append(tbl.__pg_table__)
    return {sch: tuple(dict.fromkeys(names)) for sch, names in grouped.items()}


def _expand_tables_grant(
    role_name: str,
    grant: Grant,
    privs: list[str],
    tables_by_schema: Mapping[str, tuple[str, ...]],
    ddls: list[RustCompiledDdl],
    seen: set[str],
) -> None:
    if grant.include_schema:
        _append_unique(
            ddls, seen, RustCompiledDdl.grant_schema(grant.schema_name, role_name, ("USAGE",))
        )
    for tbl_name in tables_by_schema.get(grant.schema_name, ()):
        _append_unique(
            ddls, seen, RustCompiledDdl.grant_table(grant.schema_name, tbl_name, role_name, privs)
        )
    if grant.include_sequences:
        _append_unique(
            ddls,
            seen,
            RustCompiledDdl.grant_schema_sequences(
                grant.schema_name, role_name, _DEFAULT_SEQUENCE_PRIVS
            ),
        )
    if grant.default_privileges:
        _append_unique(
            ddls,
            seen,
            RustCompiledDdl.alter_default_privileges(grant.schema_name, role_name, "TABLES", privs),
        )
        if grant.include_sequences:
            _append_unique(
                ddls,
                seen,
                RustCompiledDdl.alter_default_privileges(
                    grant.schema_name, role_name, "SEQUENCES", _DEFAULT_SEQUENCE_PRIVS
                ),
            )


def _expand_grant_ddls(
    role_name: str,
    grant: Grant,
    tables_by_schema: Mapping[str, tuple[str, ...]],
    ddls: list[RustCompiledDdl],
    seen: set[str],
) -> None:
    privs = [p.value for p in grant.privileges]
    match grant.kind:
        case "schema":
            _append_unique(
                ddls, seen, RustCompiledDdl.grant_schema(grant.schema_name, role_name, privs)
            )
            if grant.include_sequences:
                _append_unique(
                    ddls,
                    seen,
                    RustCompiledDdl.grant_schema_sequences(
                        grant.schema_name, role_name, _DEFAULT_SEQUENCE_PRIVS
                    ),
                )
        case "table":
            assert grant.table_name is not None
            _append_unique(
                ddls,
                seen,
                RustCompiledDdl.grant_table(grant.schema_name, grant.table_name, role_name, privs),
            )
        case "tables":
            _expand_tables_grant(role_name, grant, privs, tables_by_schema, ddls, seen)
        case "sequences":
            _append_unique(
                ddls,
                seen,
                RustCompiledDdl.grant_schema_sequences(grant.schema_name, role_name, privs),
            )
        case _:
            assert_never(grant.kind)


def _append_table_rls_ddls(
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
    grant_and_rls: list[RustCompiledDdl],
    seen_grant_rls: set[str],
    policies: list[RustCompiledDdl],
    seen_policies: set[str],
) -> None:
    for tbl in tables:
        if tbl.__pg_temp_mode__ is not None or tbl.__pg_read_only__:
            continue
        schema = tbl.__pg_schema__ or search_path or "public"
        if tbl.__pg_rls_enabled__:
            _append_unique(
                grant_and_rls,
                seen_grant_rls,
                RustCompiledDdl.enable_rls(schema, tbl.__pg_table__, force=False),
            )
        if tbl.__pg_rls_forced__:
            _append_unique(
                grant_and_rls,
                seen_grant_rls,
                RustCompiledDdl.enable_rls(schema, tbl.__pg_table__, force=True),
            )
        for pol in tbl.__pg_resolved_policies__:
            spec = _PolicyDdlSpec(
                schema=schema,
                table=tbl.__pg_table__,
                name=pol.name,
                using_sql=pol.using_sql,
                with_check_sql=pol.with_check_sql,
                cmd=pol.cmd.value,
                permissive=pol.permissive,
                roles=pol.roles,
            )
            _append_unique(policies, seen_policies, RustCompiledDdl.create_policy(spec))


def plan_rbac_bootstrap_ddls(
    tables: Sequence[AnyTable],
    roles: Sequence[Role],
    *,
    current_user: str | None,
    search_path: str | None = None,
) -> RbacBootstrapPlan:
    """Compile deterministic RBAC role, grant, RLS, and policy DDL statements."""
    tables_by_schema = _permanent_tables_by_schema(tables, search_path=search_path)
    role_ddls: list[RustCompiledDdl] = []
    seen_roles: set[str] = set()
    grant_and_rls: list[RustCompiledDdl] = []
    seen_grant_rls: set[str] = set()
    policies: list[RustCompiledDdl] = []
    seen_policies: set[str] = set()

    for role in roles:
        _append_unique(role_ddls, seen_roles, RustCompiledDdl.create_role(role.name))
        if current_user is not None:
            _append_unique(
                grant_and_rls,
                seen_grant_rls,
                RustCompiledDdl.grant_role(role.name, current_user),
            )
        for grant in role.grants:
            _expand_grant_ddls(role.name, grant, tables_by_schema, grant_and_rls, seen_grant_rls)

    _append_table_rls_ddls(
        tables,
        search_path=search_path,
        grant_and_rls=grant_and_rls,
        seen_grant_rls=seen_grant_rls,
        policies=policies,
        seen_policies=seen_policies,
    )
    return RbacBootstrapPlan(
        role_ddls=tuple(role_ddls),
        grant_and_rls_ddls=tuple(grant_and_rls),
        policy_ddls=tuple(policies),
    )


async def _exec_ddl_if_absent(rust_pool: RustPool, ddl: RustCompiledDdl) -> bool:
    try:
        await rust_pool.execute_ddl(ddl)
    except PostgresError as err:
        if err.sqlstate == _DUPLICATE_OBJECT_SQLSTATE:
            return False
        raise
    return True


async def _fetch_session_user(rust_pool: RustPool, *, search_path: str | None) -> str:
    stmt = select_expr(func("current_setting", "session_authorization"))
    rows, _ = await rust_pool.execute_compiled(compile_statement(stmt, search_path=search_path))
    row = rows[0]
    assert isinstance(row, tuple)
    return str(row[0])


async def bootstrap_rbac_and_rls(
    rust_pool: RustPool,
    tables: Sequence[AnyTable],
    roles: Sequence[Role],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> list[str]:
    """Idempotently bootstrap declared roles, grants, FORCE RLS, and policies."""
    current_user = await _fetch_session_user(rust_pool, search_path=search_path) if roles else None
    plan = plan_rbac_bootstrap_ddls(
        tables,
        roles,
        current_user=current_user,
        search_path=search_path,
    )
    executed: list[str] = []
    for ddl in plan.role_ddls:
        if await _exec_ddl_if_absent(rust_pool, ddl):
            executed.append(ddl.sql)
    async with _TxContext(
        rust_pool,
        search_path=search_path,
        pool_mode=pool_mode,
        isolation=None,
        read_only=False,
        deferrable=False,
        local_settings=None,
    ) as tx:
        await tx._rust.execute_pipeline(
            [ddl_as_query(ddl) for ddl in plan.grant_and_rls_ddls],
            commit=True,
        )
        tx._committed = True
    executed.extend(ddl.sql for ddl in plan.grant_and_rls_ddls)
    for ddl in plan.policy_ddls:
        if await _exec_ddl_if_absent(rust_pool, ddl):
            executed.append(ddl.sql)
    return executed
