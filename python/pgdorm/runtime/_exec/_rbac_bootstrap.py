"""RBAC bootstrap planner for create_all (roles, grants, default privileges, RLS, policies)."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.enums import DefaultPrivilegeObject, Privilege
from pgdorm.model import FrozenRegistry, Registry, Role, SchemaLintError, Table, TypeTable
from pgdorm.query import current_user, select_expr
from pgdorm.query._internal import CompiledDdl, compile_statement
from pgdorm.runtime._exec._compile_wire import (
    execute_standalone_compiled,
    execute_standalone_ddl,
)
from pgdorm.runtime._primitives import PoolEngine, WireStmt, decode_data_row


@dataclass(frozen=True, kw_only=True, slots=True)
class _PolicyDdlSpec:
    schema: str | None
    table: str
    name: str
    using_sql: str | None = None
    with_check_sql: str | None = None
    cmd: str = "ALL"
    permissive: bool = True
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class RbacBootstrapPlan:
    role_ddls: tuple[CompiledDdl, ...]
    grant_and_rls_ddls: tuple[CompiledDdl, ...]
    policy_ddls: tuple[CompiledDdl, ...]


def extract_registry_roles(targets: Sequence[object]) -> tuple[Role, ...]:
    """Collect and deduplicate Role definitions from Registry/FrozenRegistry targets."""
    by_name: dict[str, Role] = {}
    for item in targets:
        if not isinstance(item, (Registry, FrozenRegistry)):
            continue
        for role in getattr(item, "roles", ()):
            prev = by_name.get(role.name)
            if prev is None:
                by_name[role.name] = role
            elif prev != role:
                raise SchemaLintError(
                    f"Conflicting pg.Role definitions for {role.name!r}: {prev!r} vs {role!r}"
                )
    return tuple(by_name.values())


def needs_rbac_bootstrap(tables: Sequence[type[Table | TypeTable]], roles: Sequence[Role]) -> bool:
    """Return True if any roles or RLS/policies need to be bootstrapped during create_all."""
    if roles:
        return True
    return any(
        getattr(tbl, "__pg_rls_enabled__", False) or getattr(tbl, "__pg_resolved_policies__", ())
        for tbl in tables
    )


def is_role_exists_race(
    exc: object,
    *,
    role_sqls: set[str] | frozenset[str] | None = None,
) -> bool:
    """Return True if a PostgresError reflects a concurrent CREATE ROLE race."""
    sqlstate = getattr(exc, "sqlstate", "")
    message = str(getattr(exc, "message", ""))
    if sqlstate == "23505":
        cname = getattr(exc, "constraint_name", None)
        return cname == "pg_authid_rolname_index" or "pg_authid_rolname_index" in message
    if sqlstate == "42710":
        sql = getattr(exc, "sql", None)
        if role_sqls is not None and sql is not None:
            return sql in role_sqls
        return "already exists" in message.lower() and "role" in message.lower()
    return False


def _append_unique(out: list[CompiledDdl], seen: set[str], ddl_obj: object) -> None:
    if isinstance(ddl_obj, CompiledDdl) and ddl_obj.sql not in seen:
        seen.add(ddl_obj.sql)
        out.append(ddl_obj)


def _priv_strs(privs: Sequence[Privilege]) -> tuple[str, ...]:
    return tuple(str(p) for p in privs)


def _plan_role_grants(
    role: Role,
    eligible_tables: Sequence[type[Table | TypeTable]],
    out: list[CompiledDdl],
    seen: set[str],
) -> None:
    eligible_pairs = {(t.__pg_schema__, t.__pg_table__) for t in eligible_tables}
    for grant in getattr(role, "grants", ()):
        kind = str(getattr(grant, "kind", ""))
        schema: str = getattr(grant, "schema_name", None) or "public"
        privs = _priv_strs(getattr(grant, "privileges", ()))
        if kind == "schema":
            _append_unique(out, seen, CompiledDdl.grant_schema(schema, role.name, ("USAGE",)))
            if getattr(grant, "include_sequences", False):
                _append_unique(
                    out,
                    seen,
                    CompiledDdl.grant_schema_sequences(schema, role.name, ("USAGE", "SELECT")),
                )
        elif kind == "table":
            tname: str | None = getattr(grant, "table_name", None)
            if tname is not None and (schema, tname) in eligible_pairs:
                _append_unique(
                    out,
                    seen,
                    CompiledDdl.grant_table(schema, tname, role.name, privs),
                )
        elif kind == "tables":
            _plan_schema_tables_grant(role.name, grant, eligible_tables, out, seen)
        elif kind == "sequences":
            _append_unique(
                out,
                seen,
                CompiledDdl.grant_schema_sequences(schema, role.name, ("USAGE", "SELECT")),
            )


def _plan_schema_tables_grant(
    role_name: str,
    grant: object,
    eligible_tables: Sequence[type[Table | TypeTable]],
    out: list[CompiledDdl],
    seen: set[str],
) -> None:
    schema: str = getattr(grant, "schema_name", None) or "public"
    privs = _priv_strs(getattr(grant, "privileges", ()))
    if getattr(grant, "include_schema", False):
        _append_unique(out, seen, CompiledDdl.grant_schema(schema, role_name, ("USAGE",)))
    for tbl in eligible_tables:
        if tbl.__pg_schema__ == schema:
            _append_unique(
                out,
                seen,
                CompiledDdl.grant_table(schema, tbl.__pg_table__, role_name, privs),
            )
    if getattr(grant, "include_sequences", False):
        _append_unique(
            out,
            seen,
            CompiledDdl.grant_schema_sequences(schema, role_name, ("USAGE", "SELECT")),
        )
    if getattr(grant, "default_privileges", False):
        _append_unique(
            out,
            seen,
            CompiledDdl.alter_default_privileges(
                schema, role_name, str(DefaultPrivilegeObject.TABLES), privs
            ),
        )
        if getattr(grant, "include_sequences", False):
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
    roles: Sequence[Role],
    *,
    current_user: str | None = None,
) -> RbacBootstrapPlan:
    """Build deterministic RBAC & RLS DDL plan for create_all."""
    eligible = [
        t
        for t in tables
        if getattr(t, "__pg_temp_mode__", None) is None
        and not getattr(t, "__pg_read_only__", False)
    ]
    role_ddls = tuple(CompiledDdl.create_role(r.name) for r in roles)
    grant_and_rls: list[CompiledDdl] = []
    seen: set[str] = set()
    for role in roles:
        if current_user is not None and role.name != current_user:
            _append_unique(grant_and_rls, seen, CompiledDdl.grant_role(role.name, current_user))
        _plan_role_grants(role, eligible, grant_and_rls, seen)

    policy_ddls: list[CompiledDdl] = []
    for tbl in eligible:
        policies = getattr(tbl, "__pg_resolved_policies__", ())
        rls_on = bool(getattr(tbl, "__pg_rls_enabled__", False) or policies)
        force_rls = bool(getattr(tbl, "__pg_rls_forced__", False))
        if rls_on:
            _append_unique(
                grant_and_rls,
                seen,
                CompiledDdl.enable_rls(tbl.__pg_schema__, tbl.__pg_table__, force=False),
            )
            if force_rls:
                _append_unique(
                    grant_and_rls,
                    seen,
                    CompiledDdl.enable_rls(tbl.__pg_schema__, tbl.__pg_table__, force=True),
                )
        for pol in policies:
            policy_ddls.append(
                CompiledDdl.create_policy(
                    tbl.__pg_schema__,
                    tbl.__pg_table__,
                    pol.name,
                    cmd=str(pol.cmd),
                    permissive=bool(pol.permissive),
                    roles=tuple(pol.roles),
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
    try:
        await execute_standalone_ddl(engine, ddl)
    except Exception as exc:
        if getattr(exc, "sqlstate", None) == "42710" or is_role_exists_race(
            exc, role_sqls={ddl.sql}
        ):
            return False
        raise
    return True


async def ensure_roles_exist(engine: PoolEngine, role_ddls: Sequence[CompiledDdl]) -> list[str]:
    """Create any missing roles idempotently, tolerating concurrent CREATE ROLE races."""
    created: list[str] = []
    for ddl in role_ddls:
        if await _exec_ddl_if_absent(engine, ddl):
            created.append(ddl.sql)
    return created


def validate_policy_roles(tables: Sequence[type[Table | TypeTable]], roles: Sequence[Role]) -> None:
    """Reject policies targeting named roles not declared in the create_all Registry."""
    declared = {r.name for r in roles}
    for tbl in tables:
        for pol in getattr(tbl, "__pg_resolved_policies__", ()):
            for rname in getattr(pol, "roles", ()):
                if rname.upper() != "PUBLIC" and rname not in declared:
                    raise SchemaLintError(
                        f"Policy '{pol.name}' on {tbl.__name__} targets undeclared role '{rname}'; "
                        "pass a pg.Registry(..., roles=(...)) declaring it."
                    )


async def _fetch_current_user(engine: PoolEngine) -> str:
    cu_q = compile_statement(select_expr(current_user()), search_path=None)
    cu_res = await execute_standalone_compiled(engine, cu_q)
    return str(
        decode_data_row(
            cu_res.raw_rows[0],
            tuple(c.type_oid for c in cu_res.columns),
            tuple(c.format_code for c in cu_res.columns),
        )[0]
    )


async def _fetch_existing_policies(engine: PoolEngine) -> set[tuple[str, str, str]]:
    stmt = WireStmt(
        sql="SELECT schemaname, tablename, policyname FROM pg_catalog.pg_policies",
        result_binary=False,
        cacheable=True,
        silent=True,
    )
    conn = await engine.acquire()
    try:
        res = (await conn.execute_batch([stmt]))[0]
    finally:
        engine.release(conn)
    col_oids = tuple(c.type_oid for c in res.columns)
    col_fmts = tuple(c.format_code for c in res.columns)
    out: set[tuple[str, str, str]] = set()
    for raw in res.raw_rows:
        row = decode_data_row(raw, col_oids, col_fmts)
        out.add((str(row[0]), str(row[1]), str(row[2])))
    return out


async def prepare_rbac_bootstrap_ddls(
    engine: PoolEngine,
    tables: Sequence[type[Table]],
    roles: Sequence[Role],
) -> tuple[CompiledDdl, ...]:
    """Plan full RBAC/RLS DDL tuple against live current_user, skipping existing policies."""
    eligible = [
        t
        for t in tables
        if getattr(t, "__pg_temp_mode__", None) is None
        and not getattr(t, "__pg_read_only__", False)
    ]
    if not needs_rbac_bootstrap(eligible, roles):
        return ()
    cu = await _fetch_current_user(engine)
    plan = plan_rbac_bootstrap_ddls(eligible, roles, current_user=cu)
    existing = await _fetch_existing_policies(engine) if plan.policy_ddls else set()
    filtered_policies: list[CompiledDdl] = []
    pol_idx = 0
    for tbl in eligible:
        for pol in getattr(tbl, "__pg_resolved_policies__", ()):
            ddl = plan.policy_ddls[pol_idx]
            pol_idx += 1
            if (tbl.__pg_schema__, tbl.__pg_table__, pol.name) not in existing:
                filtered_policies.append(ddl)
    return (*plan.role_ddls, *plan.grant_and_rls_ddls, *filtered_policies)
