"""Typed RBAC, RLS policy, role, grant, and append-only trigger DDL emitters."""

from collections.abc import Sequence

from pgdorm.query._compile._ddl_validate import (
    qual_ident,
    quote_ident,
    raise_value_error,
)
from pgdorm.query._compile._sql_fmt import (
    Ident,
    QualIdent,
    Sql,
    format_ddl_drop,
    render_sql_template,
)

_VALID_POLICY_CMDS = frozenset({"ALL", "SELECT", "INSERT", "UPDATE", "DELETE"})
_VALID_PRIVILEGES = frozenset(
    {
        "USAGE",
        "CREATE",
        "SELECT",
        "INSERT",
        "UPDATE",
        "DELETE",
        "TRUNCATE",
        "REFERENCES",
        "TRIGGER",
        "ALL",
        "ALL PRIVILEGES",
    }
)


def sql_enable_rls(schema: str | None, table: str, *, force: bool = False) -> str:
    """Emit `ALTER TABLE ... ENABLE [FORCE] ROW LEVEL SECURITY`."""
    target = qual_ident(schema, table)
    if force:
        return f"ALTER TABLE {target}\n  FORCE ROW LEVEL SECURITY"
    return f"ALTER TABLE {target}\n  ENABLE ROW LEVEL SECURITY"


def sql_disable_rls(schema: str | None, table: str, *, no_force: bool = False) -> str:
    """Emit `ALTER TABLE ... DISABLE / NO FORCE ROW LEVEL SECURITY`."""
    target = qual_ident(schema, table)
    if no_force:
        return f"ALTER TABLE {target}\n  NO FORCE ROW LEVEL SECURITY"
    return f"ALTER TABLE {target}\n  DISABLE ROW LEVEL SECURITY"


def sql_create_policy(
    schema: str | None,
    table: str,
    name: str,
    *,
    cmd: str = "ALL",
    roles: Sequence[str] = (),
    using_sql: str | None = None,
    with_check_sql: str | None = None,
    permissive: bool = True,
) -> str:
    """Emit `CREATE POLICY ... ON ...`."""
    cmd_upper = cmd.strip().upper()
    if cmd_upper not in _VALID_POLICY_CMDS:
        raise_value_error(f"Invalid policy command: {cmd!r}")
    target = qual_ident(schema, table)
    parts = [f"CREATE POLICY {quote_ident(name)} ON {target}"]
    if not permissive:
        parts.append("AS RESTRICTIVE")
    parts.append(f"FOR {cmd_upper}")
    if roles:
        role_list = ", ".join("PUBLIC" if r.upper() == "PUBLIC" else quote_ident(r) for r in roles)
        parts.append(f"TO {role_list}")
    if using_sql is not None:
        parts.append(f"USING ({using_sql})")
    if with_check_sql is not None:
        parts.append(f"WITH CHECK ({with_check_sql})")
    return " ".join(parts)


def sql_drop_policy(
    schema: str | None,
    table: str,
    name: str,
    *,
    if_exists: bool = True,
) -> str:
    """Emit `DROP POLICY [IF EXISTS] ... ON ...`."""
    return format_ddl_drop(
        "POLICY", f"{quote_ident(name)} ON {qual_ident(schema, table)}", if_exists=if_exists
    )


def sql_create_role(
    name: str,
    *,
    login: bool = False,
    inherit: bool = True,
    bypassrls: bool = False,
    in_roles: Sequence[str] = (),
) -> str:
    """Emit `CREATE ROLE <ident> ...` DDL."""
    if name.strip().upper() == "PUBLIC":
        raise_value_error("cannot create pseudo-role PUBLIC")
    opts = ["LOGIN" if login else "NOLOGIN"]
    if not inherit:
        opts.append("NOINHERIT")
    opts.append("BYPASSRLS" if bypassrls else "NOBYPASSRLS")
    if in_roles:
        joined = ", ".join(quote_ident(r) for r in in_roles)
        opts.append(f"IN ROLE {joined}")
    return f"CREATE ROLE {quote_ident(name)} {' '.join(opts)}"


def sql_drop_role(name: str, *, if_exists: bool = True) -> str:
    """Emit `DROP ROLE [IF EXISTS] ...`."""
    return format_ddl_drop("ROLE", quote_ident(name), if_exists=if_exists)


def _validate_privileges(privileges: Sequence[str]) -> str:
    if not privileges:
        raise_value_error("At least one privilege is required")
    out: list[str] = []
    for p in privileges:
        u = p.strip().upper()
        if u not in _VALID_PRIVILEGES:
            raise_value_error(f"Invalid PostgreSQL privilege: {p!r}")
        out.append(u)
    return ", ".join(out)


_SCHEMA_PRIVILEGES = frozenset({"USAGE", "CREATE", "ALL", "ALL PRIVILEGES"})
_SEQUENCE_PRIVILEGES = frozenset({"USAGE", "SELECT", "UPDATE", "ALL", "ALL PRIVILEGES"})
_COL_PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "REFERENCES"})


def _format_column_privileges(privileges: Sequence[str], kind: str, columns: Sequence[str]) -> str:
    if kind != "TABLE":
        raise_value_error(f"column-level privileges are only valid on TABLE, got {kind!r}")
    cols_s = ", ".join(quote_ident(c) for c in columns)
    col_privs: list[str] = []
    for p in privileges:
        u = p.strip().upper()
        if u not in _COL_PRIVILEGES:
            raise_value_error(f"invalid column privilege: {p!r}")
        col_privs.append(f"{u} ({cols_s})")
    return ", ".join(col_privs)


