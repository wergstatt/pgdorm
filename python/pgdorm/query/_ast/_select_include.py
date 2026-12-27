"""`Select.include(...)` AST resolution and validation helpers."""

from collections.abc import Mapping, Sequence

from pgdorm.model import (
    ExprBase,
    OrderSpec,
    QueryBuildError,
    TableAlias,
    TypeTableAlias,
    coerce_bool_predicate,
)
from pgdorm.query._ast._joins import IncludeSpec, ResolvedJoinPair, resolve_fk_join
from pgdorm.query._ast._select_helpers import normalize_order_items
from pgdorm.query._ast._sources import AnyTableLike, is_concrete_table, source_alias_name
from pgdorm.query._clauses import JoinLintError


def _resolve_include_parent_pair(
    existing_tables: Sequence[tuple[str, AnyTableLike]],
    target: AnyTableLike,
    *,
    via: object,
) -> ResolvedJoinPair:
    if via is None and len(existing_tables) > 1:
        try:
            return resolve_fk_join(existing_tables[:1], target)
        except JoinLintError:
            pass
    return resolve_fk_join(existing_tables, target, via=via)  # ty: ignore[invalid-argument-type]


def resolve_include_spec(
    existing_tables: Sequence[tuple[str, AnyTableLike]],
    existing_aliases: set[str],
    existing_includes: Sequence[IncludeSpec],
    target: object,
    *,
    opts: Mapping[str, object],
) -> IncludeSpec:
    """Validate and resolve a `Select.include(...)` 1:N or M:N specification."""
    if not is_concrete_table(target):
        raise TypeError(
            f"include() expects a pg.Table or pg.TypeTable, got {type(target).__name__}"
        )
    alias = opts.get("alias")
    through = opts.get("through")
    via = opts.get("via")
    on = opts.get("on")
    where = opts.get("where")
    order_by = opts.get("order_by")
    limit_raw = opts.get("limit")
    limit = limit_raw if isinstance(limit_raw, int) else None
    target_tbl_like: AnyTableLike = target  # ty: ignore[invalid-assignment]
    inc_alias = _validate_include_alias(
        target_tbl_like, alias if isinstance(alias, str) else None, existing_includes
    )
    _validate_include_args(
        target_tbl_like,
        existing_aliases,
        through=through,
        on=on,
        order_by=order_by,
        limit=limit_raw,
    )
    where_expr = (
        coerce_bool_predicate(where, context="include(where=...)") if where is not None else None
    )
    order_specs = _normalize_include_order(order_by)
    if on is not None:
        return IncludeSpec(
            target=target_tbl_like,
            alias=inc_alias,
            on_expr=coerce_bool_predicate(on, context="include(on=...)"),
            where_expr=where_expr,
            order_by=order_specs,
            limit=limit,
        )
    if through is not None:
        through_like: AnyTableLike = through  # ty: ignore[invalid-assignment]
        p_pair = _resolve_include_parent_pair(existing_tables, through_like, via=via)
        t_pair = resolve_fk_join([(source_alias_name(through_like), through_like)], target_tbl_like)
        return IncludeSpec(
            target=target_tbl_like,
            alias=inc_alias,
            through=through_like,
            where_expr=where_expr,
            order_by=order_specs,
            limit=limit,
            parent_alias=p_pair.left_alias,
            parent_cols=p_pair.left_cols,
            through_parent_cols=p_pair.right_cols,
            through_child_cols=t_pair.left_cols,
            through_target_cols=t_pair.right_cols,
            fk_table=p_pair.fk_table,
            fk_cols=p_pair.fk_cols,
            fk_auto_index=p_pair.fk_auto_index,
        )
    pair = resolve_fk_join(existing_tables, target_tbl_like, via=via)  # ty: ignore[invalid-argument-type]
    return IncludeSpec(
        target=target_tbl_like,
        alias=inc_alias,
        where_expr=where_expr,
        order_by=order_specs,
        limit=limit,
        parent_alias=pair.left_alias,
        parent_cols=pair.left_cols,
        child_cols=pair.right_cols,
        fk_table=pair.fk_table,
        fk_cols=pair.fk_cols,
        fk_auto_index=pair.fk_auto_index,
    )


def _validate_include_alias(
    target: AnyTableLike,
    alias: str | None,
    existing_includes: Sequence[IncludeSpec],
) -> str:
    if alias is not None:
        if not isinstance(alias, str) or not alias.strip():
            raise QueryBuildError("Select.include() requires a non-empty alias")
        inc_alias = alias.strip()
    else:
        inc_alias = source_alias_name(target)
    if any(inc.alias == inc_alias for inc in existing_includes):
        raise QueryBuildError(f"Duplicate Select.include() alias {inc_alias!r}")
    return inc_alias


def _validate_include_args(
    target: AnyTableLike,
    existing_aliases: set[str],
    *,
    through: object | None,
    on: object | None,
    order_by: object | None,
    limit: object | None,
) -> None:
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise QueryBuildError("Select.include(limit=...) requires a non-negative integer")
        if order_by is None:
            raise QueryBuildError("Select.include(limit=...) requires explicit order_by=")
    if through is not None and on is not None:
        raise QueryBuildError("Select.include() cannot combine through= with on=")
    if source_alias_name(target) in existing_aliases and not isinstance(
        target, (TableAlias, TypeTableAlias)
    ):
        raise QueryBuildError(
            f"Self-include on '{source_alias_name(target)}' requires Table.alias(...)"
        )
    if through is not None:
        if not is_concrete_table(through):
            raise TypeError(
                f"include(through=...) expects a pg.Table, got {type(through).__name__}"
            )
        if source_alias_name(through) in existing_aliases:
            raise QueryBuildError(
                f"through={source_alias_name(through)!r} is already part of the outer query"
            )


def _normalize_include_order(order_by: object | None) -> tuple[OrderSpec, ...]:
    if order_by is None:
        return ()
    if isinstance(order_by, (OrderSpec, ExprBase)):
        return normalize_order_items((order_by,), label="include(order_by=...)")
    if isinstance(order_by, Sequence) and not isinstance(order_by, (str, bytes)):
        return normalize_order_items(order_by, label="include(order_by=...)")
    raise QueryBuildError(
        f"include(order_by=...) expects OrderSpec/Expr or sequence, got {type(order_by).__name__}"
    )
