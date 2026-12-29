"""Shared columnar `UNNEST ... WITH ORDINALITY` and `VALUES` row-source lowering."""

from collections.abc import Mapping, Sequence

from pgdorm.model import (
    ColBase,
    ExprBase,
    ExprNode,
    ParamRef,
    PgType,
    Table,
    TableInfo,
    UnsetType,
    UntypedParamRef,
)
from pgdorm.query._clauses import quote_ident
from pgdorm.query._compile._bind import coerce_unnest_column
from pgdorm.query._compile._row_extract import apply_col_decorator, bind_cell
from pgdorm.query._compile._sql_fmt import (
    Sql,
    SqlJoin,
    format_unnest_with_ordinality,
    render_sql_template,
)
from pgdorm.query._compile._writer import SqlWriter


def cast_custom_array_ph(ph: str, arr_info: PgType, raw_pg_type: str) -> str:
    """Wrap `$N` in `cast($N AS <sql>)` when the array OID is unknown or `custom:`-tagged."""
    if arr_info.oid == 0 or raw_pg_type.startswith("custom:"):
        return f"cast({ph} AS {arr_info.sql})"
    return ph


def bind_unnest_col_array(
    writer: SqlWriter, tname: str, col: ColBase, arr_vals: Sequence[object]
) -> str:
    """Validate, coerce, and bind an UNNEST column array, casting custom/OID-0 types."""
    coerced, arr_info, custom_tag = coerce_unnest_column(
        arr_vals, col.pg_type, ctx_prefix=f"{tname}.{col.name}"
    )
    ph = writer.bind_prevalidated(coerced, arr_info, custom_tag=custom_tag)
    return cast_custom_array_ph(ph, arr_info, col.pg_type)


def bind_table_unnest_arrays(
    writer: SqlWriter,
    table: type[Table],
    col_arrays: Sequence[tuple[str, Sequence[object]]],
) -> tuple[list[str], list[str]]:
    """Transform and bind pre-pivoted `(col_name, values)` arrays for `UpdateMany`."""
    meta = TableInfo.of(table)
    tname = meta.table or table.__name__.lower()
    t_cols = meta.columns
    phs: list[str] = []
    u_col_names: list[str] = []
    for cname, vals in col_arrays:
        col = t_cols[cname]
        phs.append(
            bind_unnest_col_array(writer, tname, col, [apply_col_decorator(col, v) for v in vals])
        )
        u_col_names.append(cname)
    return phs, u_col_names


def collect_sparse_column(
    col: ColBase,
    cname: str,
    extracted: Sequence[tuple[dict[str, object], set[str]]],
) -> tuple[list[object], list[bool], bool]:
    """Pivot `cname` across `extracted` rows into `(values, present_flags, sparse_missing)`."""
    sparse_missing = any(cname not in d for d, _ in extracted)
    fallback = None if isinstance(col.default, UnsetType) else col.default
    arr_vals: list[object] = []
    flags: list[bool] = []
    for d, _ in extracted:
        if cname in d:
            arr_vals.append(apply_col_decorator(col, d[cname]))
            flags.append(True)
        else:
            arr_vals.append(fallback)
            flags.append(False)
    return arr_vals, flags, sparse_missing


def render_sparse_unnest_select(
    writer: SqlWriter,
    table: type[Table],
    col_names: Sequence[str],
    extracted: Sequence[tuple[dict[str, object], set[str]]],
    *,
    alias_output: bool,
) -> str:
    """Emit `SELECT ... FROM unnest(...) WITH ORDINALITY AS u(...) ORDER BY u.ord`."""
    meta = TableInfo.of(table)
    t_cols = meta.columns
    tname = meta.table or table.__name__.lower()
    phs: list[str] = []
    u_aliases: list[str] = []
    sel_exprs: list[str] = []
    for cname in col_names:
        col = t_cols[cname]
        arr_vals, flags, sparse_missing = collect_sparse_column(col, cname, extracted)
        val_alias = f"c{len(u_aliases)}"
        phs.append(bind_unnest_col_array(writer, tname, col, arr_vals))
        u_aliases.append(val_alias)
        expr = f"u.{val_alias}"
        if sparse_missing and col.default_sql is not None:
            flag_alias = f"c{len(u_aliases)}"
            phs.append(writer.bind_value(flags, "bool[]"))
            u_aliases.append(flag_alias)
            expr = f"CASE WHEN u.{flag_alias} THEN u.{val_alias} ELSE {col.default_sql} END"
        sel_exprs.append(f"{expr} AS {quote_ident(cname)}" if alias_output else expr)
    unnest_sql = format_unnest_with_ordinality(phs, u_aliases, alias="u")
    return render_sql_template(
        t"SELECT {SqlJoin(sel_exprs)}\nFROM {Sql(unnest_sql)}\nORDER BY u.ord"
    )