def _check_kind_privileges(privileges: Sequence[str], kind: str) -> None:
    allowed = (
        _SCHEMA_PRIVILEGES
        if kind == "SCHEMA"
        else _SEQUENCE_PRIVILEGES
        if kind == "ALL SEQUENCES IN SCHEMA"
        else None
    )
    if allowed is None:
        return
    label = "schema" if kind == "SCHEMA" else "sequences"
    for p in privileges:
        if p.strip().upper() not in allowed:
            raise_value_error(f"invalid {label} privilege: {p!r}")


def sql_grant(
    privileges: Sequence[str],
    target_kind: str,
    target_sql: str,
    role: str,
    *,
    revoke: bool = False,
    columns: Sequence[str] = (),
) -> str:
    """Emit `GRANT ... ON <kind> <target> TO <role>` or `REVOKE ... FROM <role>`."""
    kind = target_kind.strip().upper()
    if not privileges:
        raise_value_error(f"{kind.lower()} privilege list must not be empty")
    privs = _validate_privileges(privileges)
    if columns:
        privs = _format_column_privileges(privileges, kind, columns)
    else:
        _check_kind_privileges(privileges, kind)
    role_sql = "PUBLIC" if role.upper() == "PUBLIC" else quote_ident(role)
    if revoke:
        return f"REVOKE {privs} ON {kind} {target_sql} FROM {role_sql}"
    return f"GRANT {privs} ON {kind} {target_sql} TO {role_sql}"


def sql_alter_default_privileges(
    schema: str,
    privileges: Sequence[str],
    object_kind: str,
    role: str,
    *,
    for_role: str | None = None,
    revoke: bool = False,
) -> str:
    """Emit `ALTER DEFAULT PRIVILEGES [FOR ROLE ...] IN SCHEMA ... GRANT|REVOKE ...`."""
    obj = object_kind.strip().upper()
    if obj not in ("TABLES", "SEQUENCES"):
        raise_value_error(f"invalid ALTER DEFAULT PRIVILEGES object_kind: {object_kind!r}")
    privs = _validate_privileges(privileges)
    if obj == "SEQUENCES":
        for p in privileges:
            if p.strip().upper() not in _SEQUENCE_PRIVILEGES:
                raise_value_error(f"invalid sequences privilege: {p!r}")
    role_sql = "PUBLIC" if role.upper() == "PUBLIC" else quote_ident(role)
    prefix = (
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {quote_ident(for_role)} "
        if for_role
        else ("ALTER DEFAULT PRIVILEGES ")
    )
    if revoke:
        return f"{prefix}IN SCHEMA {quote_ident(schema)} REVOKE {privs} ON {obj} FROM {role_sql}"
    return f"{prefix}IN SCHEMA {quote_ident(schema)} GRANT {privs} ON {obj} TO {role_sql}"


def sql_append_only_function(
    schema: str,
    *,
    function_name: str = "_pgdorm_forbid_mutation",
    message: str | None = None,
) -> str:
    """Emit the append-only trigger function in `schema`."""
    if message is not None:
        escaped = message.replace("'", "''")
        body = f"BEGIN\n  RAISE EXCEPTION '{escaped}';\nEND;"
    else:
        body = (
            "BEGIN\n"
            "  RAISE EXCEPTION 'table % is append-only (operation % forbidden)', "
            "TG_TABLE_NAME, TG_OP\n"
            "    USING ERRCODE = '55000';\n"
            "END;"
        )
    tag = "$pgdorm$"
    suffix = 1
    while tag in body:
        tag = f"$pgdorm_{suffix}$"
        suffix += 1
    return render_sql_template(
        t"CREATE OR REPLACE FUNCTION {QualIdent(schema, function_name)}()\n"
        t"RETURNS trigger\n"
        t"LANGUAGE plpgsql\n"
        t"SET search_path = ''\n"
        t"AS {Sql(tag)}\n"
        t"{Sql(body)}\n"
        t"{Sql(tag)}"
    )


def sql_append_only_trigger(
    schema: str,
    table: str,
    *,
    trigger_name: str | None = None,
    function_name: str = "_pgdorm_forbid_mutation",
) -> str:
    """Emit the BEFORE UPDATE OR DELETE trigger enforcing `append_only=True`."""
    trg = trigger_name or f"trg__append_only__{table}"
    return render_sql_template(
        t"CREATE OR REPLACE TRIGGER {Ident(trg)}\n"
        t"  BEFORE UPDATE OR DELETE ON {QualIdent(schema, table)}\n"
        t"  FOR EACH ROW EXECUTE FUNCTION {QualIdent(schema, function_name)}()"
    )


def sql_drop_append_only_trigger(
    schema: str,
    table: str,
    *,
    trigger_name: str | None = None,
    if_exists: bool = True,
) -> str:
    """Emit `DROP TRIGGER [IF EXISTS] ... ON ...`."""
    trg = quote_ident(trigger_name or f"trg__append_only__{table}")
    return format_ddl_drop("TRIGGER", f"{trg} ON {qual_ident(schema, table)}", if_exists=if_exists)


def sql_drop_function(schema: str, name: str, *, if_exists: bool = True) -> str:
    """Emit `DROP FUNCTION [IF EXISTS] schema.name()`."""
    return format_ddl_drop("FUNCTION", f"{qual_ident(schema, name)}()", if_exists=if_exists)
