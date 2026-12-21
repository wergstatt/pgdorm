"""Declarative RBAC and RLS bootstrap for `Pool.create_all(...)`."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never

from pgdorm._pgdorm import PostgresError, RustCompiledDdl, RustCompiledQuery, RustPool
from pgdorm.model import (
    AnyTable,
    FrozenRegistry,
    Grant,
    Registry,
    RegistryItem,
    Role,
    SchemaLintError,
)
from pgdorm.query import func, select, select_expr
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._primitives import PgClass, PgNamespace, PgPolicy, PgRoles

_DUPLICATE_OBJECT_SQLSTATE = "42710"
_UNIQUE_VIOLATION_SQLSTATE = "23505"
_PG_AUTHID_ROLNAME_INDEX = "pg_authid_rolname_index"
_DEFAULT_SEQUENCE_PRIVS: tuple[str, ...] = ("USAGE", "SELECT")


def is_role_exists_race(
    err: PostgresError,
    *,
    role_sqls: Collection[str] | None = None,
) -> bool:
    """Return True when PG reports a concurrent `CREATE ROLE` race (`42710` or `23505`)."""
    if err.sqlstate == _UNIQUE_VIOLATION_SQLSTATE:
        return (
            err.constraint_name == _PG_AUTHID_ROLNAME_INDEX
            or _PG_AUTHID_ROLNAME_INDEX in err.message
        )
    if err.sqlstate == _DUPLICATE_OBJECT_SQLSTATE:
        if role_sqls is None:
            return True
        return err.sql in role_sqls if err.sql else "role" in err.message.lower()
    return False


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
        if is_role_exists_race(err):
            return False
        raise
    return True


async def ensure_roles_exist(
    rust_pool: RustPool,
    role_ddls: Sequence[RustCompiledDdl],
) -> list[str]:
    """Execute each `CREATE ROLE` DDL idempotently, returning SQL for newly created roles."""
    created: list[str] = []
    for ddl in role_ddls:
        if await _exec_ddl_if_absent(rust_pool, ddl):
            created.append(ddl.sql)
    return created


async def _fetch_rbac_existing_state(
    rust_pool: RustPool,
    tables: Sequence[AnyTable],
    roles: Sequence[Role],
    *,
    search_path: str | None,
) -> tuple[str | None, frozenset[str], frozenset[tuple[str, str, str]]]:
    role_names = [role.name for role in roles]
    policy_schemas = list(
        dict.fromkeys(
            tbl.__pg_schema__ or search_path or "public"
            for tbl in tables
            if tbl.__pg_temp_mode__ is None
            and not tbl.__pg_read_only__
            and tbl.__pg_resolved_policies__
        )
    )
    queries: list[RustCompiledQuery] = []
    idx_user: int | None = None
    idx_roles: int | None = None
    idx_policies: int | None = None
    if role_names:
        idx_user = len(queries)
        queries.append(
            compile_statement(
                select_expr(func("current_setting", "session_authorization")),
                search_path=search_path,
            )
        )
        idx_roles = len(queries)
        queries.append(
            compile_statement(
                select(PgRoles).columns(PgRoles.rolname).where(PgRoles.rolname.in_any(role_names)),
                search_path=search_path,
            )
        )
    if policy_schemas:
        idx_policies = len(queries)
        queries.append(
            compile_statement(
                select(PgPolicy)
                .join(PgClass, on=PgPolicy.polrelid == PgClass.oid)
                .join(PgNamespace, on=PgClass.relnamespace == PgNamespace.oid)
                .columns(PgNamespace.nspname, PgClass.relname, PgPolicy.polname)
                .where(PgNamespace.nspname.in_any(policy_schemas)),
                search_path=search_path,
            )
        )
    if not queries:
        return None, frozenset(), frozenset()
    results = await rust_pool.execute_pipeline(queries)
    current_user: str | None = None
    if idx_user is not None:
        user_row = results[idx_user][0][0]
        assert isinstance(user_row, tuple)
        current_user = str(user_row[0])
    existing_roles: frozenset[str] = frozenset()
    if idx_roles is not None:
        existing_roles = frozenset(
            str(row[0]) for row in results[idx_roles][0] if isinstance(row, tuple)
        )
    existing_policies: frozenset[tuple[str, str, str]] = frozenset()
    if idx_policies is not None:
        existing_policies = frozenset(
            (str(row[0]), str(row[1]), str(row[2]))
            for row in results[idx_policies][0]
            if isinstance(row, tuple)
        )
    return current_user, existing_roles, existing_policies


def _split_missing_roles_and_policies(
    tables: Sequence[AnyTable],
    roles: Sequence[Role],
    *,
    current_user: str | None,
    existing_roles: frozenset[str],
    existing_policies: frozenset[tuple[str, str, str]],
    search_path: str | None,
) -> tuple[tuple[RustCompiledDdl, ...], tuple[RustCompiledDdl, ...]]:
    missing_roles = [role for role in roles if role.name not in existing_roles]
    plan = plan_rbac_bootstrap_ddls(
        tables,
        roles,
        current_user=current_user,
        search_path=search_path,
    )
    missing_role_sqls = {RustCompiledDdl.create_role(role.name).sql for role in missing_roles}
    policy_ddls: list[RustCompiledDdl] = []
    seen_policies: set[str] = set()
    for tbl in tables:
        if tbl.__pg_temp_mode__ is not None or tbl.__pg_read_only__:
            continue
        schema = tbl.__pg_schema__ or search_path or "public"
        for pol in tbl.__pg_resolved_policies__:
            if (schema, tbl.__pg_table__, pol.name) in existing_policies:
                continue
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
            _append_unique(policy_ddls, seen_policies, RustCompiledDdl.create_policy(spec))
    role_ddls = tuple(ddl for ddl in plan.role_ddls if ddl.sql in missing_role_sqls)
    other_ddls = (*plan.grant_and_rls_ddls, *policy_ddls)
    return role_ddls, other_ddls


async def prepare_rbac_bootstrap_plan(
    rust_pool: RustPool,
    tables: Sequence[AnyTable],
    roles: Sequence[Role],
    *,
    search_path: str | None = None,
) -> tuple[tuple[RustCompiledDdl, ...], tuple[RustCompiledDdl, ...]]:
    """Fetch existing roles/policies in <= 1 RTT and return `(role_ddls, grant_rls_policy_ddls)`."""
    current_user, existing_roles, existing_policies = await _fetch_rbac_existing_state(
        rust_pool,
        tables,
        roles,
        search_path=search_path,
    )
    return _split_missing_roles_and_policies(
        tables,
        roles,
        current_user=current_user,
        existing_roles=existing_roles,
        existing_policies=existing_policies,
        search_path=search_path,
    )


async def prepare_rbac_bootstrap_ddls(
    rust_pool: RustPool,
    tables: Sequence[AnyTable],
    roles: Sequence[Role],
    *,
    search_path: str | None = None,
) -> tuple[RustCompiledDdl, ...]:
    """Fetch existing roles/policies in at most 1 RTT and return missing RBAC/RLS DDLs."""
    role_ddls, other_ddls = await prepare_rbac_bootstrap_plan(
        rust_pool,
        tables,
        roles,
        search_path=search_path,
    )
    return (*role_ddls, *other_ddls)
