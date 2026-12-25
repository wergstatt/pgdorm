"""Decorrelated 1-RTT CTE + columnar `array_agg` compiler for `Select.include(...)`."""

from collections.abc import Callable

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.model import ColBase, OrderSpec
from pgdorm.query._ast import Select
from pgdorm.query._clauses import (
    CteCompileSpec,
    CteSource,
    IncludeSpec,
    SelectCompileSpec,
    SelectedExprs,
    TableSource,
    is_decorrelatable_include,
)
from pgdorm.query._compile._compile_include_agg import (
    build_outer_joins,
    collect_fallback_includes,
)
from pgdorm.query._compile._compile_joins import _SelectCompiler

type _BaseSpecBuilder = Callable[[list[tuple[RustExpr, str | None]], bool], SelectCompileSpec]


def _pick_base_cte_name(stmt: Select[object], outer_quals: set[str]) -> str:
    used = set(outer_quals)
    for inc in stmt._includes:
        used.add(inc.lat_alias)
        used.add(inc.child.alias or inc.child.table.__pg_table__)
        if inc.through is not None:
            used.add(inc.through.alias or inc.through.table.__pg_table__)
    name = "_pgd_inc_base"
    idx = 1
    while name in used:
        name = f"_pgd_inc_base_{idx}"
        idx += 1
    return name


def _outer_qualifiers(root_src: TableSource, stmt: Select[object]) -> set[str]:
    quals: set[str] = {root_src.alias or root_src.table.__pg_table__}
    for j in stmt._joins:
        if isinstance(j.target, TableSource):
            quals.add(j.target.alias or j.target.table.__pg_table__)
        elif isinstance(j.target, CteSource):
            quals.add(j.target.name)
    return quals


def _outer_slot_from_include(
    inc: IncludeSpec, cname: str, *, is_decorr: bool
) -> tuple[RustExpr, str | None]:
    col_expr = RustExpr.column(cname, inc.lat_alias)
    if is_decorr and not inc.columnar:
        empty = RustExpr.func("jsonb_build_array", [])
        coal = RustExpr.func("coalesce", [col_expr, empty]).with_origin("semi_join_correlation")
        return (coal, None)
    return (col_expr, None)


class _BaseProjectionPlan:
    __slots__ = ("base_col_map", "base_exprs", "key_counter", "outer_cols", "outer_exprs")

    def __init__(
        self,
        *,
        base_exprs: list[tuple[RustExpr, str | None]],
        base_col_map: dict[tuple[str, str], str],
        outer_cols: list[tuple[str | None, str]],
        outer_exprs: list[tuple[RustExpr, str | None]] | None,
    ) -> None:
        self.base_exprs = base_exprs
        self.base_col_map = base_col_map
        self.outer_cols = outer_cols
        self.outer_exprs = outer_exprs
        self.key_counter = 0

    def ensure_base_col(self, qual: str, col: str, *, prefix: str, forbid_new: bool) -> str | None:
        if (existing := self.base_col_map.get((qual, col))) is not None:
            return existing
        if forbid_new:
            return None
        alias = f"{prefix}{self.key_counter}"
        self.key_counter += 1
        self.base_exprs.append((RustExpr.column(col, qual), alias))
        self.base_col_map[(qual, col)] = alias
        return alias


