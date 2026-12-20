"""NOT NULL, range-column, and CTE projection nullability inference for SQL coverage."""

from typing import assert_never

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind, JoinKind
from pgdorm.model import (
    AnyTable,
    ColBase,
    ExprBase,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._ast import Cte, Select, SetOpBase
from pgdorm.query._clauses import (
    AllTableCols,
    CteSource,
    SelectedCols,
    SelectedExprs,
    TableSource,
)

_RANGE_PG_TYPES: frozenset[str] = frozenset(
    {
        "daterange",
        "int4range",
        "int8range",
        "numrange",
        "tsrange",
        "tstzrange",
        "datemultirange",
        "int4multirange",
        "int8multirange",
        "nummultirange",
        "tsmultirange",
        "tstzmultirange",
    }
)


class _SchemaColAcc:
    __slots__ = ("not_null", "ranges", "tables")

    def __init__(self) -> None:
        self.not_null: dict[str, tuple[str, ...]] = {}
        self.ranges: dict[str, tuple[str, ...]] = {}
        self.tables: dict[str, type[Table]] = {}


def table_not_null_cols(tbl: AnyTable) -> tuple[str, ...]:
    """Return ordered NOT NULL column names for `tbl`, with primary key columns first."""
    base, _ = unwrap_table_alias(tbl)
    pks = [n for n in base.__pg_column_order__ if base.__pg_columns__[n].primary_key]
    rest = [
        n
        for n in base.__pg_column_order__
        if not base.__pg_columns__[n].primary_key and not base.__pg_columns__[n].nullable
    ]
    return (*pks, *rest)


def table_range_cols(tbl: AnyTable) -> tuple[str, ...]:
    """Return ordered PostgreSQL range/multirange column names for `tbl`."""
    base, _ = unwrap_table_alias(tbl)
    return tuple(
        n
        for n in base.__pg_column_order__
        if base.__pg_columns__[n].pg_type.removeprefix("custom:") in _RANGE_PG_TYPES
    )


def _record_table_not_null(
    out: _SchemaColAcc,
    tbl: AnyTable,
    *,
    alias: str | None = None,
) -> None:
    base, tbl_alias = unwrap_table_alias(tbl)
    cols = table_not_null_cols(base)
    rcols = table_range_cols(base)
    out.not_null.setdefault(base.__pg_table__, cols)
    out.ranges.setdefault(base.__pg_table__, rcols)
    if issubclass(base, Table):
        out.tables.setdefault(base.__pg_table__, base)
    if base.__pg_schema__ is not None:
        qual = f"{base.__pg_schema__}.{base.__pg_table__}"
        out.not_null.setdefault(qual, cols)
        out.ranges.setdefault(qual, rcols)
        if issubclass(base, Table):
            out.tables.setdefault(qual, base)
    eff_alias = alias or tbl_alias
    if eff_alias is not None:
        out.not_null.setdefault(eff_alias, cols)
        out.ranges.setdefault(eff_alias, rcols)


def _source_qualifier(src: object) -> str | None:
    if isinstance(src, TableSource):
        return src.alias or src.table.__pg_table__
    if isinstance(src, CteSource):
        return src.name
    return None


def _outer_join_nullable_quals(node: Select[object]) -> set[str]:
    nullable: set[str] = set()
    seen: list[str] = []
    if (root_q := _source_qualifier(node._source)) is not None:
        seen.append(root_q)
    for j in node._joins:
        if j.kind in (JoinKind.RIGHT, JoinKind.FULL):
            nullable.update(seen)
        q = _source_qualifier(j.target)
        if q is not None:
            if j.kind in (JoinKind.LEFT, JoinKind.FULL):
                nullable.add(q)
            seen.append(q)
    return nullable


def _lookup_qual_not_null(out: _SchemaColAcc, qual: str, cte_quals: set[str]) -> tuple[str, ...]:
    if qual in cte_quals:
        return out.not_null.get(f"cte:{qual}", ())
    return out.not_null.get(qual, ())


def _is_non_null_rust_lit(arg: RustExpr) -> bool:
    if arg.referenced_columns() or arg.referenced_tables() or arg.referenced_functions():
        return False
    try:
        sql = arg.to_ddl_sql()
    except ValueError:
        return False
    return sql != "NULL" and not sql.startswith("CAST(NULL ")


def _expr_item_is_not_null(
    item: ColBase | ExprBase,
    nullable_quals: set[str],
    cte_quals: set[str],
    out: _SchemaColAcc,
) -> bool:
    if isinstance(item, ColBase):
        return item.qualifier not in nullable_quals and not item.nullable
    if item._col_ref is not None:
        qual, cname = item._col_ref
        return (
            qual is not None
            and qual not in nullable_quals
            and cname in _lookup_qual_not_null(out, qual, cte_quals)
        )
    if item._func is not None:
        fn = item._func.name.rsplit(".", 1)[-1].lower()
        if fn == "count":
            return True
        if fn == "coalesce":
            return any(_is_non_null_rust_lit(arg) for arg in item._func.args)
        return False
    return not item._is_null_lit and _is_non_null_rust_lit(item._rust)


def _all_table_projected_not_null(
    src: object, nullable_quals: set[str], out: _SchemaColAcc
) -> list[tuple[str | None, bool]]:
    if isinstance(src, TableSource):
        root_q = src.alias or src.table.__pg_table__
        nn = set(table_not_null_cols(src.table)) if root_q not in nullable_quals else set()
        cols: list[tuple[str | None, bool]] = [(n, n in nn) for n in src.table.__pg_column_order__]
        if src.table.__pg_optimistic_lock__:
            cols.append(("xmin", root_q not in nullable_quals))
        return cols
    if isinstance(src, CteSource) and src.target is not None:
        nn = (
            set(out.not_null.get(f"cte:{src.name}", ()))
            if src.name not in nullable_quals
            else set()
        )
        return [(n, n in nn) for n in getattr(src.target, "_projected_cols", ())]
    return []


def _selected_cols_not_null(
    node: Select[object],
    proj: SelectedCols,
    nullable_quals: set[str],
    cte_quals: set[str],
    out: _SchemaColAcc,
) -> list[tuple[str | None, bool]]:
    root_q = _source_qualifier(node._source)
    res: list[tuple[str | None, bool]] = []
    for idx, (qual, cname) in enumerate(proj.cols):
        desc = proj.col_descs[idx] if idx < len(proj.col_descs) else None
        eff_q = desc.qualifier if desc is not None else (qual or root_q)
        is_nn = (
            eff_q is not None
            and eff_q not in nullable_quals
            and (
                not desc.nullable
                if desc is not None
                else cname in _lookup_qual_not_null(out, eff_q, cte_quals)
            )
        )
        res.append((cname, is_nn))
    return res


def _is_count_expr(item: ColBase | ExprBase) -> bool:
    return (
        isinstance(item, ExprBase)
        and item._func is not None
        and item._func.name.rsplit(".", 1)[-1].lower() == "count"
    )


def _select_projected_not_null(
    node: Select[object], out: _SchemaColAcc
) -> list[tuple[str | None, bool]]:
    if any(g.kind is not GroupByKind.EXPR for g in node._group_by):
        if isinstance(node._projection, SelectedExprs):
            return [
                (cname, _is_count_expr(it))
                for (cname, _), it in zip(
                    node._projection.meta, node._projection.raw_items, strict=True
                )
            ]
        return []
    nullable_quals = _outer_join_nullable_quals(node)
    cte_quals = {
        src.name
        for src in (node._source, *(j.target for j in node._joins))
        if isinstance(src, CteSource)
    }
    match node._projection:
        case AllTableCols():
            return _all_table_projected_not_null(node._source, nullable_quals, out)
        case SelectedCols() as proj:
            return _selected_cols_not_null(node, proj, nullable_quals, cte_quals, out)
        case SelectedExprs(meta=meta, raw_items=raw_items):
            return [
                (cname, _expr_item_is_not_null(it, nullable_quals, cte_quals, out))
                for (cname, _), it in zip(meta, raw_items, strict=True)
            ]
        case _:
            assert_never(node._projection)


def _query_projected_not_null(
    node: Select[object] | SetOpBase, out: _SchemaColAcc
) -> list[tuple[str | None, bool]]:
    if isinstance(node, Select):
        return _select_projected_not_null(node, out)
    left = _query_projected_not_null(node._left, out)
    right = _query_projected_not_null(node._right, out)
    if len(left) != len(right):
        return []
    return [(lname, lnn and rnn) for (lname, lnn), (_, rnn) in zip(left, right, strict=True)]


def _intersect_recursive_not_null(
    cte_key: str,
    names: tuple[str | None, ...],
    nn_flags: list[bool],
    step_query: Select[object],
    out: _SchemaColAcc,
) -> list[bool]:
    while True:
        out.not_null[cte_key] = tuple(
            name for name, nn in zip(names, nn_flags, strict=False) if name is not None and nn
        )
        step_proj = _query_projected_not_null(step_query, out)
        next_flags = (
            [b and s for b, (_, s) in zip(nn_flags, step_proj, strict=True)]
            if len(step_proj) == len(nn_flags)
            else [False] * len(nn_flags)
        )
        if next_flags == nn_flags:
            return nn_flags
        nn_flags = next_flags


def _record_cte_not_null(cte_obj: Cte, out: _SchemaColAcc) -> None:
    base_proj = _query_projected_not_null(cte_obj.base, out)
    if not base_proj:
        return
    names: tuple[str | None, ...] = cte_obj.columns or tuple(name for name, _ in base_proj)
    nn_flags = [nn for _, nn in base_proj]
    cte_key = f"cte:{cte_obj.name}"
    if cte_obj.recursive_step is not None:
        nn_flags = _intersect_recursive_not_null(
            cte_key, names, nn_flags, cte_obj.recursive_step[1], out
        )
    final_cols = tuple(
        name for name, nn in zip(names, nn_flags, strict=False) if name is not None and nn
    )
    if final_cols:
        out.not_null[cte_key] = final_cols
    else:
        out.not_null.pop(cte_key, None)
