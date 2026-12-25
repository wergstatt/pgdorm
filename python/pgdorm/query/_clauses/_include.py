from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import JoinKind
from pgdorm.model import (
    AnyTable,
    BoolPredicate,
    ColBase,
    Expr,
    ExprBase,
    OrderSpec,
    QueryBuildError,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._clauses._join_resolve import (
    has_fk_relation,
    resolve_join,
)
from pgdorm.query._clauses._joins import (
    FromSource,
    IncludeSpec,
    JoinSpec,
    OnJoin,
    TableSource,
    normalize_order_spec,
    opt_bool_pred,
    pairs_expr,
)
from pgdorm.query._clauses._lateral import (
    _existing_table_qualifiers,
    existing_tables,
)

type IncludeOrderBy = (
    OrderSpec | ColBase | ExprBase | Sequence[OrderSpec | ColBase | ExprBase] | None
)


@dataclass(frozen=True, kw_only=True, slots=True)
class IncludeOptions:
    alias: str | None = None
    through: type[Table] | None = None
    on: BoolPredicate | None = None
    where: BoolPredicate | None = None
    order_by: IncludeOrderBy = None
    limit: int | None = None


def _normalize_include_order(order_by: IncludeOrderBy) -> tuple[OrderSpec, ...]:
    if order_by is None:
        return ()
    items = (order_by,) if isinstance(order_by, (OrderSpec, ColBase, ExprBase)) else tuple(order_by)
    return tuple(normalize_order_spec(o) for o in items)


def _validate_include_args(
    source: FromSource,
    existing_includes: tuple[IncludeSpec, ...],
    child_table: AnyTable,
    opts: IncludeOptions,
) -> tuple[TableSource, AnyTable, str | None, str, str]:
    if not isinstance(source, TableSource):
        raise QueryBuildError("Select.include(...) requires a Table-rooted Select query")
    if getattr(child_table, "__pg_is_cte__", False) or not hasattr(child_table, "__pg_table__"):
        raise TypeError("Select.include(...) expects a pg.Table or pg.TypeTable class")
    if opts.alias is not None and not opts.alias.strip():
        raise QueryBuildError("Select.include(..., alias=...) requires a non-empty alias")
    if opts.limit is not None and (
        isinstance(opts.limit, bool) or not isinstance(opts.limit, int) or opts.limit < 0
    ):
        raise QueryBuildError(
            f"Select.include(..., limit=...) requires a non-negative integer, got {opts.limit!r}"
        )
    if opts.limit is not None and not _normalize_include_order(opts.order_by):
        raise QueryBuildError(
            "Select.include(..., limit=...) requires explicit order_by=... for deterministic rows"
        )
    if opts.through is not None and opts.on is not None:
        raise QueryBuildError("Select.include(...) cannot combine through= with on=")
    child_base, tbl_alias = unwrap_table_alias(child_table)
    inc_name = opts.alias or tbl_alias or child_base.__pg_table__
    lat_alias = f"_inc_{inc_name}"
    if any(inc.lat_alias == lat_alias for inc in existing_includes):
        raise QueryBuildError(
            f"Duplicate Select.include(...) alias {inc_name!r}; pass alias=... to disambiguate"
        )
    return source, child_base, tbl_alias, inc_name, lat_alias


def _resolve_include_hop1(
    source: TableSource, joins: tuple[JoinSpec, ...], target: AnyTable
) -> JoinSpec:
    root_tbl = source.table if source.alias is None else source.table.alias(source.alias)
    candidates = (
        (root_tbl,) if has_fk_relation((root_tbl,), target) else existing_tables(source, joins)
    )
    return resolve_join(
        candidates,
        target,
        kind=JoinKind.INNER,
        via=None,
        require_using=False,
        prefer_using=False,
    )


def _resolve_include_direct(
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    child_table: AnyTable,
    on: Expr[bool] | None,
) -> tuple[Expr[bool], tuple[tuple[str, str, str, str], ...], str | None]:
    if on is not None:
        return on, (), None
    spec = _resolve_include_hop1(source, joins, child_table)
    assert isinstance(spec.predicate, OnJoin)
    corr = pairs_expr(spec.predicate.pairs)
    return (
        Expr[bool](corr._rust.with_origin("semi_join_correlation")),
        spec.predicate.pairs,
        spec.lint_warning,
    )


def _resolve_include_through(
    source: TableSource,
    joins: tuple[JoinSpec, ...],
    child_table: AnyTable,
    through: type[Table],
    outer_quals: set[str],
) -> tuple[TableSource, JoinSpec, Expr[bool], tuple[tuple[str, str, str, str], ...], str | None]:
    if getattr(through, "__pg_is_cte__", False) or not hasattr(through, "__pg_table__"):
        raise TypeError("Select.include(..., through=...) expects a pg.Table class")
    bridge_base, bridge_alias = unwrap_table_alias(through)
    bridge_qual = bridge_alias or bridge_base.__pg_table__
    if bridge_qual in outer_quals:
        raise QueryBuildError(
            f"through table {bridge_qual!r} is already part of the outer query; "
            "pass Table.alias(...) to disambiguate"
        )
    hop1 = _resolve_include_hop1(source, joins, through)
    assert isinstance(hop1.predicate, OnJoin)
    hop2 = resolve_join(
        (through,),
        child_table,
        kind=JoinKind.INNER,
        via=None,
        require_using=False,
        prefer_using=True,
    )
    corr = pairs_expr(hop1.predicate.pairs)
    return (
        TableSource(table=bridge_base, alias=bridge_alias),
        hop2,
        Expr[bool](corr._rust.with_origin("semi_join_correlation")),
        hop1.predicate.pairs,
        hop1.lint_warning or hop2.lint_warning,
    )


def build_include_spec(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    existing_includes: tuple[IncludeSpec, ...],
    child_table: AnyTable,
    opts: IncludeOptions,
) -> IncludeSpec:
    src, child_base, tbl_alias, inc_name, lat_alias = _validate_include_args(
        source, existing_includes, child_table, opts
    )
    outer_quals = _existing_table_qualifiers(src, joins)
    child_qual = tbl_alias or child_base.__pg_table__
    if child_qual in outer_quals:
        raise QueryBuildError(
            f"Self Select.include(...) on {child_qual!r} requires Table.alias(...)"
        )
    if opts.through is not None:
        through_src, through_join, corr, corr_pairs, lint_msg = _resolve_include_through(
            src, joins, child_table, opts.through, outer_quals
        )
    else:
        through_src, through_join = None, None
        on_expr = opt_bool_pred(opts.on, context="Select.include(on=...)")
        corr, corr_pairs, lint_msg = _resolve_include_direct(src, joins, child_table, on_expr)
    return IncludeSpec(
        name=inc_name,
        lat_alias=lat_alias,
        child=TableSource(table=child_base, alias=tbl_alias),
        correlation=corr,
        correlation_pairs=corr_pairs,
        through=through_src,
        through_join=through_join,
        where=opt_bool_pred(opts.where, context="Select.include(where=...)"),
        order_by=_normalize_include_order(opts.order_by),
        limit=opts.limit,
        lint_warning=lint_msg,
    )


def _is_numeric_pg_type(pg_type: str) -> bool:
    return pg_type == "numeric" or (pg_type.startswith("numeric(") and pg_type.endswith(")"))


def build_include_row_expr(inc: IncludeSpec) -> ExprBase:
    """Build positional `jsonb_build_array(...)` casting `numeric` columns to `TEXT`."""
    tbl = inc.child.table
    alias = inc.child.alias
    default_cols = (
        (*tbl.__pg_column_order__, "xmin")
        if tbl.__pg_optimistic_lock__
        else tbl.__pg_column_order__
    )
    cols = inc.projected_cols if inc.projected_cols is not None else default_cols
    args: list[RustExpr] = []
    qual = alias or tbl.__pg_table__
    for cname in cols:
        col_expr = RustExpr.column(cname, qual)
        if cname != "xmin":
            col = tbl.__pg_columns__[cname]
            if col.pg_type.endswith("[]") and _is_numeric_pg_type(col.pg_type[:-2]):
                col_expr = RustExpr.cast(col_expr, "text[]")
            elif _is_numeric_pg_type(col.pg_type):
                col_expr = RustExpr.cast(col_expr, "text")
        args.append(col_expr)
    return Expr(RustExpr.func("jsonb_build_array", args), pg_type="jsonb")