def _build_cols_projection_plan(
    cols: list[tuple[str | None, str]],
    *,
    base_name: str,
    root_qual: str,
    inc_by_alias: dict[str, IncludeSpec],
    decorr_aliases: set[str],
) -> _BaseProjectionPlan:
    base_exprs: list[tuple[RustExpr, str | None]] = []
    base_col_map: dict[tuple[str, str], str] = {}
    need_expr_outer = any(not inc_by_alias[a].columnar for a in decorr_aliases)
    outer_cols: list[tuple[str | None, str]] = []
    outer_exprs: list[tuple[RustExpr, str | None]] = []

    for qual, cname in cols:
        if qual is not None and (inc := inc_by_alias.get(qual)) is not None:
            if need_expr_outer:
                outer_exprs.append(
                    _outer_slot_from_include(inc, cname, is_decorr=qual in decorr_aliases)
                )
            else:
                outer_cols.append((qual, cname))
            continue
        eff_q = qual or root_qual
        b_alias = f"_c{len(base_exprs)}"
        base_exprs.append((RustExpr.column(cname, eff_q), b_alias))
        base_col_map.setdefault((eff_q, cname), b_alias)
        if need_expr_outer:
            outer_exprs.append((RustExpr.column(b_alias, base_name), None))
        else:
            outer_cols.append((base_name, b_alias))
    return _BaseProjectionPlan(
        base_exprs=base_exprs,
        base_col_map=base_col_map,
        outer_cols=outer_cols,
        outer_exprs=outer_exprs if need_expr_outer else None,
    )


def _match_include_expr(
    expr: RustExpr, out_alias: str | None, inc_by_alias: dict[str, IncludeSpec]
) -> tuple[IncludeSpec, str] | None:
    if out_alias is not None:
        return None
    ref_tbls = expr.referenced_tables()
    ref_cols = expr.referenced_columns()
    if len(ref_tbls) == 1 and len(ref_cols) == 1 and (inc := inc_by_alias.get(ref_tbls[0])):
        return inc, ref_cols[0]
    return None


def _build_exprs_projection_plan(
    stmt: Select[object],
    select_exprs: list[tuple[RustExpr, str | None]],
    *,
    base_name: str,
    root_qual: str,
    inc_by_alias: dict[str, IncludeSpec],
    decorr_aliases: set[str],
) -> _BaseProjectionPlan:
    base_exprs: list[tuple[RustExpr, str | None]] = []
    base_col_map: dict[tuple[str, str], str] = {}
    outer_exprs: list[tuple[RustExpr, str | None]] = []
    raw_items = stmt._projection.raw_items if isinstance(stmt._projection, SelectedExprs) else ()

    for idx, (expr, out_alias) in enumerate(select_exprs):
        if (hit := _match_include_expr(expr, out_alias, inc_by_alias)) is not None:
            inc, cname = hit
            outer_exprs.append(
                _outer_slot_from_include(inc, cname, is_decorr=inc.lat_alias in decorr_aliases)
            )
            continue
        b_alias = f"_c{len(base_exprs)}"
        base_exprs.append((expr, b_alias))
        if idx < len(raw_items) and isinstance(raw_items[idx], ColBase):
            col_item = raw_items[idx]
            assert isinstance(col_item, ColBase)
            base_col_map.setdefault((col_item.qualifier or root_qual, col_item.name), b_alias)
        outer_exprs.append((RustExpr.column(b_alias, base_name), out_alias))
    return _BaseProjectionPlan(
        base_exprs=base_exprs,
        base_col_map=base_col_map,
        outer_cols=[],
        outer_exprs=outer_exprs,
    )


def _collect_base_keys(
    includes: tuple[IncludeSpec, ...],
    plan: _BaseProjectionPlan,
    *,
    forbid_new: bool,
) -> dict[str, list[str]] | None:
    key_cols_by_inc: dict[str, list[str]] = {}
    for inc in includes:
        if not inc.correlation_pairs:
            continue
        mapped_keys: list[str] = []
        for oq, oc, _, _ in inc.correlation_pairs:
            bk = plan.ensure_base_col(oq, oc, prefix="_k", forbid_new=forbid_new)
            if bk is None:
                return None
            mapped_keys.append(bk)
        key_cols_by_inc[inc.lat_alias] = mapped_keys
    return key_cols_by_inc


