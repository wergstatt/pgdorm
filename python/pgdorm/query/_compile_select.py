from collections.abc import Sequence
from typing import assert_never

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, RustExpr, RustPgType, qualify_table
from pgdorm.enums import CopyOnError, _require_enum
from pgdorm.model import ColBase, Expr, ExprBase, PgValue, StiVariantInfo, Table
from pgdorm.query._joins import (
    CrossJoin,
    CteSource,
    JoinLintError,
    JoinSpec,
    LateralSource,
    OnExprJoin,
    OnJoin,
    ScalarSource,
    TableSource,
    UsingJoin,
)
from pgdorm.query._lateral import RichJoinSpec
from pgdorm.query._select import (
    AllTableCols,
    QueryRow,
    Select,
    SelectedCols,
    SelectedExprs,
    quote_ident,
)


def resolve_schema(tbl: type[Table], search_path: str | None) -> str | None:
    if tbl.__pg_temp_mode__ is not None:
        return "pg_temp"
    return tbl.__pg_schema__ or search_path


def compile_type_table_seed(
    tbl: type[Table],
    *,
    search_path: str | None = None,
) -> tuple[str, RustCompiledQuery]:
    pk_name = f"{tbl.__pg_table__}_id"
    pk_col = tbl.__pg_columns__[pk_name]
    schema = tbl.__pg_schema__ or search_path
    compiled = RustCompiledQuery.compile_type_table_seed(
        schema,
        tbl.__pg_table__,
        pk_name,
        pk_col.rust_pg_type,
        list(tbl.__pg_type_seeds__),
    )
    return compiled.sql, compiled


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    for_values: str | None = None,
    default: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    schema = parent.__pg_schema__ or search_path
    return RustCompiledDdl.create_partition(
        schema,
        parent.__pg_table__,
        name,
        for_values=for_values,
        is_default=default,
    )


def compile_copy_to(
    source: type[Table] | Select[QueryRow],
    *,
    search_path: str | None = None,
) -> tuple[str, list[tuple[str, RustPgType]]]:
    match source:
        case Select():
            compiled = compile_select(source, search_path=search_path)
            if compiled.param_types:
                raise ValueError(
                    "copy_to_arrow requires a Table or parameter-free Select; "
                    "use db.arrow(stmt) for parameterized queries."
                )
            if not isinstance(source._source, TableSource):
                raise ValueError("copy_to_arrow requires a Table-backed Select")
            tbl = source._source.table
            match source._projection:
                case SelectedCols(cols=cols):
                    col_specs = [
                        (col_name, tbl.__pg_columns__[col_name].rust_pg_type)
                        for _, col_name in cols
                    ]
                case AllTableCols():
                    col_specs = [
                        (name, tbl.__pg_columns__[name].rust_pg_type)
                        for name in tbl.__pg_column_order__
                    ]
                case SelectedExprs():
                    raise ValueError(
                        "copy_to_arrow requires column projections; "
                        "use db.arrow(stmt) for expressions."
                    )
                case _:
                    assert_never(source._projection)
            sql_body = compiled.sql
            return f"COPY ({sql_body}) TO STDOUT (FORMAT binary)", col_specs
        case _:
            tbl = source
            schema = resolve_schema(tbl, search_path)
            q_table = qualify_table(schema, tbl.__pg_table__)
            col_specs = [
                (name, tbl.__pg_columns__[name].rust_pg_type) for name in tbl.__pg_column_order__
            ]
            cols_sql = ", ".join(quote_ident(n) for n, _ in col_specs)
            return f"COPY {q_table} ({cols_sql}) TO STDOUT (FORMAT binary)", col_specs


