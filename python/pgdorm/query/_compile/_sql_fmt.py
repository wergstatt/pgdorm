"""Typed SQL clause combinators and PEP 750 template renderer for `query._compile`."""

from collections.abc import Sequence
from string.templatelib import Template
from typing import NamedTuple

from pgdorm.model import QueryBuildError
from pgdorm.query._clauses import qual_ident, quote_ident, quote_sql_str
from pgdorm.query._compile._writer_helpers import indent_sql


class Sql(NamedTuple):
    """Trusted pre-compiled SQL fragment for PEP 750 SQL templates."""

    text: str


class Ident(NamedTuple):
    """PostgreSQL identifier marker quoted via `quote_ident` inside SQL templates."""

    name: str


class QualIdent(NamedTuple):
    """Optionally schema-qualified PostgreSQL identifier marker for SQL templates."""

    schema: str | None
    name: str


class SqlJoin(NamedTuple):
    """Delimiter-joined sequence of trusted SQL fragments for SQL templates."""

    items: Sequence[str]
    sep: str = ", "


class SqlLit(NamedTuple):
    """PostgreSQL single-quoted string literal marker escaped via `quote_sql_str`."""

    value: str


def _render_sql_part(val: object) -> str:
    match val:
        case Sql(text=text):
            return text
        case Ident(name=name):
            return quote_ident(name)
        case QualIdent(schema=schema, name=name):
            return qual_ident(schema, name)
        case SqlJoin(items=items, sep=sep):
            return sep.join(items)
        case SqlLit(value=value):
            return quote_sql_str(value)
        case other:
            raise TypeError(
                "SQL template interpolation requires Sql, Ident, QualIdent, SqlJoin, or SqlLit; "
                f"got raw {type(other).__name__}"
            )


def render_sql_template(tpl: Template) -> str:
    """Render a PEP 750 SQL template, rejecting untagged raw interpolations."""
    if type(tpl) is not Template:
        raise TypeError(
            f"render_sql_template() expects a PEP 750 Template, got {type(tpl).__name__}"
        )
    strings = tpl.strings
    interps = tpl.interpolations
    if not interps:
        return strings[0]
    out: list[str] = [strings[0]]
    for idx, interp in enumerate(interps):
        if interp.conversion or interp.format_spec:
            raise QueryBuildError("SQL template interpolations forbid conversions and format specs")
        out.append(_render_sql_part(interp.value))
        out.append(strings[idx + 1])
    return "".join(out)


def format_set_clause(
    assignments: Sequence[str],
    *,
    prefix: str = "SET",
    indent: str = "  ",
    single_inline: bool = True,
) -> str:
    """Format a `SET` assignment list (single-line when 1 item and `single_inline=True`)."""
    if single_inline and len(assignments) == 1:
        return f"{prefix} {assignments[0]}"
    return f"{prefix}\n" + ",\n".join(f"{indent}{item}" for item in assignments)


def format_unnest_with_ordinality(
    placeholders: Sequence[str],
    col_names: Sequence[str],
    *,
    alias: str = "_u",
    ordinality_col: str | None = "ord",
) -> str:
    """Format `unnest($1, ...) [WITH ORDINALITY] AS alias(c1, ...[, ord])`."""
    cols = [quote_ident(c) for c in col_names]
    ord_sql = ""
    if ordinality_col is not None:
        ord_sql = " WITH ORDINALITY"
        cols.append(quote_ident(ordinality_col))
    return f"unnest({', '.join(placeholders)}){ord_sql} AS {quote_ident(alias)}({', '.join(cols)})"


def format_ddl_drop(
    kind: str,
    target: str,
    *,
    if_exists: bool = True,
    cascade: bool = False,
    concurrently: bool = False,
    suffix: str = "",
) -> str:
    """Format `DROP <kind> [CONCURRENTLY ] [IF EXISTS ]<target>[ CASCADE][<suffix>]`."""
    conc = "CONCURRENTLY " if concurrently else ""
    ie = "IF EXISTS " if if_exists else ""
    casc = " CASCADE" if cascade else ""
    return f"DROP {kind} {conc}{ie}{target}{casc}{suffix}"


def format_constraint_prefix(name: str | None) -> str:
    """Format `CONSTRAINT <ident> ` when `name` is non-empty, else empty string."""
    return f"CONSTRAINT {quote_ident(name)} " if name else ""


def format_period_cols(columns: Sequence[str], *, without_overlaps: bool) -> str:
    """Format quoted key columns with optional trailing `WITHOUT OVERLAPS` temporal range."""
    if not without_overlaps or not columns:
        return ", ".join(quote_ident(c) for c in columns)
    head = [quote_ident(c) for c in columns[:-1]]
    head.append(f"{quote_ident(columns[-1])} WITHOUT OVERLAPS")
    return ", ".join(head)


def format_cte_block(
    name: str,
    body_sql: str,
    *,
    columns: Sequence[str] = (),
    materialized: bool | None = None,
    already_indented: bool = False,
) -> str:
    """Format `<name>[(cols)] AS [NOT ][MATERIALIZED ](\\n  <body>\\n)`."""
    col_part = f" ({', '.join(quote_ident(c) for c in columns)})" if columns else ""
    mat = "" if materialized is None else ("MATERIALIZED " if materialized else "NOT MATERIALIZED ")
    inner = body_sql if already_indented else indent_sql(body_sql)
    return f"{quote_ident(name)}{col_part} AS {mat}(\n{inner}\n)"


def format_probe_array_cte(
    exprs: Sequence[str],
    *,
    from_sql: str | None = None,
    where_sql: str | None = None,
    multiline: bool = True,
) -> str:
    """Format a `SELECT ARRAY[...] AS b [FROM ... [WHERE ...]]` SQL coverage probe CTE body."""
    from_part = f"\n  FROM {from_sql}" if from_sql is not None else ""
    where_part = f"\n  WHERE {where_sql}" if where_sql else ""
    if multiline:
        return render_sql_template(
            t"  SELECT ARRAY[\n    {SqlJoin(exprs, ',\n    ')}\n  ] AS b"
            t"{Sql(from_part)}{Sql(where_part)}"
        )
    return render_sql_template(
        t"  SELECT ARRAY[{SqlJoin(exprs)}] AS b{Sql(from_part)}{Sql(where_part)}"
    )


def format_exists_probe(
    from_sql: str,
    where_sql: str | None = None,
    *,
    negated: bool = False,
) -> str:
    """Format `[NOT ]EXISTS (SELECT 1 FROM <from_sql>[ WHERE <where_sql>])` for probe SQL."""
    prefix = "NOT EXISTS" if negated else "EXISTS"
    where_part = f" WHERE {where_sql}" if where_sql else ""
    return render_sql_template(t"{Sql(prefix)} (SELECT 1 FROM {Sql(from_sql)}{Sql(where_part)})")


__all__ = [
    "Ident",
    "QualIdent",
    "Sql",
    "SqlJoin",
    "SqlLit",
    "format_constraint_prefix",
    "format_cte_block",
    "format_ddl_drop",
    "format_exists_probe",
    "format_period_cols",
    "format_probe_array_cte",
    "format_set_clause",
    "format_unnest_with_ordinality",
    "render_sql_template",
]
