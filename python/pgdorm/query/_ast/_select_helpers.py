"""Validation and resolution helpers for `Select` joins, seek, temporal joins, and includes."""

from collections.abc import Sequence

from pgdorm.enums import JoinKind, LateralJoinKind
from pgdorm.model import (
    ColBase,
    CompareNode,
    Expr,
    ExprBase,
    OrderSpec,
    ParamRef,
    QueryBuildError,
    Table,
    TableInfo,
    TypeTable,
    UntypedParamRef,
    and_,
    coerce_bool_predicate,
)
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
    SemiAntiJoinSpec,
    is_cols_indexed_btree,
    resolve_fk_join,
)
from pgdorm.query._ast._sources import (
    AnyCte,
    AnyTableLike,
    Cte,
    CteRef,
    Executable,
    RecursiveCte,
    SelectSource,
    StmtChildren,
    WriteCte,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import GroupByItem, JoinLintError


def normalize_order_items(
    items: Sequence[object], *, label: str = "order_by(...)"
) -> tuple[OrderSpec, ...]:
    """Validate and normalize `.order_by(...)` arguments into `OrderSpec` tuples."""
    out: list[OrderSpec] = []
    for item in items:
        if isinstance(item, OrderSpec):
            out.append(item)
        elif isinstance(item, ExprBase):
            out.append(OrderSpec(expr=item, descending=False))
        else:
            raise QueryBuildError(
                f"{label} expects OrderSpec or Expr/Col items, got {type(item).__name__}"
            )
    return tuple(out)


def check_duplicate_alias(
    existing_aliases: set[str],
    new_alias: str,
    *,
    hint: str = "",
) -> None:
    """Reject duplicate FROM/JOIN relation aliases eagerly."""
    if new_alias in existing_aliases:
        suffix = f" ({hint})" if hint else ""
        raise QueryBuildError(
            f"Duplicate join alias {new_alias!r} is already part of this query{suffix}"
        )


def check_target_not_duplicate_table(
    existing_aliases: set[str],
    target: AnyTableLike,
    *,
    context: str,
) -> None:
    """Reject self-joins or repeated table joins lacking `Table.alias(...)`."""
    alias = source_alias_name(target)
    if alias in existing_aliases:
        raise QueryBuildError(
            f"{context}: '{alias}' is already part of this query; self-joins and repeated "
            f"tables requires Table.alias(...)"
        )


def _has_not_null_unique_key(tbl: type[Table | TypeTable], order_col_names: set[str]) -> bool:
    meta = tbl.__pg_meta__
    if meta.pk_order and set(meta.pk_order).issubset(order_col_names):
        return True
    t_cols = meta.columns
    for col_name, col_obj in t_cols.items():
        if col_name in order_col_names and col_obj.unique and not col_obj.nullable:
            return True
    for uq in meta.resolved_uniques:
        if (
            uq.columns
            and set(uq.columns).issubset(order_col_names)
            and all((c_obj := t_cols.get(c)) is not None and not c_obj.nullable for c in uq.columns)
        ):
            return True
    return False


def outer_join_nullified_aliases(
    source: SelectSource | None,
    joins: Sequence[JoinSpec],
    laterals: Sequence[LateralJoinSpec] = (),
    asof_joins: Sequence[AsofJoinSpec] = (),
    knn_joins: Sequence[KnnJoinSpec] = (),
) -> frozenset[str]:
    """Return relation aliases whose columns can become NULL due to outer joins."""
    if source is None:
        return frozenset()
    seen_left: set[str] = {source_alias_name(source)}
    nullified: set[str] = set()
    for j in joins:
        r_alias = source_alias_name(j.target)
        if j.kind is JoinKind.LEFT:
            nullified.add(r_alias)
        elif j.kind is JoinKind.RIGHT:
            nullified.update(seen_left)
        elif j.kind is JoinKind.FULL:
            nullified.update(seen_left)
            nullified.add(r_alias)
        seen_left.add(r_alias)
    for lat in laterals:
        if lat.kind is LateralJoinKind.LEFT:
            nullified.add(lat.source.alias_name)
    for af in asof_joins:
        if af.kind is LateralJoinKind.LEFT:
            nullified.add(source_alias_name(af.target))
    for kn in knn_joins:
        if kn.kind is LateralJoinKind.LEFT:
            nullified.add(source_alias_name(kn.target))
    return frozenset(nullified)


def is_seek_col_nullable(col: ColBase, nullified_aliases: frozenset[str]) -> bool:
    """Return True if `col` can be SQL NULL in this query (declared nullable or outer-joined)."""
    if col.nullable:
        return True
    if not nullified_aliases:
        return False
    alias = col.table_alias
    if alias is None and col.owner is not None:
        alias = source_alias_name(col.owner)
    return alias in nullified_aliases


def _seek_available_tables(root: object, joins: Sequence[JoinSpec]) -> set[type[Table | TypeTable]]:
    tbls: set[type[Table | TypeTable]] = set()
    if is_concrete_table(root):
        tbls.add(unwrap_table_cls(root))
    for j in joins:
        if is_concrete_table(j.target):
            tbls.add(unwrap_table_cls(j.target))
    return tbls


def _check_one_seek_col(
    avail_tables: set[type[Table | TypeTable]],
    spec: OrderSpec,
    val: object,
    nullified_aliases: frozenset[str],
) -> None:
    if not isinstance(spec.expr, ColBase):
        raise QueryBuildError("seek_after/seek_before only supports column ORDER BY expressions")
    col = spec.expr
    if col.owner is not None and not any(issubclass(t, col.owner) for t in avail_tables):
        raise QueryBuildError(
            f"seek_after/seek_before could not resolve ORDER BY column '{col.name}'"
        )
    if not is_seek_col_nullable(col, nullified_aliases):
        if val is None:
            raise QueryBuildError(
                f"seek cursor value for non-null column '{col.name}' cannot be None"
            )
        return
    if not spec.nulls_first and not spec.nulls_last:
        raise QueryBuildError(
            f"seek on nullable column '{col.name}' requires explicit "
            "nulls_first=True or nulls_last=True"
        )
    if isinstance(val, (ParamRef, UntypedParamRef)):
        raise QueryBuildError(f"seek on nullable column '{col.name}' cannot bind pg.param(...)")


def _check_terminal_null_seek(
    order_by: tuple[OrderSpec, ...], values: tuple[object, ...], *, before: bool
) -> None:
    spec, val = order_by[-1], values[-1]
    if val is not None or not isinstance(spec.expr, ColBase):
        return
    nulls_come_after = (spec.nulls_last and not before) or (spec.nulls_first and before)
    if nulls_come_after:
        raise QueryBuildError(
            f"Cannot seek past NULL on terminal ORDER BY column '{spec.expr.name}'"
        )


def _validate_seek_order_cols(
    root: object,
    joins: Sequence[JoinSpec],
    order_by: tuple[OrderSpec, ...],
    values: tuple[object, ...],
    nullified_aliases: frozenset[str],
) -> None:
    if len(values) != len(order_by):
        raise QueryBuildError(f"seek expects {len(order_by)} cursor value(s), got {len(values)}")
    avail_tables = _seek_available_tables(root, joins)
    for spec, val in zip(order_by, values, strict=True):
        _check_one_seek_col(avail_tables, spec, val, nullified_aliases)


def _check_root_seek_uniqueness(
    root: object,
    order_by: tuple[OrderSpec, ...],
    group_by: tuple[GroupByItem | ExprBase, ...],
) -> None:
    if not is_concrete_table(root):
        return
    tbl = unwrap_table_cls(root)
    order_col_names = _extract_plain_order_col_names(order_by)
    if group_by:
        gb_names = _extract_plain_group_by_names(group_by)
        if gb_names is not None and gb_names.issubset(order_col_names):
            return
        raise QueryBuildError(
            "seek_after/seek_before requires a unique tie-breaker covering GROUP BY columns "
            "(or pass allow_non_unique_reason=...)"
        )
    if not _has_not_null_unique_key(tbl, order_col_names):
        raise QueryBuildError(
            f"seek_after/seek_before on {tbl.__name__} requires a unique tie-breaker in "
            ".order_by(...) (e.g. primary key or NOT NULL UNIQUE columns), "
            "or pass allow_non_unique_reason=..."
        )


def validate_seek_uniqueness(
    root: SelectSource | None,
    order_by: tuple[OrderSpec, ...],
    group_by: tuple[GroupByItem | ExprBase, ...],
    *,
    joins: Sequence[JoinSpec] = (),
    values: tuple[object, ...] = (),
    before: bool = False,
    allow_non_unique_reason: str | None,
    nullified_aliases: frozenset[str] | None = None,
) -> None:
    """Enforce that `.seek_after`/`.seek_before` orders by a unique tie-breaker."""
    if not order_by:
        raise QueryBuildError("seek_after/seek_before requires .order_by(...)")
    eff_nullified = (
        outer_join_nullified_aliases(root, joins)
        if nullified_aliases is None
        else nullified_aliases
    )
    _validate_seek_order_cols(root, joins, order_by, values, eff_nullified)
    if allow_non_unique_reason is not None:
        if not isinstance(allow_non_unique_reason, str) or not allow_non_unique_reason.strip():
            raise QueryBuildError("allow_non_unique_reason requires a non-empty reason")
    else:
        _check_root_seek_uniqueness(root, order_by, group_by)
    _check_terminal_null_seek(order_by, values, before=before)


def _extract_plain_order_col_names(order_by: Sequence[OrderSpec]) -> set[str]:
    names: set[str] = set()
    for spec in order_by:
        if isinstance(spec.expr, ColBase):
            names.add(spec.expr.name)
    return names


def _extract_plain_group_by_names(
    group_by: Sequence[GroupByItem | ExprBase],
) -> set[str] | None:
    names: set[str] = set()
    for item in group_by:
        if isinstance(item, ColBase):
            names.add(item.name)
        else:
            return None
    return names


def resolve_temporal_by_pairs(
    existing_tables: Sequence[tuple[str, AnyTableLike]],
    target: AnyTableLike,
    *,
    by: tuple[ExprBase, ColBase] | Sequence[tuple[ExprBase, ColBase]] | None,
    via: ColBase | Sequence[ColBase] | None,
    on_at: tuple[ExprBase, ColBase],
) -> tuple[tuple[ExprBase, ColBase], ...]:
    """Validate and resolve `by=` / `via=` / auto-FK partition keys for `asof_join`/`knn_join`."""
    target_tbl = unwrap_table_cls(target)
    if by is not None and via is not None:
        raise QueryBuildError("Cannot combine by= with via= on temporal join")
    _, right_at = on_at
    if not isinstance(right_at, ColBase) or right_at.owner is not target_tbl:
        raise QueryBuildError(
            f"on_at right column must belong to target table {target_tbl.__name__}"
        )
    if by is not None:
        return _normalize_by_pairs(by, target_tbl)
    # Auto-FK or explicit via=
    try:
        pair = resolve_fk_join(existing_tables, target, via=via)
    except JoinLintError as exc:
        if via is not None or "ambiguous" in str(exc).lower():
            raise
        return ()
    # Build (left_col, right_col) pairs
    left_src = next(src for alias, src in existing_tables if alias == pair.left_alias)
    left_cols = TableInfo.of(left_src).columns
    target_cols = TableInfo.of(target).columns
    out: list[tuple[ExprBase, ColBase]] = [
        (left_cols[lcol_name], target_cols[rcol_name])
        for lcol_name, rcol_name in zip(pair.left_cols, pair.right_cols, strict=True)
    ]
    return tuple(out)


def _normalize_by_pairs(
    by: tuple[ExprBase, ColBase] | Sequence[tuple[ExprBase, ColBase]],
    target_tbl: type[Table | TypeTable],
) -> tuple[tuple[ExprBase, ColBase], ...]:
    if (
        isinstance(by, tuple)
        and len(by) == 2
        and isinstance(by[0], ExprBase)
        and isinstance(by[1], ColBase)
    ):
        raw_pairs: Sequence[tuple[ExprBase, ColBase]] = (by,)
    elif isinstance(by, Sequence) and not isinstance(by, (str, bytes)):
        if len(by) == 0:
            raise QueryBuildError("by= sequence must not be empty")
        raw_pairs = by
    else:
        raise TypeError("by= expects a (left_expr, right_col) pair or sequence of pairs")
    out: list[tuple[ExprBase, ColBase]] = []
    for pair in raw_pairs:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise TypeError("Each by= entry must be a (left_expr, right_col) 2-tuple")
        l_expr, r_col = pair
        if not isinstance(r_col, ColBase) or r_col.owner is not target_tbl:
            raise QueryBuildError(
                f"by= right column must belong to target table {target_tbl.__name__}"
            )
        out.append((l_expr, r_col))
    return tuple(out)


def lint_temporal_index(
    target: AnyTableLike,
    by_pairs: Sequence[tuple[ExprBase, ColBase]],
    on_at_right: ColBase,
    *,
    allow_seq_scan: bool,
) -> None:
    """Enforce composite B-tree index `(by_cols..., on_at_right)` on `asof_join`/`knn_join`."""
    if allow_seq_scan:
        return
    target_tbl = unwrap_table_cls(target)
    needed = (*tuple(rcol.name for _, rcol in by_pairs), on_at_right.name)
    if not is_cols_indexed_btree(target_tbl, needed, auto_index=False):
        cols_s = ", ".join(needed)
        raise JoinLintError(
            f"Temporal join on {target_tbl.__name__} requires a composite B-tree index on "
            f"({cols_s}); add pg.Index({cols_s}) or call .allow_seq_scan(reason=...)"
        )


def _resolve_cte_on_arg(cte_obj: AnyCte, on: object) -> ExprBase:
    if isinstance(on, (str, bytes)):
        raise TypeError("Select.join_cte(on=...) expects a predicate or sequence of pairs")
    if isinstance(on, ExprBase):
        return coerce_bool_predicate(on, context="join_cte(on=...)")
    if isinstance(on, Sequence):
        if not on:
            raise QueryBuildError("join_cte(on=[...]) requires at least one column pair")
        return _and_all([_build_cte_pair_eq(cte_obj, lp, rp) for lp, rp in on])
    raise TypeError("Select.join_cte(on=...) expects a predicate or sequence of pairs")


def _resolve_cte_pos_args(cte_obj: AnyCte, left_col: object, right_col: object) -> ExprBase:
    if left_col is None or right_col is None:
        raise QueryBuildError("join_cte() requires (left_col, right_col) or on=...")
    left_seq = left_col if isinstance(left_col, tuple) else (left_col,)
    right_seq = right_col if isinstance(right_col, tuple) else (right_col,)
    if not left_seq or len(left_seq) != len(right_seq):
        raise QueryBuildError("join_cte() left and right column tuples must be non-empty and equal")
    return _and_all(
        [_build_cte_pair_eq(cte_obj, lp, rp) for lp, rp in zip(left_seq, right_seq, strict=True)]
    )


def resolve_cte_join_on(
    cte_obj: AnyCte,
    left_col: object,
    right_col: object,
    on: object,
    kind: JoinKind,
) -> ExprBase | None:
    """Validate and resolve `Select.join_cte(...)` predicate forms."""
    if not isinstance(cte_obj, (Cte, WriteCte, RecursiveCte, CteRef)):
        raise TypeError(f"join_cte() expects a Cte or CteRef, got {type(cte_obj).__name__}")
    has_pos = left_col is not None or right_col is not None
    if kind is JoinKind.CROSS:
        if has_pos or on is not None:
            raise QueryBuildError("CROSS JOIN cannot specify join columns or on=")
        return None
    if has_pos and on is not None:
        raise QueryBuildError("join_cte() accepts positional columns OR on=, not both")
    if on is not None:
        return _resolve_cte_on_arg(cte_obj, on)
    return _resolve_cte_pos_args(cte_obj, left_col, right_col)


def _build_cte_pair_eq(cte_obj: AnyCte, left_item: object, right_item: object) -> Expr[bool]:
    if not isinstance(left_item, (ColBase, ExprBase)) or (
        isinstance(left_item, ExprBase) and type(left_item.node).__name__ != "ColNode"
    ):
        raise TypeError(f"Unsupported left join column in join_cte(): {left_item!r}")
    if isinstance(right_item, str):
        if not right_item.strip():
            raise TypeError("Unsupported right join column in join_cte(): empty string")
        r_expr: ExprBase = cte_obj.col(right_item)
    elif (
        isinstance(right_item, (ColBase, ExprBase)) and type(right_item.node).__name__ == "ColNode"
    ):
        r_expr = right_item
    else:
        raise TypeError(f"Unsupported right join column in join_cte(): {right_item!r}")
    assert isinstance(left_item, (ColBase, ExprBase))
    return Expr(CompareNode(op="=", left=left_item.node, right=r_expr.node), pg_type="bool")


def _and_all(preds: Sequence[Expr[bool]]) -> Expr[bool]:
    return and_(preds[0], *preds[1:])


def track_uncoalesced_cols(
    root: object,
    joins: Sequence[JoinSpec],
) -> set[str]:
    """Track column names present on >= 2 joined tables without USING coalescing."""
    counts: dict[str, int] = {}
    if is_concrete_table(root):
        for cname in unwrap_table_cls(root).__pg_meta__.columns:
            counts[cname] = counts.get(cname, 0) + 1
    for j in joins:
        if not is_concrete_table(j.target):
            continue
        using_set = set(j.using_cols)
        if j.resolved_pair and j.resolved_pair.use_using:
            using_set.update(j.resolved_pair.right_cols)
        for cname in unwrap_table_cls(j.target).__pg_meta__.columns:
            if cname not in using_set:
                counts[cname] = counts.get(cname, 0) + 1
    return {cname for cname, cnt in counts.items() if cnt >= 2}


def _collect_include_children(
    inc: IncludeSpec,
    sources: list[object],
    exprs: list[object],
) -> None:
    if inc.through is not None:
        sources.append(inc.through)
    sources.append(inc.target)
    if inc.on_expr is not None:
        exprs.append(inc.on_expr)
    if inc.where_expr is not None:
        exprs.append(inc.where_expr)
    exprs.extend(inc.order_by)
    for child in inc.children:
        _collect_include_children(child, sources, exprs)


def _append_temporal_and_include_children(
    asof_joins: Sequence[AsofJoinSpec],
    knn_joins: Sequence[KnnJoinSpec],
    includes: Sequence[IncludeSpec],
    sources: list[object],
    exprs: list[object],
) -> None:
    for spec in (*asof_joins, *knn_joins):
        sources.append(spec.target)
        exprs.append(spec.on_at_left)
        exprs.extend(left_e for left_e, _ in spec.by_pairs)
        if spec.where_expr is not None:
            exprs.append(spec.where_expr)
    for inc in includes:
        _collect_include_children(inc, sources, exprs)


def collect_select_join_children(
    joins: Sequence[JoinSpec],
    laterals: Sequence[LateralJoinSpec],
    semi_anti_joins: Sequence[SemiAntiJoinSpec],
    asof_joins: Sequence[AsofJoinSpec],
    knn_joins: Sequence[KnnJoinSpec],
    includes: Sequence[IncludeSpec],
) -> StmtChildren:
    """Collect sources, nested statements, and expressions from `Select` join/include specs."""
    sources: list[object] = []
    stmts: list[Executable[object]] = []
    exprs: list[object] = []
    for j in joins:
        sources.append(j.target)
        if j.on_expr is not None:
            exprs.append(j.on_expr)
    for lat in laterals:
        stmts.append(lat.source.query)
        if lat.on_expr is not None:
            exprs.append(lat.on_expr)
    for sa in semi_anti_joins:
        sources.append(sa.target)
        if sa.where_expr is not None:
            exprs.append(sa.where_expr)
        if sa.on_expr is not None:
            exprs.append(sa.on_expr)
    _append_temporal_and_include_children(asof_joins, knn_joins, includes, sources, exprs)
    return StmtChildren(sources=tuple(sources), stmts=tuple(stmts), exprs=tuple(exprs))
