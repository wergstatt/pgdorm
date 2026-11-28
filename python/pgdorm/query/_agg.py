from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, assert_never

from pgdorm._pgdorm import RustExpr
from pgdorm.schema import ColBase, Expr, ExprArg, PgValue, make_func_expr, make_lit_expr

GroupByKind = Literal["expr", "rollup", "cube", "grouping_sets"]
RowLockWait = Literal["wait", "nowait", "skip_locked"]


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: GroupByKind
    sets: tuple[tuple[RustExpr, ...], ...]


def _col_or_expr_to_rust(item: ColBase | Expr) -> RustExpr:
    match item:
        case ColBase():
            return item._rust_col()
        case Expr():
            return item._rust
        case _:
            assert_never(item)


def func(name: str, *args: ExprArg, pg_type: str | None = None) -> Expr:
    """Call any PostgreSQL function with typed `Col`/`Expr`/parameter arguments."""
    return make_func_expr(name, args, pg_type=pg_type)


def lit(value: PgValue, pg_type: str | None = None) -> Expr:
    """Bind a typed scalar literal parameter into an expression or `select_expr(...)`."""
    return make_lit_expr(value, pg_type=pg_type)


def cast(value: ColBase | Expr | PgValue, pg_type: str) -> Expr:
    """Emit a typed PostgreSQL `CAST(expr AS pg_type)` expression."""
    match value:
        case ColBase():
            return value.cast(pg_type)
        case Expr():
            return value.cast(pg_type)
        case _:
            return make_lit_expr(value).cast(pg_type)


def tuple_(first: ColBase, second: ColBase, *rest: ColBase) -> Expr:
    """Build a PostgreSQL row-value tuple `(c1, c2)` for index-backed keyset pagination."""
    cols = (first, second, *rest)
    return Expr(
        RustExpr.tuple_([c._rust_col() for c in cols]),
        tuple_types=tuple(c.pg_type for c in cols),
    )


def col_ref(name: str, *, table: str | None = None) -> Expr:
    return Expr(RustExpr.column(name, table), alias=name)


def excluded(col: ColBase) -> Expr:
    """Reference the proposed `EXCLUDED.<col>` row inside `ON CONFLICT DO UPDATE` (E3)."""
    return Expr(RustExpr.excluded(col.name), pg_type=col.pg_type)


def count(col: ColBase | Expr | None = None, *, distinct: bool = False) -> Expr:
    if col is None:
        return make_func_expr("COUNT", [Expr(RustExpr.star())], pg_type="int8")
    return make_func_expr("COUNT", [col], pg_type="int8", distinct=distinct)


_SUM_RESULT_TYPES: dict[str, str] = {
    "int2": "int8",
    "int4": "int8",
    "int8": "numeric",
}


def sum(col: ColBase | Expr, *, distinct: bool = False) -> Expr:
    in_ty = col.pg_type if isinstance(col, ColBase) else col._pg_type
    pg_ty = _SUM_RESULT_TYPES.get(in_ty, in_ty) if in_ty is not None else None
    return make_func_expr("SUM", [col], pg_type=pg_ty, distinct=distinct)


def avg(col: ColBase | Expr, *, distinct: bool = False) -> Expr:
    return make_func_expr("AVG", [col], pg_type="numeric", distinct=distinct)


def min(col: ColBase | Expr) -> Expr:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr("MIN", [col], pg_type=pg_ty)


def max(col: ColBase | Expr) -> Expr:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr("MAX", [col], pg_type=pg_ty)


def grouping(first: ColBase | Expr, *rest: ColBase | Expr) -> Expr:
    return make_func_expr("GROUPING", (first, *rest), pg_type="int4")


def rollup(first: ColBase | Expr, *rest: ColBase | Expr) -> GroupBySpec:
    return GroupBySpec(
        kind="rollup", sets=(tuple(_col_or_expr_to_rust(c) for c in (first, *rest)),)
    )


def cube(first: ColBase | Expr, *rest: ColBase | Expr) -> GroupBySpec:
    return GroupBySpec(kind="cube", sets=(tuple(_col_or_expr_to_rust(c) for c in (first, *rest)),))


def grouping_sets(first: Sequence[ColBase | Expr], *rest: Sequence[ColBase | Expr]) -> GroupBySpec:
    return GroupBySpec(
        kind="grouping_sets",
        sets=tuple(tuple(_col_or_expr_to_rust(c) for c in s) for s in (first, *rest)),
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
    col: ColBase | Expr,
    offset: int | None = None,
    default: ExprArg | None = None,
    *,
    ignore_nulls: bool | None = None,
) -> Expr:
    args: list[ExprArg] = [col]
    if offset is not None or default is not None:
        # PostgreSQL's lag(anycompatible, integer [, anycompatible]) requires int4 offset.
        args.append(make_lit_expr(1 if offset is None else offset, pg_type="int4"))
    if default is not None:
        args.append(default)
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr(
        "LAG",
        args,
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )


def lead(
    col: ColBase | Expr,
    offset: int | None = None,
    default: ExprArg | None = None,
    *,
    ignore_nulls: bool | None = None,
) -> Expr:
    args: list[ExprArg] = [col]
    if offset is not None or default is not None:
        # PostgreSQL's lead(anycompatible, integer [, anycompatible]) requires int4 offset.
        args.append(make_lit_expr(1 if offset is None else offset, pg_type="int4"))
    if default is not None:
        args.append(default)
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr(
        "LEAD",
        args,
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )


def first_value(col: ColBase | Expr, *, ignore_nulls: bool | None = None) -> Expr:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr(
        "FIRST_VALUE",
        [col],
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )


def last_value(col: ColBase | Expr, *, ignore_nulls: bool | None = None) -> Expr:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr(
        "LAST_VALUE",
        [col],
        pg_type=pg_ty,
        null_treatment=_null_treatment(ignore_nulls),
    )
