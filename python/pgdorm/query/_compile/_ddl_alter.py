"""Typed extension, collation, index, partition, comment, and FK DDL emitters."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, Self, runtime_checkable

from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.model import validate_storage_param_key, validate_storage_param_value
from pgdorm.query._clauses import (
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

type _S = str | None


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


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class FkDdlOptions:
    """Typed options for `FOREIGN KEY` constraint DDL emission."""

    on_delete: str | None = None
    on_delete_columns: Sequence[str] = ()
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class CollationDdlOptions:
    """Typed options for `CREATE COLLATION` DDL emission."""

    provider: str
    locale: str
    deterministic: bool = True
    rules: str | None = None
    version: str | None = None
    if_not_exists: bool = True


def _format_one_index_item(
    idx: int,
    columns: Sequence[str],
    column_orders: Sequence[IndexOrder | str] | None,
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
        order = validate_index_order(str(raw_order))
        if order:
            piece = f"{piece} {order}"
    return piece


def _format_index_items(spec: IndexSpecProto) -> list[str]:
    count = max(len(spec.columns), len(spec.exprs))
    return [
        _format_one_index_item(i, spec.columns, spec.column_orders, spec.opclasses, spec.exprs)
        for i in range(count)
    ]


def format_storage_params_sql(params: Sequence[tuple[str, str]]) -> str:
    """Validate and format storage-parameter `(key, value)` pairs for `WITH (...)` / `SET (...)`."""
    return ", ".join(
        f"{quote_ident(validate_storage_param_key(k))} = {validate_storage_param_value(v)}"
        for k, v in params
    )


def _format_create_index_sql(
    schema: _S,
    table: str,
    spec: IndexSpecProto,
    *,
    concurrently: bool,
    if_not_exists: bool,
    only: bool,
) -> str:
    uq = "UNIQUE " if spec.unique else ""
    conc = "CONCURRENTLY " if concurrently else ""
    ine = "IF NOT EXISTS " if if_not_exists else ""
    raw_using = str(spec.using).strip().lower() if spec.using is not None else ""
    method = f"USING {raw_using} " if raw_using and raw_using != "btree" else ""
    only_kw = "ONLY " if only else ""
    items = _format_index_items(spec)
    on_line = f"  ON {only_kw}{qual_ident(schema, table)} {method}({', '.join(items)})"
    if spec.include:
        inc_cols = ", ".join(quote_ident(c) for c in spec.include)
        on_line = f"{on_line} INCLUDE ({inc_cols})"
    lines = [f"CREATE {uq}INDEX {conc}{ine}{quote_ident(spec.name)}", on_line]
    if spec.nulls_not_distinct and spec.unique:
        lines.append("  NULLS NOT DISTINCT")
    if spec.storage_params:
        lines.append(f"  WITH ({format_storage_params_sql(spec.storage_params)})")
    if spec.where_sql:
        lines.append(f"  WHERE {spec.where_sql}")
    return "\n".join(lines)


def _partition_bounds_clause(op_name: str, for_values: _S, *, is_default: bool) -> str:
    if is_default:
        return "DEFAULT"
    if not for_values:
        raise_value_error(f"{op_name} requires either for_values=... or is_default=True")
    assert for_values is not None
    return f"FOR VALUES {validate_for_values(for_values)}"


def _format_fk_cols(cols: Sequence[str], *, period: bool) -> str:
    if not period or not cols:
        return ", ".join(quote_ident(c) for c in cols)
    head = [quote_ident(c) for c in cols[:-1]]
    head.append(f"PERIOD {quote_ident(cols[-1])}")
    return ", ".join(head)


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


def sql_comment(kind: str, target: str, comment: str | None) -> str:
    """Emit `COMMENT ON <kind> <target> IS <literal|NULL>`."""
    if comment is not None:
        if comment == "":
            raise_value_error("empty SQL comment is not allowed (pass None to clear)")
        if "\x00" in comment:
            raise_value_error("SQL comment cannot contain NUL bytes")
    body = "NULL" if comment is None else quote_sql_str(comment)
    return f"COMMENT ON {kind} {target} IS {body}"


class AlterIndexDdlMixin:
    """Mixin supplying extension, collation, index, partition, and comment DDL classmethods."""

    __slots__ = ()

    def __init__(self, *, sql: str) -> None:
        raise NotImplementedError

    @classmethod
    def create_extension(
        cls,
        name: str,
        *,
        schema: _S = None,
        version: _S = None,
        if_not_exists: bool = True,
    ) -> Self:
        ine = "IF NOT EXISTS " if if_not_exists else ""
        parts = [f"CREATE EXTENSION {ine}{quote_ident(name)}"]
        if schema:
            parts.append(f"WITH SCHEMA {quote_ident(schema)}")
        if version:
            parts.append(f"VERSION {quote_sql_str(version)}")
        return cls(sql=" ".join(parts))

    @classmethod
    def drop_extension(cls, name: str, *, if_exists: bool = True, cascade: bool = False) -> Self:
        return cls(
            sql=format_ddl_drop(
                "EXTENSION", quote_ident(name), if_exists=if_exists, cascade=cascade
            )
        )

    @classmethod
    def create_collation(cls, schema: _S, name: str, *, options: CollationDdlOptions) -> Self:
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
        return cls(sql=f"CREATE COLLATION {ine}{qual_ident(schema, name)} ({', '.join(opts)})")

    @classmethod
    def drop_collation(
        cls, schema: _S, name: str, *, if_exists: bool = True, cascade: bool = False
    ) -> Self:
        return cls(
            sql=format_ddl_drop(
                "COLLATION", qual_ident(schema, name), if_exists=if_exists, cascade=cascade
            )
        )

    @classmethod
    def create_index(
        cls,
        spec: IndexSpecProto,
        *,
        if_not_exists: bool = True,
        schema: _S = None,
        table: _S = None,
        only: bool = False,
    ) -> Self:
        if isinstance(spec, QualifiedIndexSpecProto):
            idx_schema = spec.schema if spec.schema is not None else schema
            idx_table, concurrently = spec.table or table or "", spec.concurrently
        else:
            idx_schema, idx_table, concurrently = schema, table or "", False
        return cls(
            sql=_format_create_index_sql(
                idx_schema,
                idx_table,
                spec,
                concurrently=concurrently,
                if_not_exists=if_not_exists,
                only=only,
            )
        )

    @classmethod
    def drop_index(
        cls, schema: _S, name: str, *, concurrently: bool = False, if_exists: bool = True
    ) -> Self:
        return cls(
            sql=format_ddl_drop(
                "INDEX", qual_ident(schema, name), if_exists=if_exists, concurrently=concurrently
            )
        )

    @classmethod
    def create_partition(
        cls,
        schema: _S,
        parent: str,
        name: str,
        *,
        for_values: _S = None,
        is_default: bool = False,
        if_not_exists: bool = True,
        part_schema: _S = None,
    ) -> Self:
        ine = "IF NOT EXISTS " if if_not_exists else ""
        p_schema = schema if part_schema is None else part_schema
        part_q = qual_ident(p_schema, name)
        parent_q = qual_ident(schema, parent)
        bounds = _partition_bounds_clause("create_partition", for_values, is_default=is_default)
        return cls(sql=f"CREATE TABLE {ine}{part_q} PARTITION OF {parent_q} {bounds}")

    @classmethod
    def attach_partition(
        cls,
        schema: _S,
        parent: str,
        name: str,
        *,
        for_values: _S = None,
        is_default: bool = False,
        part_schema: _S = None,
    ) -> Self:
        p_schema = schema if part_schema is None else part_schema
        part_q = qual_ident(p_schema, name)
        parent_q = qual_ident(schema, parent)
        bounds = _partition_bounds_clause("attach_partition", for_values, is_default=is_default)
        return cls(sql=f"ALTER TABLE {parent_q} ATTACH PARTITION {part_q} {bounds}")

    @classmethod
    def detach_partition(
        cls,
        schema: _S,
        parent: str,
        name: str,
        *,
        concurrently: bool = False,
        finalize: bool = False,
        part_schema: _S = None,
    ) -> Self:
        p_schema = schema if part_schema is None else part_schema
        part_q = qual_ident(p_schema, name)
        parent_q = qual_ident(schema, parent)
        suffix = " FINALIZE" if finalize else (" CONCURRENTLY" if concurrently else "")
        return cls(sql=f"ALTER TABLE {parent_q} DETACH PARTITION {part_q}{suffix}")

    @classmethod
    def comment_on_table(cls, schema: _S, table: str, comment: _S) -> Self:
        return cls(sql=sql_comment("TABLE", qual_ident(schema, table), comment))

    @classmethod
    def comment_on_column(cls, schema: _S, table: str, column: str, comment: _S) -> Self:
        return cls(
            sql=sql_comment("COLUMN", f"{qual_ident(schema, table)}.{quote_ident(column)}", comment)
        )

    @classmethod
    def comment_on_schema(cls, schema: str, comment: _S) -> Self:
        return cls(sql=sql_comment("SCHEMA", quote_ident(schema), comment))

    @classmethod
    def comment_on_index(cls, schema: _S, name: str, comment: _S) -> Self:
        return cls(sql=sql_comment("INDEX", qual_ident(schema, name), comment))

    @classmethod
    def comment_on_constraint(cls, schema: _S, table: str, name: str, comment: _S) -> Self:
        target = f"{quote_ident(name)} ON {qual_ident(schema, table)}"
        return cls(sql=sql_comment("CONSTRAINT", target, comment))