def _render_values_cell(
    writer: SqlWriter,
    table: type[Table],
    col: ColBase,
    row: Mapping[str, object],
    cname: str,
    *,
    row_idx: int,
    missing_as_default: bool,
    cast_cells: bool,
) -> str:
    if cname not in row and missing_as_default:
        return "DEFAULT"
    val = row.get(cname)
    if isinstance(val, (ExprBase, ExprNode)):
        return writer.render_expr(val)
    cell_sql = bind_cell(writer, table, col, val, row_idx=None if cast_cells else row_idx)
    if cast_cells:
        return f"{cell_sql}::{str(col.pg_type).removeprefix('custom:')}"
    return cell_sql


def render_sparse_values_tuples(
    writer: SqlWriter,
    table: type[Table],
    col_names: Sequence[str],
    rows: Sequence[Mapping[str, object]],
    *,
    missing_as_default: bool,
    cast_cells: bool = False,
    with_ordinality: bool = False,
) -> list[str]:
    """Render per-row `(<cell>, ...)` SQL tuples for `INSERT`, `MERGE USING`, and probes."""
    t_cols = table.__pg_meta__.columns
    row_tuples: list[str] = []
    for row_idx, row in enumerate(rows):
        cells = [
            _render_values_cell(
                writer,
                table,
                t_cols[cname],
                row,
                cname,
                row_idx=row_idx,
                missing_as_default=missing_as_default,
                cast_cells=cast_cells,
            )
            for cname in col_names
        ]
        if with_ordinality:
            cells.append(str(row_idx + 1))
        row_tuples.append(f"({', '.join(cells)})")
    return row_tuples


def render_cov_rows_source_sql(
    writer: SqlWriter,
    table: type[Table],
    extracted: Sequence[Mapping[str, object]],
) -> tuple[str, tuple[str, ...]]:
    """Render `_cov_msrc_0` `UNNEST` or `VALUES` CTE body for `INSERT` coverage probes."""
    cols_map = table.__pg_meta__.columns
    col_names = tuple(n for n in cols_map if any(n in d for d in extracted))
    if not col_names:
        return "  SELECT 1 AS _cov_ord WHERE false", ()
    needs_vals = any(
        isinstance(d.get(n), (ExprBase, ExprNode, ParamRef, UntypedParamRef))
        for d in extracted
        for n in col_names
    ) or any(str(cols_map[n].pg_type).endswith("[]") for n in col_names)
    if needs_vals:
        row_tuples = render_sparse_values_tuples(
            writer,
            table,
            col_names,
            extracted,
            missing_as_default=False,
            cast_cells=True,
            with_ordinality=True,
        )
        u_defs = [*(quote_ident(c) for c in col_names), "_cov_ord"]
        sql = render_sql_template(
            t"  SELECT *\n  FROM (VALUES\n    {SqlJoin(row_tuples, ',\n    ')}\n"
            t"  ) AS u({SqlJoin(u_defs)})"
        )
        return sql, col_names
    arr_phs: list[str] = []
    for n in col_names:
        col = cols_map[n]
        arr_t = f"{str(col.pg_type).removeprefix('custom:')}[]"
        ph = writer.bind_value([apply_col_decorator(col, d.get(n)) for d in extracted], arr_t)
        arr_phs.append(f"{ph}::{arr_t}")
    u_cols = [f"u.{quote_ident(c)}" for c in col_names]
    unnest_sql = format_unnest_with_ordinality(
        arr_phs, col_names, alias="u", ordinality_col="_cov_ord"
    )
    sql = render_sql_template(t"  SELECT {SqlJoin(u_cols)}, u._cov_ord\n  FROM {Sql(unnest_sql)}")
    return sql, col_names