def compile_copy_from(
    table: type[Table],
    *,
    columns: Sequence[ColBase] | None = None,
    on_error: CopyOnError = CopyOnError.STOP,
    search_path: str | None = None,
) -> tuple[str, list[RustPgType], bool, bool]:
    _require_enum(on_error, CopyOnError, param="on_error")
    schema = resolve_schema(table, search_path)
    q_table = qualify_table(schema, table.__pg_table__)
    if columns is not None:
        col_objs = list(columns)
    else:
        col_objs = [
            table.__pg_columns__[name]
            for name in table.__pg_column_order__
            if table.__pg_columns__[name].generated is None
            and not table.__pg_columns__[name].identity
            and not table.__pg_columns__[name].server_managed
        ]
    if not col_objs:
        raise ValueError(f"No writable columns selected for COPY INTO {table.__name__}")
    cols_sql = ", ".join(quote_ident(c.name) for c in col_objs)
    col_types = [c.rust_pg_type for c in col_objs]
    match on_error:
        case CopyOnError.STOP:
            return (
                f"COPY {q_table} ({cols_sql}) FROM STDIN (FORMAT binary)",
                col_types,
                False,
                False,
            )
        case CopyOnError.IGNORE:
            return (
                f"COPY {q_table} ({cols_sql}) FROM STDIN (FORMAT text, ON_ERROR ignore)",
                col_types,
                True,
                False,
            )
        case CopyOnError.SET_NULL:
            return (
                f"COPY {q_table} ({cols_sql}) FROM STDIN (FORMAT text, ON_ERROR set_null)",
                col_types,
                True,
                True,
            )
        case _:
            assert_never(on_error)


def and_filter(base: Expr[bool] | None, extra: Expr[bool] | None) -> Expr[bool] | None:
    if base is None:
        return extra
    if extra is None:
        return base
    return base & extra


def relation_filter(
    tbl: type[Table],
    *,
    qualifier: str | None = None,
    include_user_filters: bool = True,
) -> Expr[bool] | None:
    """Return implicit default predicates for `tbl` (STI discriminator + `default_filter`s)."""
    combined: Expr[bool] | None = None
    if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
        sti_info = tbl.__pg_inheritance__
        col = tbl.__pg_columns__[sti_info.discriminator_col]
        if qualifier is not None:
            col = col._with_alias(qualifier)
        combined = col._eq_raw(sti_info.variant)
    if include_user_filters and tbl.__pg_filters__:
        target: type[Table] = tbl.alias(qualifier) if qualifier is not None else tbl
        for fn in tbl.__pg_filters__:
            pred = fn(target)
            if pred is not None:
                combined = and_filter(combined, pred)
    return combined


def _compile_join_spec(
    j: JoinSpec, *, search_path: str | None, include_user_filters: bool = True
) -> RichJoinSpec:
    spec: RichJoinSpec = {"kind": j.kind}
    match j.target:
        case TableSource(table=j_tbl, alias=j_alias):
            spec["schema"] = resolve_schema(j_tbl, search_path)
            spec["table"] = j_tbl.__pg_table__
            spec["alias"] = j_alias
            rel_f = relation_filter(
                j_tbl, qualifier=j_alias, include_user_filters=include_user_filters
            )
            spec["extra_filter"] = rel_f._rust if rel_f is not None else None
        case CteSource(name=cte_name):
            spec["table"] = cte_name
        case LateralSource(subquery=sub, alias=lat_alias):
            if not isinstance(sub, Select):
                raise TypeError(f"pg.lateral() expects a Select query, got {type(sub).__name__}")
            spec["table"] = ""
            spec["alias"] = lat_alias
            spec["lateral_subquery"] = compile_select(sub, search_path=search_path)
        case _:
            assert_never(j.target)
    match j.predicate:
        case UsingJoin(cols=ucols):
            spec["using_cols"] = list(ucols)
        case OnJoin(pairs=opairs):
            spec["on_pairs"] = list(opairs)
        case OnExprJoin(expr=oexpr):
            spec["on_expr"] = oexpr._rust
        case CrossJoin():
            pass
        case _:
            assert_never(j.predicate)
    return spec


def _distinct_spec(distinct: tuple[RustExpr, ...] | None) -> list[RustExpr] | None:
    return list(distinct) if distinct is not None else None


def _check_join_lint(stmt: Select[object]) -> None:
    if stmt._allow_seq_scan_reason is None:
        for j in stmt._joins:
            if j.lint_warning is not None:
                raise JoinLintError(j.lint_warning)


