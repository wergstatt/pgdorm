from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, assert_never, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    Col,
    ColBase,
    Expr,
    ExprArg,
    ExprBase,
    OrderSpec,
    PgValue,
    TypedOperand,
    ValueExpr,
    make_func_expr,
    make_lit_expr,
)

type GroupByKind = Literal["expr", "rollup", "cube", "grouping_sets"]
type RowLockWait = Literal["wait", "nowait", "skip_locked"]


@dataclass(frozen=True, kw_only=True, slots=True)
class GroupBySpec:
    kind: GroupByKind
    sets: tuple[tuple[RustExpr, ...], ...]


def _col_or_expr_to_rust(item: ColBase | ExprBase) -> RustExpr:
    match item:
        case ColBase():
            return item._rust_col()
        case ExprBase():
            return item._rust
        case _:
            assert_never(item)


@overload
def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: type[R],
) -> Expr[R]: ...


@overload
def func(
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: None = None,
) -> Expr[PgValue]: ...


def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: Sequence[OrderSpec] = (),
    returns: type[R] | None = None,
) -> Expr[R] | Expr[PgValue]:
    """Call any PostgreSQL function with typed `Col`/`Expr`/parameter arguments."""
    _ = returns
    return make_func_expr(name, args, pg_type=pg_type, agg_order_by=order_by)


def extract(field: str, source: ColBase | ExprBase | PgValue) -> Expr[Decimal]:
    """Emit a typed PostgreSQL `EXTRACT(<FIELD> FROM <source>)` expression."""
    src_rust = (
        source._rust_col()
        if isinstance(source, ColBase)
        else (source._rust if isinstance(source, ExprBase) else make_lit_expr(source)._rust)
    )
    return Expr(RustExpr.extract(field, src_rust), pg_type="numeric")


def lit[T: PgValue](value: T, pg_type: str | None = None) -> Expr[T]:
    """Bind a typed scalar literal parameter into an expression or `select_expr(...)`."""
    return make_lit_expr(value, pg_type=pg_type)


@overload
def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: type[R]
) -> Expr[R]: ...


@overload
def cast(
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: None = None
) -> Expr[PgValue]: ...


def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str, *, returns: type[R] | None = None
) -> Expr[R] | Expr[PgValue]:
    """Emit a typed PostgreSQL `CAST(expr AS pg_type)` expression."""
    match value:
        case ColBase():
            return value.cast(pg_type) if returns is None else value.cast(pg_type, returns=returns)
        case ExprBase():
            return value.cast(pg_type) if returns is None else value.cast(pg_type, returns=returns)
        case _:
            lit_expr = make_lit_expr(value)
            return (
                lit_expr.cast(pg_type)
                if returns is None
                else lit_expr.cast(pg_type, returns=returns)
            )


@overload
def tuple_[T1: PgValue, T2: PgValue](
    c1: Col[T1] | Expr[T1], c2: Col[T2] | Expr[T2], /
) -> Expr[tuple[T1, T2]]: ...


@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue](
    c1: Col[T1] | Expr[T1], c2: Col[T2] | Expr[T2], c3: Col[T3] | Expr[T3], /
) -> Expr[tuple[T1, T2, T3]]: ...


@overload
def tuple_[T1: PgValue, T2: PgValue, T3: PgValue, T4: PgValue](
    c1: Col[T1] | Expr[T1],
    c2: Col[T2] | Expr[T2],
    c3: Col[T3] | Expr[T3],
    c4: Col[T4] | Expr[T4],
    /,
) -> Expr[tuple[T1, T2, T3, T4]]: ...


@overload
def tuple_(
    first: ColBase | ExprBase, second: ColBase | ExprBase, *rest: ColBase | ExprBase
) -> Expr[tuple[PgValue, ...]]: ...


def tuple_(
    first: ColBase | ExprBase, second: ColBase | ExprBase, *rest: ColBase | ExprBase
) -> ExprBase:
    """Build a PostgreSQL row-value tuple `(c1, c2)` for index-backed keyset pagination."""
    items = (first, second, *rest)
    rust_items = [_col_or_expr_to_rust(c) for c in items]
    item_types = tuple(
        (c.pg_type if isinstance(c, ColBase) else (c._pg_type or "text")) for c in items
    )
    return Expr(RustExpr.tuple_(rust_items), tuple_types=item_types)


@overload
def col_ref[R: PgValue](name: str, *, table: str | None = None, returns: type[R]) -> Expr[R]: ...


@overload
def col_ref(name: str, *, table: str | None = None, returns: None = None) -> Expr[PgValue]: ...


def col_ref[R: PgValue](
    name: str, *, table: str | None = None, returns: type[R] | None = None
) -> Expr[R] | Expr[PgValue]:
    _ = returns
    return Expr(RustExpr.column(name, table), alias=name)


@overload
def excluded[T: PgValue](col: Col[T]) -> Expr[T]: ...


@overload
def excluded(col: ColBase) -> Expr[PgValue]: ...


def excluded(col: ColBase) -> ExprBase:
    """Reference the proposed `EXCLUDED.<col>` row inside `ON CONFLICT DO UPDATE` (E3)."""
    return Expr(RustExpr.excluded(col.name), pg_type=col.pg_type)


def count(col: ColBase | ExprBase | None = None, *, distinct: bool = False) -> Expr[int]:
    if col is None:
        return make_func_expr("COUNT", [Expr(RustExpr.star())], pg_type="int8")
    return make_func_expr("COUNT", [col], pg_type="int8", distinct=distinct)


_SUM_RESULT_TYPES: frozendict[str, str] = frozendict(
    {
        "int2": "int8",
        "int4": "int8",
        "int8": "numeric",
    }
)


@overload
def sum(col: Col[Decimal] | Expr[Decimal], *, distinct: bool = False) -> Expr[Decimal | None]: ...


@overload
def sum(col: Col[int] | Expr[int], *, distinct: bool = False) -> Expr[int | Decimal | None]: ...


@overload
def sum(col: Col[float] | Expr[float], *, distinct: bool = False) -> Expr[float | None]: ...


@overload
def sum(col: ColBase | ExprBase, *, distinct: bool = False) -> Expr[PgValue]: ...


def sum(col: ColBase | ExprBase, *, distinct: bool = False) -> ExprBase:
    in_ty = col.pg_type if isinstance(col, ColBase) else col._pg_type
    pg_ty = _SUM_RESULT_TYPES.get(in_ty, in_ty) if in_ty is not None else None
    return make_func_expr("SUM", [col], pg_type=pg_ty, distinct=distinct)


def avg(col: ColBase | ExprBase, *, distinct: bool = False) -> Expr[Decimal | None]:
    return make_func_expr("AVG", [col], pg_type="numeric", distinct=distinct)


def min[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr("MIN", [col], pg_type=pg_ty)


def max[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr("MAX", [col], pg_type=pg_ty)


def grouping(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> Expr[int]:
    return make_func_expr("GROUPING", (first, *rest), pg_type="int4")


def rollup(first: ColBase | ExprBase, *rest: ColBase | ExprBase) -> GroupBySpec:
    return GroupBySpec(
        kind="rollup", sets=(tuple(_col_or_expr_to_rust(c) for c in (first, *rest)),)
    )


def row_number() -> Expr[int]:
    return make_func_expr("ROW_NUMBER", (), pg_type="int8")


def rank() -> Expr[int]:
    return make_func_expr("RANK", (), pg_type="int8")


def dense_rank() -> Expr[int]:
    return make_func_expr("DENSE_RANK", (), pg_type="int8")


def _offset_window_fn[T: PgValue](
    fn_name: str,
    col: ValueExpr[T],
    offset: int | None,
    default: TypedOperand[T] | None,
) -> Expr[T | None]:
    args: list[ExprArg] = [col]
    if offset is not None or default is not None:
        # PostgreSQL's lag/lead(anycompatible, integer [, anycompatible]) requires int4 offset.
        args.append(make_lit_expr(1 if offset is None else offset, pg_type="int4"))
    if default is not None:
        args.append(default)
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr(fn_name, args, pg_type=pg_ty)


def lag[T: PgValue](
    col: ValueExpr[T],
    offset: int | None = None,
    default: TypedOperand[T] | None = None,
) -> Expr[T | None]:
    return _offset_window_fn("LAG", col, offset, default)


def lead[T: PgValue](
    col: ValueExpr[T],
    offset: int | None = None,
    default: TypedOperand[T] | None = None,
) -> Expr[T | None]:
    return _offset_window_fn("LEAD", col, offset, default)


def first_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr("FIRST_VALUE", [col], pg_type=pg_ty)


def last_value[T: PgValue](col: ValueExpr[T]) -> Expr[T | None]:
    pg_ty = col.pg_type if isinstance(col, ColBase) else None
    return make_func_expr("LAST_VALUE", [col], pg_type=pg_ty)
