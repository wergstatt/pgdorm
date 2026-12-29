"""Typed RBAC, RLS policy, role, grant, and append-only trigger DDL emitters."""

from collections.abc import Sequence
from typing import Self

from pgdorm.query._clauses import (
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

type _S = str | None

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
_SCHEMA_PRIVILEGES = frozenset({"USAGE", "CREATE", "ALL", "ALL PRIVILEGES"})
_SEQUENCE_PRIVILEGES = frozenset({"USAGE", "SELECT", "UPDATE", "ALL", "ALL PRIVILEGES"})
_COL_PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "REFERENCES"})

APPEND_ONLY_FUNCTION_NAME: str = "_pgdorm_forbid_mutation"
APPEND_ONLY_FUNCTION_BODY: str = (
    "BEGIN\n"
    "  RAISE EXCEPTION 'table % is append-only (operation % forbidden)', "
    "TG_TABLE_NAME, TG_OP\n"
    "    USING ERRCODE = '55000';\n"
    "END;"
)


def append_only_row_trigger_name(table: str) -> str:
    """Return canonical row-level BEFORE UPDATE OR DELETE trigger name for `table`."""
    return f"trg__append_only__{table}"


def append_only_truncate_trigger_name(table: str) -> str:
    """Return canonical statement-level BEFORE TRUNCATE trigger name for `table`."""
    return f"trg__append_only_truncate__{table}"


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