def compile_select[RetT](stmt: Select[RetT], *, search_path: str | None) -> RustCompiledQuery:
    _check_join_lint(stmt)

    use_user_filters = stmt._unfiltered_reason is None
    eff_filter = stmt._filter
    tbl: type[Table] | None = None
    match stmt._source:
        case TableSource(table=src_tbl, alias=table_alias):
            tbl = src_tbl
            schema = resolve_schema(tbl, search_path)
            table_name = tbl.__pg_table__
            eff_filter = and_filter(
                relation_filter(tbl, qualifier=table_alias, include_user_filters=use_user_filters),
                eff_filter,
            )
        case CteSource(name=cte_name):
            schema = None
            table_name = cte_name
            table_alias = None
        case ScalarSource():
            schema = None
            table_name = ""
            table_alias = None
        case _:
            assert_never(stmt._source)

    match stmt._projection:
        case AllTableCols():
            cols: list[tuple[str | None, str]] = (
                [
                    (table_alias or tbl.__pg_columns__[c].owner.__pg_table__, c)
                    for c in tbl.__pg_column_order__
                ]
                if tbl is not None
                else []
            )
            if tbl is not None and tbl.__pg_optimistic_lock__:
                cols.append((table_alias or tbl.__pg_table__, "xmin"))
            select_exprs: list[tuple[RustExpr, str | None]] | None = None
        case SelectedCols(cols=proj_cols):
            cols = list(proj_cols)
            select_exprs = None
        case SelectedExprs(exprs=proj_exprs):
            cols = []
            select_exprs = list(proj_exprs)
        case _:
            assert_never(stmt._projection)

    joins_spec = (
        [
            _compile_join_spec(j, search_path=search_path, include_user_filters=use_user_filters)
            for j in stmt._joins
        ]
        if stmt._joins
        else None
    )
    return RustCompiledQuery.compile_select(
        {
            "schema": schema,
            "table": table_name,
            "columns": cols,
            "joins": joins_spec,
            "filter": eff_filter._rust if eff_filter is not None else None,
            "order_by": stmt._order_by or None,
            "limit": stmt._limit,
            "tag": stmt._tag,
            "table_alias": table_alias,
            "select_exprs": select_exprs,
            "group_by": stmt._group_by or None,
            "having": stmt._having._rust if stmt._having is not None else None,
            "qualify": stmt._qualify._rust if stmt._qualify is not None else None,
            "for_lock": stmt._for_lock,
            "is_cte_ref": isinstance(stmt._source, CteSource),
            "distinct": _distinct_spec(stmt._distinct),
        }
    )


def exists[RetT](sub: Select[RetT]) -> Expr[bool]:
    """Build a typed PostgreSQL `EXISTS (SELECT ...)` predicate (E2)."""
    return Expr(RustExpr.exists(compile_select(sub, search_path=None), False))


def not_exists[RetT](sub: Select[RetT]) -> Expr[bool]:
    """Build a typed PostgreSQL `NOT EXISTS (SELECT ...)` predicate (E2)."""
    return Expr(RustExpr.exists(compile_select(sub, search_path=None), True))


def subquery[RetT](sub: Select[RetT], *, pg_type: str | None = None) -> Expr[PgValue]:
    """Build a typed PostgreSQL scalar subquery `(SELECT ...)` expression (E2)."""
    return Expr(RustExpr.scalar_subquery(compile_select(sub, search_path=None)), pg_type=pg_type)


def in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]:
    """Build a typed PostgreSQL `lhs IN (SELECT ...)` predicate (E2)."""
    lhs_rust = lhs._rust_col() if isinstance(lhs, ColBase) else lhs._rust
    return Expr(RustExpr.in_subquery(lhs_rust, compile_select(sub, search_path=None), False))


def not_in_subquery[RetT](lhs: ColBase | ExprBase, sub: Select[RetT]) -> Expr[bool]:
    """Build a typed PostgreSQL `lhs NOT IN (SELECT ...)` predicate (E2)."""
    lhs_rust = lhs._rust_col() if isinstance(lhs, ColBase) else lhs._rust
    return Expr(RustExpr.in_subquery(lhs_rust, compile_select(sub, search_path=None), True))