def _remap_order_by(
    stmt: Select[object],
    plan: _BaseProjectionPlan,
    *,
    base_name: str,
    root_qual: str,
    forbid_new: bool,
) -> list[OrderSpec] | None:
    outer_ob: list[OrderSpec] = []
    for ob in stmt._order_by:
        if ob.expr is not None:
            if forbid_new:
                return None
            alias = f"_ob{plan.key_counter}"
            plan.key_counter += 1
            plan.base_exprs.append((ob.expr, alias))
            mapped = alias
        else:
            mapped = plan.ensure_base_col(
                ob.table or root_qual, ob.column, prefix="_ob", forbid_new=forbid_new
            )
            if mapped is None:
                return None
        outer_ob.append(
            OrderSpec(
                table=base_name,
                column=mapped,
                descending=ob.descending,
                nulls_first=ob.nulls_first,
                nulls_last=ob.nulls_last,
            )
        )
    return outer_ob


def compile_select_with_decorrelated_includes[RetT](
    stmt: Select[RetT],
    *,
    base_spec_fn: _BaseSpecBuilder,
    cols: list[tuple[str | None, str]],
    select_exprs: list[tuple[RustExpr, str | None]] | None,
    search_path: str | None,
    compile_select_fn: _SelectCompiler,
) -> RustCompiledQuery | None:
    """Lower decorrelatable `Select.include(...)` via materialized CTE + `= ANY(ARRAY(...))`."""
    decorr = [inc for inc in stmt._includes if is_decorrelatable_include(inc)]
    if not decorr:
        return None
    assert isinstance(stmt._source, TableSource)
    outer_quals = _outer_qualifiers(stmt._source, stmt)
    root_qual = stmt._source.alias or stmt._source.table.__pg_table__
    base_name = _pick_base_cte_name(stmt, outer_quals)
    inc_by_alias = {inc.lat_alias: inc for inc in stmt._includes}
    decorr_aliases = {inc.lat_alias for inc in decorr}
    is_plain_distinct = stmt._distinct is not None and len(stmt._distinct) == 0

    plan = (
        _build_cols_projection_plan(
            cols,
            base_name=base_name,
            root_qual=root_qual,
            inc_by_alias=inc_by_alias,
            decorr_aliases=decorr_aliases,
        )
        if select_exprs is None
        else _build_exprs_projection_plan(
            stmt,
            select_exprs,
            base_name=base_name,
            root_qual=root_qual,
            inc_by_alias=inc_by_alias,
            decorr_aliases=decorr_aliases,
        )
    )
    key_cols_by_inc = _collect_base_keys(stmt._includes, plan, forbid_new=is_plain_distinct)
    if key_cols_by_inc is None:
        return None
    outer_ob = _remap_order_by(
        stmt, plan, base_name=base_name, root_qual=root_qual, forbid_new=is_plain_distinct
    )
    if outer_ob is None:
        return None
    rewritten_fallbacks = collect_fallback_includes(
        stmt._includes, decorr_aliases, base_name, key_cols_by_inc, outer_quals
    )
    if rewritten_fallbacks is None:
        return None

    keep_base_order = stmt._limit is not None or stmt._offset is not None or bool(stmt._distinct)
    compiled_base = RustCompiledQuery.compile_select(base_spec_fn(plan.base_exprs, keep_base_order))
    outer_joins = build_outer_joins(
        stmt,
        decorr_aliases,
        base_name,
        key_cols_by_inc,
        rewritten_fallbacks,
        search_path=search_path,
        compile_select_fn=compile_select_fn,
    )
    outer_select = RustCompiledQuery.compile_select(
        SelectCompileSpec(
            table=base_name,
            is_cte_ref=True,
            columns=plan.outer_cols,
            select_exprs=plan.outer_exprs,
            joins=outer_joins,
            order_by=outer_ob or None,
        )
    )
    return RustCompiledQuery.compile_with_ctes(
        [CteCompileSpec(name=base_name, materialized=True, base=compiled_base)],
        outer_select,
        tag=stmt._tag,
    )
