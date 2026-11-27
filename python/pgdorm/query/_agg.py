from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, assert_never

from pgdorm._pgdorm import RustExpr
from pgdorm.schema import Col, Expr, make_func_expr, make_lit_expr

GroupByKind = Literal["expr", "rollup", "cube", "grouping_sets"]
RowLockWait = Literal["wait", "nowait", "skip_locked"]


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: GroupByKind
    sets: tuple[tuple[RustExpr, ...], ...]


def _col_or_expr_to_rust(item: Col[Any] | Expr) -> RustExpr:
    match item:
        case Col():
            return item._rust_col()
        case Expr():
            return item._rust
        case _:
            assert_never(item)


def func(name: str, *args: Any, pg_type: str | None = None) -> Expr:
    """Call any PostgreSQL function with typed `Col`/`Expr`/parameter arguments."""
    return make_func_expr(name, args, pg_type=pg_type)


def lit(value: Any, pg_type: str | None = None) -> Expr:
    """Bind a typed scalar literal parameter into an expression or `select_expr(...)`."""
    return make_lit_expr(value, pg_type=pg_type)


def cast(value: Col[Any] | Expr | Any, pg_type: str) -> Expr:
    """Emit a typed PostgreSQL `CAST(expr AS pg_type)` expression."""
    match value:
        case Col():
            return value.cast(pg_type)
        case Expr():
            return value.cast(pg_type)
        case _:
            return make_lit_expr(value).cast(pg_type)


def tuple_(*cols: Col[Any]) -> Expr:
    """Build a PostgreSQL row-value tuple `(c1, c2)` for index-backed keyset pagination."""
    if len(cols) < 2:
        raise ValueError("pg.tuple_(...) requires at least 2 columns")
    return Expr(
        RustExpr.tuple_([c._rust_col() for c in cols]),
        tuple_types=tuple(c.pg_type for c in cols),
    )


def col_ref(name: str, *, table: str | None = None) -> Expr:
    return Expr(RustExpr.column(name, table), alias=name)


def count(col: Col[Any] | Expr | None = None, *, distinct: bool = False) -> Expr:
    if col is None:
        return make_func_expr("COUNT", [Expr(RustExpr.star())], pg_type="int8")
    return make_func_expr("COUNT", [col], pg_type="int8", distinct=distinct)


def sum(col: Col[Any] | Expr, *, distinct: bool = False) -> Expr:
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr("SUM", [col], pg_type=pg_ty, distinct=distinct)


def avg(col: Col[Any] | Expr, *, distinct: bool = False) -> Expr:
    return make_func_expr("AVG", [col], pg_type="numeric", distinct=distinct)


def min(col: Col[Any] | Expr) -> Expr:
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr("MIN", [col], pg_type=pg_ty)


def max(col: Col[Any] | Expr) -> Expr:
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr("MAX", [col], pg_type=pg_ty)


def grouping(*cols: Col[Any] | Expr) -> Expr:
    if not cols:
        raise ValueError("pg.grouping(...) requires at least 1 column")
    return make_func_expr("GROUPING", cols, pg_type="int4")


def rollup(*cols: Col[Any] | Expr) -> GroupBySpec:
    if not cols:
        raise ValueError("pg.rollup(...) requires at least 1 column")
    return GroupBySpec(kind="rollup", sets=(tuple(_col_or_expr_to_rust(c) for c in cols),))


def cube(*cols: Col[Any] | Expr) -> GroupBySpec:
    if not cols:
        raise ValueError("pg.cube(...) requires at least 1 column")
    return GroupBySpec(kind="cube", sets=(tuple(_col_or_expr_to_rust(c) for c in cols),))


def grouping_sets(*sets: Sequence[Col[Any] | Expr]) -> GroupBySpec:
    if not sets:
        raise ValueError("pg.grouping_sets(...) requires at least 1 grouping set")
    return GroupBySpec(
        kind="grouping_sets",
        sets=tuple(tuple(_col_or_expr_to_rust(c) for c in s) for s in sets),
    )


def _null_treatment(ignore_nulls: bool | None) -> str | None:
    if ignore_nulls is None:
        return None
    return "ignore" if ignore_nulls else "respect"


def row_number() -> Expr:
    return make_func_expr("ROW_NUMBER", (), pg_type="int8")


def rank() -> Expr:
    return make_func_expr("RANK", (), pg_type="int8")


def dense_rank() -> Expr:
    return make_func_expr("DENSE_RANK", (), pg_type="int8")


def lag(
    col: Col[Any] | Expr,
    offset: int | None = None,
    default: Any = None,
    *,
    ignore_nulls: bool | None = None,
) -> Expr:
    args: list[Any] = [col]
    if offset is not None or default is not None:
        # PostgreSQL's lag(anycompatible, integer [, anycompatible]) requires int4 offset.
        args.append(make_lit_expr(1 if offset is None else offset, pg_type="int4"))
    if default is not None:
        args.append(default)
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr(
        "LAG",
        args,
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )


def lead(
    col: Col[Any] | Expr,
    offset: int | None = None,
    default: Any = None,
    *,
    ignore_nulls: bool | None = None,
) -> Expr:
    args: list[Any] = [col]
    if offset is not None or default is not None:
        # PostgreSQL's lead(anycompatible, integer [, anycompatible]) requires int4 offset.
        args.append(make_lit_expr(1 if offset is None else offset, pg_type="int4"))
    if default is not None:
        args.append(default)
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr(
        "LEAD",
        args,
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )


def first_value(col: Col[Any] | Expr, *, ignore_nulls: bool | None = None) -> Expr:
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr(
        "FIRST_VALUE",
        [col],
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )


def last_value(col: Col[Any] | Expr, *, ignore_nulls: bool | None = None) -> Expr:
    pg_ty = col.pg_type if isinstance(col, Col) else None
    return make_func_expr(
        "LAST_VALUE",
        [col],
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )
