"""Typed ALTER TABLE, index, partition, extension, collation, and comment DDL emitters."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.query._compile._ddl_validate import (
    normalize_on_delete,
    qual_ident,
    quote_ident,
    quote_sql_str,
    raise_value_error,
    validate_for_values,
    validate_index_order,
    validate_opclass,
)
from pgdorm.query._compile._sql_fmt import (
    Ident,
    QualIdent,
    Sql,
    format_ddl_drop,
    render_sql_template,
)


class IndexSpecProto(Protocol):
    """Typed structural contract shared by `ResolvedIndex`, `IndexSnapshot`, and DDL index specs."""

    @property
    def name(self) -> str: ...
    @property
    def columns(self) -> Sequence[str]: ...
    @property
    def unique(self) -> bool: ...
    @property
    def nulls_not_distinct(self) -> bool: ...
    @property
    def using(self) -> IndexMethod | str | None: ...
    @property
    def where_sql(self) -> str | None: ...
    @property
    def column_orders(self) -> Sequence[IndexOrder | str] | None: ...
    @property
    def opclasses(self) -> Sequence[str | None]: ...
    @property
    def exprs(self) -> Sequence[str | None]: ...
    @property
    def include(self) -> Sequence[str]: ...
    @property
    def storage_params(self) -> Sequence[tuple[str, str]]: ...


@runtime_checkable
class QualifiedIndexSpecProto(IndexSpecProto, Protocol):
    """Index DDL spec carrying target `schema`, `table`, and `concurrently` fields."""

    @property
    def schema(self) -> str | None: ...
    @property
    def table(self) -> str | None: ...
    @property
    def concurrently(self) -> bool: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexDdlOptions:
    """Typed options for `CREATE INDEX` DDL emission."""

    unique: bool = False
    nulls_not_distinct: bool = False
    concurrently: bool = False
    if_not_exists: bool = True
    using: str | None = None
    where_sql: str | None = None
    column_orders: Sequence[str] | None = None
    opclasses: Sequence[str | None] = ()
    exprs: Sequence[str | None] = ()
    include: Sequence[str] = ()
    storage_params: Sequence[tuple[str, str]] = ()
    only: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class FkDdlOptions:
    """Typed options for `FOREIGN KEY` constraint DDL emission."""

    on_delete: str | None = None
    on_delete_columns: Sequence[str] = ()
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CollationDdlOptions:
    """Typed options for `CREATE COLLATION` DDL emission."""

    provider: str
    locale: str
    deterministic: bool = True
    rules: str | None = None
    version: str | None = None
    if_not_exists: bool = True


def sql_create_index(
    schema: str | None,
    table: str,
    name: str,
    columns: Sequence[str],
    *,
    options: IndexDdlOptions | None = None,
) -> str:
    """Emit canonical `CREATE [UNIQUE] INDEX ... ON ...` SQL."""
    opts = options or IndexDdlOptions()
    uq = "UNIQUE " if opts.unique else ""
    conc = "CONCURRENTLY " if opts.concurrently else ""
    ine = "IF NOT EXISTS " if opts.if_not_exists else ""
    method = (
        f"USING {opts.using.strip().lower()} "
        if opts.using and opts.using.strip().lower() != "btree"
        else ""
    )
    only_kw = "ONLY " if opts.only else ""
    items = _format_index_items(columns, opts.column_orders, opts.opclasses, opts.exprs)
    on_line = f"  ON {only_kw}{qual_ident(schema, table)} {method}({', '.join(items)})"
    if opts.include:
        inc_cols = ", ".join(quote_ident(c) for c in opts.include)
        on_line = f"{on_line} INCLUDE ({inc_cols})"
    lines = [
        f"CREATE {uq}INDEX {conc}{ine}{quote_ident(name)}",
        on_line,
    ]
    if opts.nulls_not_distinct and opts.unique:
        lines.append("  NULLS NOT DISTINCT")
    if opts.storage_params:
        params_sql = ", ".join(f"{k} = {v}" for k, v in opts.storage_params)
        lines.append(f"  WITH ({params_sql})")
    if opts.where_sql:
        lines.append(f"  WHERE {opts.where_sql}")
    return "\n".join(lines)


def _format_one_index_item(
    idx: int,
    columns: Sequence[str],
    column_orders: Sequence[str | None] | None,
    opclasses: Sequence[str | None],
    exprs: Sequence[str | None],
) -> str:
    expr = exprs[idx] if idx < len(exprs) else None
    piece = f"({expr})" if expr is not None else quote_ident(columns[idx])
    opclass = opclasses[idx] if idx < len(opclasses) else None
    if opclass:
        piece = f"{piece} {validate_opclass(opclass)}"
    raw_order = column_orders[idx] if (column_orders and idx < len(column_orders)) else None
    if raw_order:
        order = validate_index_order(raw_order)
        if order:
            piece = f"{piece} {order}"
    return piece


def _format_index_items(
    columns: Sequence[str],
    column_orders: Sequence[str] | None,
    opclasses: Sequence[str | None],
    exprs: Sequence[str | None],
) -> list[str]:
    count = max(len(columns), len(exprs))
    return [
        _format_one_index_item(i, columns, column_orders, opclasses, exprs) for i in range(count)
    ]


def sql_drop_index(
    schema: str | None,
    name: str,
    *,
    concurrently: bool = False,
    if_exists: bool = True,
) -> str:
    """Emit `DROP INDEX [CONCURRENTLY] [IF EXISTS] ...`."""
    return format_ddl_drop(
        "INDEX", qual_ident(schema, name), if_exists=if_exists, concurrently=concurrently
    )


def sql_create_partition(
    schema: str | None,
    parent: str,
    name: str,
    *,
    for_values: str | None = None,
    is_default: bool = False,
    if_not_exists: bool = True,
    part_schema: str | None = None,
) -> str:
    """Emit `CREATE TABLE [IF NOT EXISTS] <part> PARTITION OF <parent> ...`."""
    ine = "IF NOT EXISTS " if if_not_exists else ""
    p_schema = schema if part_schema is None else part_schema
    part_q = qual_ident(p_schema, name)
    parent_q = qual_ident(schema, parent)
    if is_default:
        return f"CREATE TABLE {ine}{part_q} PARTITION OF {parent_q} DEFAULT"
    if not for_values:
        raise_value_error("create_partition requires either for_values=... or is_default=True")
    assert for_values is not None
    checked = validate_for_values(for_values)
    return f"CREATE TABLE {ine}{part_q} PARTITION OF {parent_q} FOR VALUES {checked}"


def sql_attach_partition(
    schema: str | None,
    parent: str,
    name: str,
    *,
    for_values: str | None = None,
    is_default: bool = False,
    part_schema: str | None = None,
) -> str:
    """Emit `ALTER TABLE <parent> ATTACH PARTITION <part> ...`."""
    p_schema = schema if part_schema is None else part_schema
    part_q = qual_ident(p_schema, name)
    parent_q = qual_ident(schema, parent)
    if is_default:
        return f"ALTER TABLE {parent_q} ATTACH PARTITION {part_q} DEFAULT"
    if not for_values:
        raise_value_error("attach_partition requires either for_values=... or is_default=True")
    assert for_values is not None
    checked = validate_for_values(for_values)
    return f"ALTER TABLE {parent_q} ATTACH PARTITION {part_q} FOR VALUES {checked}"


def sql_detach_partition(
    schema: str | None,
    parent: str,
    name: str,
    *,
    concurrently: bool = False,
    finalize: bool = False,
    part_schema: str | None = None,
) -> str:
    """Emit `ALTER TABLE <parent> DETACH PARTITION <part> [CONCURRENTLY|FINALIZE]`."""
    p_schema = schema if part_schema is None else part_schema
    part_q = qual_ident(p_schema, name)
    parent_q = qual_ident(schema, parent)
    suffix = " FINALIZE" if finalize else (" CONCURRENTLY" if concurrently else "")
    return f"ALTER TABLE {parent_q} DETACH PARTITION {part_q}{suffix}"


def sql_fk_constraint(
    name: str,
    columns: Sequence[str],
    ref_schema: str | None,
    ref_table: str,
    ref_columns: Sequence[str],
    *,
    options: FkDdlOptions | None = None,
) -> str:
    """Format a `CONSTRAINT <name> FOREIGN KEY (...) REFERENCES ...` fragment."""
    opts = options or FkDdlOptions()
    cols_sql = _format_fk_cols(columns, period=opts.period)
    ref_cols_sql = _format_fk_cols(ref_columns, period=opts.period)
    tail: list[str] = []
    if opts.on_delete:
        action = normalize_on_delete(opts.on_delete)
        if action == "SET NULL" and opts.on_delete_columns:
            sc = ", ".join(quote_ident(c) for c in opts.on_delete_columns)
            tail.append(f"ON DELETE SET NULL ({sc})")
        elif action != "NO ACTION":
            tail.append(f"ON DELETE {action}")
    if opts.deferrable:
        init = "INITIALLY DEFERRED" if opts.initially_deferred else "INITIALLY IMMEDIATE"
        tail.append(f"DEFERRABLE {init}")
    if not opts.enforced:
        tail.append("NOT ENFORCED")
    suffix = (" " + " ".join(tail)) if tail else ""
    return render_sql_template(
        t"CONSTRAINT {Ident(name)} FOREIGN KEY ({Sql(cols_sql)})\n"
        t"    REFERENCES {QualIdent(ref_schema, ref_table)} ({Sql(ref_cols_sql)}){Sql(suffix)}"
    )


def _format_fk_cols(cols: Sequence[str], *, period: bool) -> str:
    if not period or not cols:
        return ", ".join(quote_ident(c) for c in cols)
    head = [quote_ident(c) for c in cols[:-1]]
    head.append(f"PERIOD {quote_ident(cols[-1])}")
    return ", ".join(head)


def sql_comment(kind: str, target: str, comment: str | None) -> str:
    """Emit `COMMENT ON <kind> <target> IS <literal|NULL>`."""
    if comment is not None:
        if comment == "":
            raise_value_error("empty SQL comment is not allowed (pass None to clear)")
        if "\x00" in comment:
            raise_value_error("SQL comment cannot contain NUL bytes")
    body = "NULL" if comment is None else quote_sql_str(comment)
    return f"COMMENT ON {kind} {target} IS {body}"


def sql_create_extension(
    name: str,
    *,
    schema: str | None = None,
    version: str | None = None,
    if_not_exists: bool = True,
) -> str:
    """Emit `CREATE EXTENSION [IF NOT EXISTS] ...`."""
    ine = "IF NOT EXISTS " if if_not_exists else ""
    parts = [f"CREATE EXTENSION {ine}{quote_ident(name)}"]
    if schema:
        parts.append(f"WITH SCHEMA {quote_ident(schema)}")
    if version:
        parts.append(f"VERSION {quote_sql_str(version)}")
    return " ".join(parts)


def sql_create_collation(
    schema: str | None,
    name: str,
    *,
    options: CollationDdlOptions,
) -> str:
    """Emit `CREATE COLLATION [IF NOT EXISTS] ...`."""
    ine = "IF NOT EXISTS " if options.if_not_exists else ""
    opts = [
        f"provider = {options.provider.lower()}",
        f"locale = {quote_sql_str(options.locale)}",
        f"deterministic = {'true' if options.deterministic else 'false'}",
    ]
    if options.rules is not None:
        opts.append(f"rules = {quote_sql_str(options.rules)}")
    if options.version is not None:
        opts.append(f"version = {quote_sql_str(options.version)}")
    return f"CREATE COLLATION {ine}{qual_ident(schema, name)} ({', '.join(opts)})"
