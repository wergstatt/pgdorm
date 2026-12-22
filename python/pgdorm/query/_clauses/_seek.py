from collections.abc import Sequence
from typing import Literal

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import GroupByKind
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    OrderSpec,
    ParamRefBase,
    PgValue,
    QueryBuildError,
)
from pgdorm.query._clauses._funcs import GroupBySpec
from pgdorm.query._clauses._joins import (
    FromSource,
    JoinSpec,
    TableSource,
)

type SeekCursorVal = PgValue | ParamRefBase


def _collect_seek_cols(
    source: FromSource, joins: tuple[JoinSpec, ...]
) -> dict[tuple[str | None, str], ColBase]:
    by_qual_col: dict[tuple[str | None, str], ColBase] = {}
    for src in (source, *(j.target for j in joins)):
        if not isinstance(src, TableSource):
            continue
        tbl, alias = src.table, src.alias
        qual = alias or tbl.__pg_table__
        for cname in tbl.__pg_column_order__:
            col = tbl.__pg_columns__[cname]
            bound = col._with_alias(qual) if qual != col.qualifier else col
            by_qual_col[(qual, cname)] = bound
            if src is source:
                by_qual_col.setdefault((None, cname), bound)
    return by_qual_col


def _validate_seek_key(
    col_map: dict[tuple[str | None, str], ColBase],
    ob: OrderSpec,
    val: SeekCursorVal,
    method: str,
) -> tuple[ColBase, OrderSpec, SeekCursorVal]:
    if ob.expr is not None or not ob.column:
        raise QueryBuildError(
            f"Select.{method}(...) only supports column ORDER BY keys, not expressions"
        )
    col = col_map.get((ob.table, ob.column))
    if col is None:
        raise QueryBuildError(
            f"Select.{method}(...) could not resolve ORDER BY column {ob.column!r}"
        )
    if col.nullable and not (ob.nulls_first or ob.nulls_last):
        raise QueryBuildError(
            f"Select.{method}(...) on nullable ORDER BY column {col.qualifier}.{col.name} "
            "requires explicit nulls_first=True or nulls_last=True"
        )
    if col.nullable and isinstance(val, ParamRefBase):
        raise QueryBuildError(
            f"Select.{method}(...) cannot bind pg.param({val.name!r}) to nullable ORDER BY "
            f"column {col.qualifier}.{col.name}; pass a concrete value or None so SQL NULL "
            "semantics stay fixed per query shape"
        )
    if not col.nullable and val is None:
        raise QueryBuildError(
            f"Select.{method}(...) cursor value for NOT NULL column "
            f"{col.qualifier}.{col.name} cannot be None"
        )
    return (col, ob, val)


def _resolve_order_keys(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    order_by: tuple[OrderSpec, ...],
    cursor_vals: tuple[SeekCursorVal, ...],
    method: str,
) -> list[tuple[ColBase, OrderSpec, SeekCursorVal]]:
    col_map = _collect_seek_cols(source, joins)
    return [
        _validate_seek_key(col_map, ob, val, method)
        for ob, val in zip(order_by, cursor_vals, strict=True)
    ]


type _SeekOp = Literal["<", "<=", ">", ">="]


def _bind_seek_rhs(col: ColBase, val: SeekCursorVal) -> RustExpr:
    if isinstance(val, ParamRefBase):
        return RustExpr.param_slot(val.name, val.pg_type or col.rust_pg_type)
    return RustExpr.param(col._bind_value(val), col.rust_pg_type)


def _cmp_col(col: ColBase, op: _SeekOp, val: SeekCursorVal) -> Expr[bool]:
    return Expr[bool](RustExpr.binary(col._rust_col(), op, _bind_seek_rhs(col, val)))


def _is_null_col(col: ColBase) -> Expr[bool]:
    return Expr[bool](RustExpr.is_null(col._rust_col()))


def _is_not_null_col(col: ColBase) -> Expr[bool]:
    return Expr[bool](RustExpr.is_not_null(col._rust_col()))


