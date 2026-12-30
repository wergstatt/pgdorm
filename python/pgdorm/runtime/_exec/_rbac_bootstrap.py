"""RBAC bootstrap planner for create_all (roles, grants, default privileges, RLS, policies)."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from pgdorm._compat import frozendict
from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.model import FrozenRegistry, Grant, Registry, Role, SchemaLintError, Table, TypeTable
from pgdorm.query import current_user, select_expr
from pgdorm.query._internal import CompiledDdl, compile_statement
from pgdorm.runtime._exec._compile_wire import (
    execute_standalone_compiled,
    execute_standalone_ddl,
)
from pgdorm.runtime._primitives import PoolEngine, PostgresError


@dataclass(frozen=True, kw_only=True, slots=True)
class RbacBootstrapPlan:
    role_ddls: tuple[CompiledDdl, ...]
    grant_and_rls_ddls: tuple[CompiledDdl, ...]
    policy_ddls: tuple[CompiledDdl, ...]


def _merge_role_entry(
    by_name: dict[str, tuple[Role, tuple[Grant, ...]]],
    role: Role,
    grants: tuple[Grant, ...],
) -> None:
    prev = by_name.get(role.name)
    if prev is None:
        by_name[role.name] = (role, grants)
        return
    prev_role, prev_grants = prev
    if prev_role != role:
        raise SchemaLintError(
            f"Conflicting pg.Role definitions for {role.name!r}: {prev_role!r} vs {role!r}"
        )
    if frozenset(prev_grants) != frozenset(grants):
        raise SchemaLintError(
            f"Conflicting grants for pg.Role {role.name!r}: {prev_grants!r} vs {grants!r}"
        )


def extract_registry_roles(targets: Sequence[object]) -> Mapping[Role, tuple[Grant, ...]]:
    """Collect and deduplicate Role -> Grant mappings from Registry/FrozenRegistry targets."""
    by_name: dict[str, tuple[Role, tuple[Grant, ...]]] = {}
    for item in targets:
        if not isinstance(item, (Registry, FrozenRegistry)):
            continue
        for role, grants in item.role_grants.items():
            _merge_role_entry(by_name, role, grants)
    return frozendict(by_name.values())


def needs_rbac_bootstrap(
    tables: Sequence[type[Table | TypeTable]],
    roles: Mapping[Role, Sequence[Grant]] | Sequence[Role],
) -> bool:
    """Return True if any roles or RLS/policies need to be bootstrapped during create_all."""
    if roles:
        return True
    return any(tbl.__pg_meta__.rls_enabled or tbl.__pg_meta__.resolved_policies for tbl in tables)


def is_role_exists_race(
    exc: object,
    *,
    role_sqls: set[str] | frozenset[str] | None = None,
) -> bool:
    """Return True if a PostgresError reflects a concurrent CREATE ROLE race."""
    if isinstance(exc, PostgresError) and exc.sqlstate == "23505":
        return (
            exc.constraint_name == "pg_authid_rolname_index"
            or "pg_authid_rolname_index" in exc.message
        )
    if isinstance(exc, PostgresError) and exc.sqlstate == "42710":
        if role_sqls is not None and exc.sql is not None:
            return exc.sql in role_sqls
        return "already exists" in exc.message.lower() and "role" in exc.message.lower()
    return False


def _append_unique(out: list[CompiledDdl], seen: set[str], ddl_obj: object) -> None:
    if isinstance(ddl_obj, CompiledDdl) and ddl_obj.sql not in seen:
        seen.add(ddl_obj.sql)
        out.append(ddl_obj)


def _priv_strs(privs: Sequence[Privilege]) -> tuple[str, ...]:
    return tuple(str(p) for p in privs)


def _plan_role_grants(
    role: Role,
    grants: Sequence[Grant],
    eligible_tables: Sequence[type[Table | TypeTable]],
    out: list[CompiledDdl],
    seen: set[str],
) -> None:
    eligible_pairs = {(t.__pg_meta__.schema, t.__pg_meta__.table) for t in eligible_tables}
    for grant in grants:
        schema = grant.schema_name or "public"
        privs = _priv_strs(grant.privileges)
        if grant.kind == "schema":
            _append_unique(out, seen, CompiledDdl.grant_schema(schema, role.name, ("USAGE",)))
            if grant.include_sequences:
                _append_unique(
                    out,
                    seen,
                    CompiledDdl.grant_schema_sequences(schema, role.name, ("USAGE", "SELECT")),
                )
        elif grant.kind == "table":
            if grant.table_name is not None and (schema, grant.table_name) in eligible_pairs:
                _append_unique(
                    out,
                    seen,
                    CompiledDdl.grant_table(
                        schema, grant.table_name, role.name, privs, columns=grant.columns
                    ),
                )
        elif grant.kind == "tables":
            _plan_schema_tables_grant(role.name, grant, eligible_tables, out, seen)
        elif grant.kind == "sequences":
            _append_unique(
                out,
                seen,
                CompiledDdl.grant_schema_sequences(schema, role.name, ("USAGE", "SELECT")),
            )


def _plan_schema_tables_grant(
    role_name: str,
    grant: Grant,
    eligible_tables: Sequence[type[Table | TypeTable]],
    out: list[CompiledDdl],
    seen: set[str],
) -> None:
    schema = grant.schema_name or "public"
    privs = _priv_strs(grant.privileges)
    if grant.include_schema:
        _append_unique(out, seen, CompiledDdl.grant_schema(schema, role_name, ("USAGE",)))
    for tbl in eligible_tables:
        meta = tbl.__pg_meta__
        if meta.schema == schema:
            _append_unique(
                out,
                seen,
                CompiledDdl.grant_table(schema, meta.table, role_name, privs),
            )
    if grant.include_sequences:
        _append_unique(
            out,
            seen,
            CompiledDdl.grant_schema_sequences(schema, role_name, ("USAGE", "SELECT")),
        )
    if grant.default_privileges:
        _append_unique(
            out,
            seen,
            CompiledDdl.alter_default_privileges(
                schema, role_name, str(DefaultPrivilegeObject.TABLES), privs
            ),
        )
        if grant.include_sequences:
            _append_unique(
                out,
                seen,
                CompiledDdl.alter_default_privileges(
                    schema,
                    role_name,
                    str(DefaultPrivilegeObject.SEQUENCES),
                    ("USAGE", "SELECT"),
                ),
            )


def plan_rbac_bootstrap_ddls(
    tables: Sequence[type[Table | TypeTable]],
    roles: Mapping[Role, Sequence[Grant]] | Sequence[Role],
    *,
    current_user: str | None = None,
) -> RbacBootstrapPlan:
    """Build deterministic RBAC & RLS DDL plan for create_all."""
    eligible = [
        t for t in tables if t.__pg_meta__.temp_mode is None and not t.__pg_meta__.read_only
    ]
    role_items: tuple[tuple[Role, Sequence[Grant]], ...] = (
        tuple(roles.items()) if isinstance(roles, Mapping) else tuple((r, ()) for r in roles)
    )
    role_ddls = tuple(CompiledDdl.create_role(r.name) for r, _ in role_items)
    grant_and_rls: list[CompiledDdl] = []
    seen: set[str] = set()
    for role, grants in role_items:
        if current_user is not None and role.name != current_user:
            _append_unique(grant_and_rls, seen, CompiledDdl.grant_role(role.name, current_user))
        _plan_role_grants(role, grants, eligible, grant_and_rls, seen)

    policy_ddls: list[CompiledDdl] = []
    for tbl in eligible:
        meta = tbl.__pg_meta__
        policies = meta.resolved_policies
        rls_on = bool(meta.rls_enabled or policies)
        if rls_on:
            _append_unique(
                grant_and_rls,
                seen,
                CompiledDdl.enable_rls(meta.schema, meta.table, force=False),
            )
            if meta.rls_forced:
                _append_unique(
                    grant_and_rls,
                    seen,
                    CompiledDdl.enable_rls(meta.schema, meta.table, force=True),
                )
        for pol in policies:
            policy_ddls.append(
                CompiledDdl.create_policy(
                    meta.schema,
                    meta.table,
                    pol.name,
                    cmd=str(pol.cmd),
                    permissive=pol.permissive,
                    roles=pol.roles,
                    using_sql=pol.using_sql,
                    with_check_sql=pol.with_check_sql,
                )
            )
    return RbacBootstrapPlan(
        role_ddls=role_ddls,
        grant_and_rls_ddls=tuple(grant_and_rls),
        policy_ddls=tuple(policy_ddls),
    )


async def _exec_ddl_if_absent(engine: PoolEngine, ddl: CompiledDdl) -> bool:
    """Execute a CREATE ROLE/POLICY DDL, returning False on duplicate object (42710/23505 race)."""
    attempt = 0
    while True:
        try:
            await execute_standalone_ddl(engine, ddl)
        except PostgresError as exc:
            if exc.sqlstate == "42710" or is_role_exists_race(exc, role_sqls={ddl.sql}):
                return False
            if (
                attempt < 3
                and exc.sqlstate == "XX000"
                and "tuple concurrently updated" in exc.message.lower()
            ):
                attempt += 1
                continue
            raise
        else:
            return True


async def ensure_roles_exist(engine: PoolEngine, role_ddls: Sequence[CompiledDdl]) -> list[str]:
    """Create any missing roles idempotently, tolerating concurrent CREATE ROLE races."""
    created: list[str] = []
    for ddl in role_ddls:
        if await _exec_ddl_if_absent(engine, ddl):
            created.append(ddl.sql)
    return created


def validate_policy_roles(tables: Sequence[type[Table | TypeTable]], roles: Iterable[Role]) -> None:
    """Reject policies targeting named roles not declared in the create_all Registry."""
    declared = {r.name for r in roles}
    for tbl in tables:
        for pol in tbl.__pg_meta__.resolved_policies:
            for rname in pol.roles:
                if rname.upper() != "PUBLIC" and rname not in declared:
                    raise SchemaLintError(
                        f"Policy '{pol.name}' on {tbl.__name__} targets undeclared role '{rname}'; "
                        "pass a pg.Registry(..., roles={...}) declaring it."
                    )


async def _fetch_current_user(engine: PoolEngine) -> str:
    cu_q = compile_statement(select_expr(current_user()), search_path=None)
    cu_res = await execute_standalone_compiled(engine, cu_q)
    row0 = cu_res.rows[0]
    return str(row0[0] if isinstance(row0, tuple) else row0)
