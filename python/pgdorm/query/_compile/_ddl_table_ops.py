"""ALTER TABLE and RBAC convenience SQL builders for `CompiledDdl`."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pgdorm.model import QueryBuildError
from pgdorm.query._compile._ddl_alter import FkDdlOptions, sql_fk_constraint
from pgdorm.query._compile._ddl_rbac import sql_grant
from pgdorm.query._compile._ddl_validate import qual_ident, quote_ident
from pgdorm.query._compile._sql_fmt import (
    format_constraint_prefix,
    format_ddl_drop,
    format_period_cols,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class FkAddTarget:
    """Target and referenced table columns for `ALTER TABLE ... ADD CONSTRAINT ... FOREIGN KEY`."""

    name: str
    columns: Sequence[str]
    ref_schema: str | None
    ref_table: str
    ref_columns: Sequence[str]
    options: FkDdlOptions | None = None
    not_valid: bool = False


_CREATE_DB_STRATEGIES: dict[str, str] = {
    "wal_log": "WAL_LOG",
    "file_copy": "FILE_COPY",
}


def sql_create_database(
    name: str,
    *,
    template: str | None = None,
    strategy: Literal["wal_log", "file_copy"] | None = None,
) -> str:
    tpl = f" TEMPLATE {quote_ident(template)}" if template else ""
    if strategy is None:
        strat = ""
    else:
        strat_sql = _CREATE_DB_STRATEGIES.get(strategy)
        if strat_sql is None:
            raise QueryBuildError(
                f"create_database() strategy must be 'wal_log', 'file_copy', or None, "
                f"got {strategy!r}"
            )
        strat = f" STRATEGY = {strat_sql}"
    return f"CREATE DATABASE {quote_ident(name)}{tpl}{strat}"


def sql_rename_table(schema: str | None, old_name: str, new_name: str) -> str:
    return f"ALTER TABLE {qual_ident(schema, old_name)}\n  RENAME TO {quote_ident(new_name)}"


def sql_add_column(
    schema: str | None, table: str, col_def: str, *, if_not_exists: bool = False
) -> str:
    ine = "IF NOT EXISTS " if if_not_exists else ""
    return f"ALTER TABLE {qual_ident(schema, table)}\n  ADD COLUMN {ine}{col_def}"


def sql_drop_column(
    schema: str | None, table: str, column: str, *, if_exists: bool = True, cascade: bool = False
) -> str:
    drop_sql = format_ddl_drop("COLUMN", quote_ident(column), if_exists=if_exists, cascade=cascade)
    return f"ALTER TABLE {qual_ident(schema, table)}\n  {drop_sql}"


def sql_rename_column(schema: str | None, table: str, old_col: str, new_col: str) -> str:
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  RENAME COLUMN {quote_ident(old_col)} TO {quote_ident(new_col)}"
    )


def sql_alter_column_type(
    schema: str | None,
    table: str,
    column: str,
    pg_type: str,
    *,
    using_sql: str | None = None,
) -> str:
    using = f" USING {using_sql}" if using_sql else ""
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  ALTER COLUMN {quote_ident(column)} TYPE {pg_type}{using}"
    )


def sql_alter_column_expression(
    schema: str | None,
    table: str,
    column: str,
    expr_sql: str,
) -> str:
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  ALTER COLUMN {quote_ident(column)} SET EXPRESSION AS ({expr_sql})"
    )


def sql_set_column_default(schema: str | None, table: str, column: str, default_sql: str) -> str:
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  ALTER COLUMN {quote_ident(column)} SET DEFAULT {default_sql}"
    )


def sql_drop_column_default(schema: str | None, table: str, column: str) -> str:
    tbl, col = qual_ident(schema, table), quote_ident(column)
    return f"ALTER TABLE {tbl}\n  ALTER COLUMN {col} DROP DEFAULT"


def sql_set_not_null(
    schema: str | None,
    table: str,
    column: str,
    *,
    constraint_name: str | None = None,
    not_valid: bool = False,
) -> str:
    target = qual_ident(schema, table)
    if constraint_name or not_valid:
        cname = format_constraint_prefix(constraint_name)
        nv = " NOT VALID" if not_valid else ""
        return f"ALTER TABLE {target}\n  ADD {cname}NOT NULL {quote_ident(column)}{nv}"
    return f"ALTER TABLE {target}\n  ALTER COLUMN {quote_ident(column)} SET NOT NULL"


def sql_drop_not_null(schema: str | None, table: str, column: str) -> str:
    tbl, col = qual_ident(schema, table), quote_ident(column)
    return f"ALTER TABLE {tbl}\n  ALTER COLUMN {col} DROP NOT NULL"


def sql_add_primary_key(
    schema: str | None,
    table: str,
    name: str,
    columns: Sequence[str],
    *,
    without_overlaps: bool = False,
) -> str:
    cols = format_period_cols(columns, without_overlaps=without_overlaps)
    tbl = qual_ident(schema, table)
    return f"ALTER TABLE {tbl}\n  ADD {format_constraint_prefix(name)}PRIMARY KEY ({cols})"


def sql_add_unique(
    schema: str | None,
    table: str,
    name: str,
    columns: Sequence[str],
    *,
    nulls_not_distinct: bool = False,
    using_index: str | None = None,
    without_overlaps: bool = False,
) -> str:
    target = qual_ident(schema, table)
    c_prefix = format_constraint_prefix(name)
    if using_index:
        return (
            f"ALTER TABLE {target}\n  ADD {c_prefix}UNIQUE USING INDEX {quote_ident(using_index)}"
        )
    nnd = "NULLS NOT DISTINCT " if nulls_not_distinct else ""
    cols = format_period_cols(columns, without_overlaps=without_overlaps)
    return f"ALTER TABLE {target}\n  ADD {c_prefix}UNIQUE {nnd}({cols})"


def sql_add_check(
    schema: str | None,
    table: str,
    name: str,
    expr_sql: str,
    *,
    not_valid: bool = False,
    enforced: bool = True,
) -> str:
    tail = ""
    if not enforced:
        tail += " NOT ENFORCED"
    if not_valid:
        tail += " NOT VALID"
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  ADD {format_constraint_prefix(name)}CHECK ({expr_sql}){tail}"
    )


def sql_add_exclude(
    schema: str | None,
    table: str,
    name: str,
    using: str,
    elements: Sequence[tuple[str, str]],
    *,
    where_sql: str | None = None,
) -> str:
    elems = ", ".join(f"{col} WITH {op}" for col, op in elements)
    tail = f" WHERE ({where_sql})" if where_sql else ""
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  ADD {format_constraint_prefix(name)}EXCLUDE USING {using.lower()} ({elems}){tail}"
    )


def sql_add_foreign_key(schema: str | None, table: str, fk: FkAddTarget) -> str:
    fk_sql = sql_fk_constraint(
        fk.name, fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns, options=fk.options
    )
    nv = " NOT VALID" if fk.not_valid else ""
    return f"ALTER TABLE {qual_ident(schema, table)}\n  ADD {fk_sql}{nv}"


def sql_drop_constraint(
    schema: str | None, table: str, name: str, *, if_exists: bool = True, cascade: bool = False
) -> str:
    drop_sql = format_ddl_drop(
        "CONSTRAINT", quote_ident(name), if_exists=if_exists, cascade=cascade
    )
    return f"ALTER TABLE {qual_ident(schema, table)}\n  {drop_sql}"


def sql_rename_constraint(schema: str | None, table: str, old_name: str, new_name: str) -> str:
    return (
        f"ALTER TABLE {qual_ident(schema, table)}\n"
        f"  RENAME CONSTRAINT {quote_ident(old_name)} TO {quote_ident(new_name)}"
    )


def sql_validate_constraint(schema: str | None, table: str, name: str) -> str:
    return f"ALTER TABLE {qual_ident(schema, table)}\n  VALIDATE CONSTRAINT {quote_ident(name)}"


def sql_alter_constraint_enforced(
    schema: str | None, table: str, name: str, *, enforced: bool
) -> str:
    state = "ENFORCED" if enforced else "NOT ENFORCED"
    tbl = qual_ident(schema, table)
    return f"ALTER TABLE {tbl}\n  ALTER CONSTRAINT {quote_ident(name)} {state}"


def sql_rename_index(schema: str | None, old_name: str, new_name: str) -> str:
    return f"ALTER INDEX {qual_ident(schema, old_name)}\n  RENAME TO {quote_ident(new_name)}"


def sql_attach_index_partition(
    parent_schema: str | None,
    parent_index: str,
    child_schema: str | None,
    child_index: str,
) -> str:
    parent_q = qual_ident(parent_schema, parent_index)
    child_q = qual_ident(child_schema, child_index)
    return f"ALTER INDEX {parent_q} ATTACH PARTITION {child_q}"


def sql_repack_table(
    schema: str | None,
    table: str,
    *,
    concurrently: bool = True,
    analyze: bool = False,
    using_index: str | None = None,
) -> str:
    opts: list[str] = []
    if concurrently:
        opts.append("CONCURRENTLY")
    if analyze:
        opts.append("ANALYZE")
    opt_sql = f"({', '.join(opts)}) " if opts else ""
    idx_sql = f" USING INDEX {quote_ident(using_index)}" if using_index else ""
    return f"REPACK {opt_sql}{qual_ident(schema, table)}{idx_sql}"


def sql_grant_role(role: str, member: str, *, revoke: bool = False) -> str:
    if revoke:
        return f"REVOKE {quote_ident(role)} FROM {quote_ident(member)}"
    return f"GRANT {quote_ident(role)} TO {quote_ident(member)}"


def sql_grant_schema(
    privileges: Sequence[str], schema: str, role: str, *, revoke: bool = False
) -> str:
    return sql_grant(privileges, "SCHEMA", quote_ident(schema), role, revoke=revoke)


def sql_grant_table(
    privileges: Sequence[str],
    schema: str | None,
    table: str,
    role: str,
    *,
    revoke: bool = False,
    columns: Sequence[str] = (),
) -> str:
    return sql_grant(
        privileges,
        "TABLE",
        qual_ident(schema, table),
        role,
        revoke=revoke,
        columns=columns,
    )


def sql_alter_table_storage_params(
    schema: str | None,
    table: str,
    *,
    set_params: Sequence[tuple[str, str]] = (),
    reset_params: Sequence[str] = (),
) -> str:
    actions: list[str] = []
    if set_params:
        joined = ", ".join(f"{quote_ident(k)} = {v}" for k, v in set_params)
        actions.append(f"SET ({joined})")
    if reset_params:
        joined_r = ", ".join(quote_ident(k) for k in reset_params)
        actions.append(f"RESET ({joined_r})")
    if not actions:
        raise QueryBuildError("sql_alter_table_storage_params requires set_params or reset_params")
    return f"ALTER TABLE {qual_ident(schema, table)}\n  {', '.join(actions)}"


def sql_grant_schema_sequences(
    privileges: Sequence[str], schema: str, role: str, *, revoke: bool = False
) -> str:
    return sql_grant(
        privileges, "ALL SEQUENCES IN SCHEMA", quote_ident(schema), role, revoke=revoke
    )