def _build_mixed_non_null(
    keys: Sequence[tuple[ColBase, OrderSpec, SeekCursorVal]], *, forward: bool
) -> Expr[bool]:
    """Emit 100%-SQL-coverable trichotomy `a <= $1 AND (a < $1 OR b > $2)` recursively."""
    col, ob, val = keys[-1]
    want_lt = ob.descending if forward else not ob.descending
    acc = _cmp_col(col, "<" if want_lt else ">", val)
    for col, ob, val in reversed(keys[:-1]):
        want_lt = ob.descending if forward else not ob.descending
        bound = _cmp_col(col, "<=" if want_lt else ">=", val)
        strict = _cmp_col(col, "<" if want_lt else ">", val)
        acc = bound & (strict | acc)
    return acc


def _step_null_cursor(col: ColBase, rest: Expr[bool] | None, *, nulls_in_dir: bool) -> Expr[bool]:
    if nulls_in_dir:
        if rest is None:
            raise QueryBuildError(
                f"Cannot seek past NULL on terminal ORDER BY column {col.qualifier}.{col.name} "
                "when NULLs already sort at the end of the seek direction"
            )
        return _is_null_col(col) & rest
    return _is_not_null_col(col) if rest is None else (_is_not_null_col(col) | rest)


def _step_non_null_cursor(
    col: ColBase,
    val: SeekCursorVal,
    rest: Expr[bool] | None,
    *,
    want_lt: bool,
    include_nulls: bool,
) -> Expr[bool]:
    strict = _cmp_col(col, "<" if want_lt else ">", val)
    if not include_nulls:
        if rest is None:
            return strict
        return _cmp_col(col, "<=" if want_lt else ">=", val) & (strict | rest)
    is_null = _is_null_col(col)
    if rest is None:
        return strict | is_null
    bound = _cmp_col(col, "<=" if want_lt else ">=", val)
    return (bound | is_null) & (strict | is_null | rest)


def _step_nullable_key(
    col: ColBase,
    ob: OrderSpec,
    val: SeekCursorVal,
    rest: Expr[bool] | None,
    *,
    forward: bool,
) -> Expr[bool]:
    want_lt = ob.descending if forward else not ob.descending
    if not col.nullable:
        return _step_non_null_cursor(col, val, rest, want_lt=want_lt, include_nulls=False)
    nulls_in_dir = ob.nulls_last if forward else ob.nulls_first
    if val is None:
        return _step_null_cursor(col, rest, nulls_in_dir=nulls_in_dir)
    return _step_non_null_cursor(col, val, rest, want_lt=want_lt, include_nulls=nulls_in_dir)


def _build_nullable_seek(
    keys: Sequence[tuple[ColBase, OrderSpec, SeekCursorVal]], *, forward: bool
) -> Expr[bool]:
    acc: Expr[bool] | None = None
    for col, ob, val in reversed(keys):
        acc = _step_nullable_key(col, ob, val, acc, forward=forward)
    assert acc is not None
    return acc


def _build_raw_seek_predicate(
    keys: Sequence[tuple[ColBase, OrderSpec, SeekCursorVal]], *, forward: bool
) -> Expr[bool]:
    if any(col.nullable for col, _, _ in keys):
        return _build_nullable_seek(keys, forward=forward)
    if len(keys) == 1:
        col, ob, val = keys[0]
        want_lt = ob.descending if forward else not ob.descending
        return _cmp_col(col, "<" if want_lt else ">", val)
    all_desc = all(ob.descending for _, ob, _ in keys)
    all_asc = all(not ob.descending for _, ob, _ in keys)
    if all_desc or all_asc:
        want_lt = all_desc if forward else all_asc
        lhs = RustExpr.tuple_([col._rust_col() for col, _, _ in keys])
        rhs = RustExpr.tuple_([_bind_seek_rhs(col, val) for col, _, val in keys])
        return Expr[bool](RustExpr.binary(lhs, "<" if want_lt else ">", rhs))
    return _build_mixed_non_null(keys, forward=forward)