class RbacDdlMixin:
    """Mixin supplying RLS, policy, role, grant/revoke, and append-only trigger DDL methods."""

    __slots__ = ()

    def __init__(self, *, sql: str) -> None:
        raise NotImplementedError

    @classmethod
    def enable_rls(cls, schema: _S, table: str, *, force: bool = False) -> Self:
        kw = "FORCE" if force else "ENABLE"
        return cls(sql=f"ALTER TABLE {qual_ident(schema, table)}\n  {kw} ROW LEVEL SECURITY")

    @classmethod
    def disable_rls(cls, schema: _S, table: str, *, no_force: bool = False) -> Self:
        kw = "NO FORCE" if no_force else "DISABLE"
        return cls(sql=f"ALTER TABLE {qual_ident(schema, table)}\n  {kw} ROW LEVEL SECURITY")

    @classmethod
    def create_policy(
        cls,
        schema: _S,
        table: str,
        name: str,
        *,
        cmd: str = "ALL",
        roles: Sequence[str] = (),
        using_sql: _S = None,
        with_check_sql: _S = None,
        permissive: bool = True,
    ) -> Self:
        cmd_upper = cmd.strip().upper()
        if cmd_upper not in _VALID_POLICY_CMDS:
            raise_value_error(f"Invalid policy command: {cmd!r}")
        parts = [f"CREATE POLICY {quote_ident(name)} ON {qual_ident(schema, table)}"]
        if not permissive:
            parts.append("AS RESTRICTIVE")
        parts.append(f"FOR {cmd_upper}")
        if roles:
            role_list = ", ".join(
                "PUBLIC" if r.upper() == "PUBLIC" else quote_ident(r) for r in roles
            )
            parts.append(f"TO {role_list}")
        if using_sql is not None:
            parts.append(f"USING ({using_sql})")
        if with_check_sql is not None:
            parts.append(f"WITH CHECK ({with_check_sql})")
        return cls(sql=" ".join(parts))

    @classmethod
    def drop_policy(cls, schema: _S, table: str, name: str, *, if_exists: bool = True) -> Self:
        return cls(
            sql=format_ddl_drop(
                "POLICY",
                f"{quote_ident(name)} ON {qual_ident(schema, table)}",
                if_exists=if_exists,
            )
        )

    @classmethod
    def create_role(
        cls,
        name: str,
        *,
        login: bool = False,
        inherit: bool = True,
        bypassrls: bool = False,
        in_roles: Sequence[str] = (),
    ) -> Self:
        if name.strip().upper() == "PUBLIC":
            raise_value_error("cannot create pseudo-role PUBLIC")
        opts = ["LOGIN" if login else "NOLOGIN"]
        if not inherit:
            opts.append("NOINHERIT")
        opts.append("BYPASSRLS" if bypassrls else "NOBYPASSRLS")
        if in_roles:
            joined = ", ".join(quote_ident(r) for r in in_roles)
            opts.append(f"IN ROLE {joined}")
        return cls(sql=f"CREATE ROLE {quote_ident(name)} {' '.join(opts)}")

    @classmethod
    def drop_role(cls, name: str, *, if_exists: bool = True) -> Self:
        return cls(sql=format_ddl_drop("ROLE", quote_ident(name), if_exists=if_exists))

    @classmethod
    def grant(
        cls,
        privileges: Sequence[str],
        target_kind: str,
        target_sql: str,
        role: str,
        *,
        revoke: bool = False,
        columns: Sequence[str] = (),
    ) -> Self:
        return cls(
            sql=sql_grant(privileges, target_kind, target_sql, role, revoke=revoke, columns=columns)
        )

    @classmethod
    def grant_role(cls, role: str, member: str) -> Self:
        return cls(sql=f"GRANT {quote_ident(role)} TO {quote_ident(member)}")

    @classmethod
    def revoke_role(cls, role: str, member: str) -> Self:
        return cls(sql=f"REVOKE {quote_ident(role)} FROM {quote_ident(member)}")

    @classmethod
    def grant_schema(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls(sql=sql_grant(privileges, "SCHEMA", quote_ident(schema), role, revoke=False))

    @classmethod
    def revoke_schema(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls(sql=sql_grant(privileges, "SCHEMA", quote_ident(schema), role, revoke=True))

    @classmethod
    def grant_table(
        cls,
        schema: _S,
        table: str,
        role: str,
        privileges: Sequence[str],
        *,
        columns: Sequence[str] = (),
    ) -> Self:
        return cls(
            sql=sql_grant(
                privileges, "TABLE", qual_ident(schema, table), role, revoke=False, columns=columns
            )
        )

    @classmethod
    def revoke_table(
        cls,
        schema: _S,
        table: str,
        role: str,
        privileges: Sequence[str],
        *,
        columns: Sequence[str] = (),
    ) -> Self:
        return cls(
            sql=sql_grant(
                privileges, "TABLE", qual_ident(schema, table), role, revoke=True, columns=columns
            )
        )

    @classmethod
    def grant_schema_sequences(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls(
            sql=sql_grant(
                privileges, "ALL SEQUENCES IN SCHEMA", quote_ident(schema), role, revoke=False
            )
        )

    @classmethod
    def revoke_schema_sequences(cls, schema: str, role: str, privileges: Sequence[str]) -> Self:
        return cls(
            sql=sql_grant(
                privileges, "ALL SEQUENCES IN SCHEMA", quote_ident(schema), role, revoke=True
            )
        )

    @classmethod
    def alter_default_privileges(
        cls,
        schema: str,
        role: str,
        object_kind: str,
        privileges: Sequence[str],
        *,
        for_role: _S = None,
        revoke: bool = False,
    ) -> Self:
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
            else "ALTER DEFAULT PRIVILEGES "
        )
        action = (
            f"REVOKE {privs} ON {obj} FROM {role_sql}"
            if revoke
            else (f"GRANT {privs} ON {obj} TO {role_sql}")
        )
        return cls(sql=f"{prefix}IN SCHEMA {quote_ident(schema)} {action}")

    @classmethod
    def create_append_only_function(
        cls,
        schema: str,
        *,
        function_name: str = APPEND_ONLY_FUNCTION_NAME,
        message: _S = None,
    ) -> Self:
        if message is not None:
            escaped = message.replace("'", "''")
            body = f"BEGIN\n  RAISE EXCEPTION '{escaped}';\nEND;"
        else:
            body = APPEND_ONLY_FUNCTION_BODY
        tag = "$pgdorm$"
        suffix = 1
        while tag in body:
            tag = f"$pgdorm_{suffix}$"
            suffix += 1
        sql = render_sql_template(
            t"CREATE OR REPLACE FUNCTION {QualIdent(schema, function_name)}()\n"
            t"RETURNS trigger\n"
            t"LANGUAGE plpgsql\n"
            t"SET search_path = ''\n"
            t"AS {Sql(tag)}\n"
            t"{Sql(body)}\n"
            t"{Sql(tag)}"
        )
        return cls(sql=sql)

    @classmethod
    def create_append_only_trigger(
        cls,
        schema: str,
        table: str,
        *,
        trigger_name: _S = None,
        function_name: str = APPEND_ONLY_FUNCTION_NAME,
    ) -> Self:
        trg = trigger_name or append_only_row_trigger_name(table)
        sql = render_sql_template(
            t"CREATE OR REPLACE TRIGGER {Ident(trg)}\n"
            t"  BEFORE UPDATE OR DELETE ON {QualIdent(schema, table)}\n"
            t"  FOR EACH ROW EXECUTE FUNCTION {QualIdent(schema, function_name)}()"
        )
        return cls(sql=sql)

    @classmethod
    def create_append_only_truncate_trigger(
        cls,
        schema: str,
        table: str,
        *,
        trigger_name: _S = None,
        function_name: str = APPEND_ONLY_FUNCTION_NAME,
    ) -> Self:
        trg = trigger_name or append_only_truncate_trigger_name(table)
        sql = render_sql_template(
            t"CREATE OR REPLACE TRIGGER {Ident(trg)}\n"
            t"  BEFORE TRUNCATE ON {QualIdent(schema, table)}\n"
            t"  FOR EACH STATEMENT EXECUTE FUNCTION {QualIdent(schema, function_name)}()"
        )
        return cls(sql=sql)

    @classmethod
    def drop_append_only_trigger(
        cls,
        schema: str,
        table: str,
        *,
        trigger_name: _S = None,
        if_exists: bool = True,
    ) -> Self:
        trg = quote_ident(trigger_name or append_only_row_trigger_name(table))
        return cls(
            sql=format_ddl_drop(
                "TRIGGER", f"{trg} ON {qual_ident(schema, table)}", if_exists=if_exists
            )
        )

    @classmethod
    def drop_append_only_truncate_trigger(
        cls,
        schema: str,
        table: str,
        *,
        trigger_name: _S = None,
        if_exists: bool = True,
    ) -> Self:
        trg = quote_ident(trigger_name or append_only_truncate_trigger_name(table))
        return cls(
            sql=format_ddl_drop(
                "TRIGGER", f"{trg} ON {qual_ident(schema, table)}", if_exists=if_exists
            )
        )

    @classmethod
    def drop_function(cls, schema: str, name: str, *, if_exists: bool = True) -> Self:
        return cls(
            sql=format_ddl_drop("FUNCTION", f"{qual_ident(schema, name)}()", if_exists=if_exists)
        )