def table_has_covered_unique_key(tbl: AnyTable, ordered_cols: set[str]) -> bool:
    if tbl.__pg_pk_order__ and set(tbl.__pg_pk_order__).issubset(ordered_cols):
        return True
    if any(
        c.unique and not c.nullable and c.name in ordered_cols for c in tbl.__pg_columns__.values()
    ):
        return True
    for uq in tbl.__pg_resolved_uniques__:
        if set(uq.columns).issubset(ordered_cols) and (
            uq.nulls_not_distinct or all(not tbl.__pg_columns__[c].nullable for c in uq.columns)
        ):
            return True
    return any(
        idx.unique
        and idx.where_sql is None
        and not any(e is not None for e in idx.exprs)
        and set(idx.columns).issubset(ordered_cols)
        and (idx.nulls_not_distinct or all(not tbl.__pg_columns__[c].nullable for c in idx.columns))
        for idx in tbl.__pg_resolved_indexes__
    )


def _group_by_covered(
    group_by: tuple[GroupBySpec, ...],
    keys: Sequence[tuple[ColBase, OrderSpec, SeekCursorVal]],
) -> bool:
    if not group_by or any(g.kind is not GroupByKind.EXPR for g in group_by):
        return False
    ordered_rust = [col._rust_col() for col, _, _ in keys]
    ordered_unqual = [RustExpr.column(col.name, None) for col, _, _ in keys]
    for g in group_by:
        for grp_set in g.sets:
            for expr in grp_set:
                if not any(expr == r for r in ordered_rust) and not any(
                    expr == u for u in ordered_unqual
                ):
                    return False
    return True


def _validate_seek_uniqueness(
    source: FromSource,
    keys: Sequence[tuple[ColBase, OrderSpec, SeekCursorVal]],
    group_by: tuple[GroupBySpec, ...],
    *,
    method: str,
    allow_non_unique_reason: str | None,
) -> None:
    if allow_non_unique_reason is not None:
        if not isinstance(allow_non_unique_reason, str) or not allow_non_unique_reason.strip():
            raise QueryBuildError(
                f"Select.{method}(..., allow_non_unique_reason=...) requires a non-empty reason"
            )
        return
    if _group_by_covered(group_by, keys):
        return
    if not isinstance(source, TableSource):
        return
    tbl = source.table
    src_qual = source.alias or tbl.__pg_table__
    ordered_src_cols = {col.name for col, _, _ in keys if col.qualifier == src_qual}
    if table_has_covered_unique_key(tbl, ordered_src_cols):
        return
    pk_hint = f" ({', '.join(tbl.__pg_pk_order__)})" if tbl.__pg_pk_order__ else ""
    raise QueryBuildError(
        f"Select.{method}(...) requires .order_by(...) to cover a unique tie-breaker on "
        f"{tbl.__name__}{pk_hint} (primary key or non-partial NOT NULL/NULLS NOT DISTINCT UNIQUE) "
        "so keyset pagination cannot silently drop rows on duplicate sort keys; append the "
        "primary key to .order_by(...) or pass allow_non_unique_reason='...'."
    )


def build_seek_predicate(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    order_by: tuple[OrderSpec, ...],
    cursor_vals: tuple[SeekCursorVal, ...],
    *,
    forward: bool,
    group_by: tuple[GroupBySpec, ...] = (),
    allow_non_unique_reason: str | None = None,
) -> Expr[bool]:
    """Build a sound, index-friendly keyset pagination predicate from `.order_by(...)`."""
    method = "seek_after" if forward else "seek_before"
    if not order_by:
        raise QueryBuildError(f"Select.{method}(...) requires .order_by(...) first")
    if len(cursor_vals) != len(order_by):
        raise QueryBuildError(
            f"Select.{method}(...) expects {len(order_by)} cursor value(s) matching "
            f".order_by(...), got {len(cursor_vals)}"
        )
    keys = _resolve_order_keys(source, joins, order_by, cursor_vals, method)
    _validate_seek_uniqueness(
        source,
        keys,
        group_by,
        method=method,
        allow_non_unique_reason=allow_non_unique_reason,
    )
    pred = _build_raw_seek_predicate(keys, forward=forward)
    return Expr[bool](pred._rust.with_origin("seek_cursor"))
