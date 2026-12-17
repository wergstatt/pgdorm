"""Stateless scalar expression helpers shared by `model/` DDL hooks and `query/`."""

import json
from collections.abc import Sequence
from dataclasses import asdict, is_dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import TypeForm, overload
from uuid import UUID

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import ExtractField, _require_enum
from pgdorm.model._columns import Col, ColBase, TableAlias
from pgdorm.model._expr import (
    Expr,
    ExprArg,
    ExprBase,
    OrderByArg,
    _collect_subqueries,
    _make_expr,
    _NoColOrigin,
    _normalize_order_by_arg,
    _resolve_cast_pg_type,
    _resolve_rust_sp,
    _SubqueryCarrierExpr,
    _unary_expr,
)
from pgdorm.model._expr_ops import (
    _FUNC_NAME_RE,
    OrderSpec,
    TypedOperand,
    ValueExpr,
    _check_session_safe_func,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _to_rust_arg,
)
from pgdorm.model._table import Table
from pgdorm.model._types import (
    UNSET,
    CustomType,
    JsonObject,
    JsonValue,
    PgValue,
    QueryBuildError,
    TableRef,
    TypeFormLike,
    UnsetType,
    _ModelDumpable,
    is_plain_int,
    reject_setting_in_expr,
    resolve_pg_type,
    validate_pg_type_name,
)

_MAX_JSON_OBJECT_FIELDS = 50


def make_func_expr[R = PgValue](
    name: str,
    args: Sequence[ExprArg],
    *,
    pg_type: str | None = None,
    distinct: bool = False,
    filter_expr: Expr[bool] | None = None,
    agg_order_by: Sequence[OrderSpec] = (),
    within_group: Sequence[OrderSpec] = (),
) -> Expr[R]:
    if not _FUNC_NAME_RE.match(name):
        raise ValueError(
            f"Invalid SQL function name {name!r}: must be a simple or schema-qualified identifier"
        )
    _check_session_safe_func(name, args)
    rust_args = tuple(_to_rust_arg(a) for a in args)
    spec = _FuncCallSpec(
        name=name,
        args=rust_args,
        distinct=distinct,
        filter_expr=filter_expr._rust if filter_expr is not None else None,
        agg_order_by=tuple(agg_order_by) if agg_order_by else None,
        within_group=tuple(within_group) if within_group else None,
    )
    subs = _collect_subqueries(*args, filter_expr)
    if subs:
        return _SubqueryCarrierExpr(
            spec.to_rust(),
            subqueries=subs,
            recompile=lambda sp: replace(
                spec,
                args=tuple(
                    _resolve_rust_sp(a, sp, ra) for a, ra in zip(args, rust_args, strict=True)
                ),
                filter_expr=(
                    filter_expr._rust_for_search_path(sp) if filter_expr is not None else None
                ),
            ).to_rust(),
            pg_type=pg_type,
            func=spec,
        )
    return Expr(spec.to_rust(), pg_type=pg_type, func=spec)


def _resolve_lit_pg_type(pg_type: str | CustomType | TypeFormLike | None) -> str | None:
    if pg_type is None or isinstance(pg_type, str):
        return pg_type
    if isinstance(pg_type, CustomType):
        return validate_pg_type_name(pg_type.pg_type)
    return resolve_pg_type(pg_type, col_origin=_NoColOrigin).pg_type.removeprefix("custom:")


def make_lit_expr[T: PgValue](
    value: T, *, pg_type: str | CustomType | TypeFormLike | None = None
) -> Expr[T]:
    reject_setting_in_expr(value)
    resolved_ty = _resolve_lit_pg_type(pg_type)
    if value is None and resolved_ty is None:
        return Expr(RustExpr.null(), pg_type=None, is_null_lit=True)
    ty = resolved_ty or _infer_scalar_pg_type(value)
    return Expr(RustExpr.param(value, ty), pg_type=ty, is_null_lit=value is None)


@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]], else_: TypedOperand[R], pg_type: str | None = None
) -> Expr[R]: ...


@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]], else_: UnsetType = UNSET, pg_type: str | None = None
) -> Expr[R | None]: ...


def case(
    *whens: tuple[Expr[bool], ExprArg],
    else_: ExprArg | UnsetType = UNSET,
    pg_type: str | None = None,
) -> ExprBase:
    """Build a typed PostgreSQL `CASE WHEN cond THEN val ... [ELSE ...] END` expression (E2)."""
    if not whens:
        raise ValueError("pg.case(...) requires at least one (condition, result) tuple")
    rust_whens = [(cond._rust, _to_rust_arg(val)) for cond, val in whens]
    rust_else = None if isinstance(else_, UnsetType) else _to_rust_arg(else_)
    return _make_expr(
        RustExpr.case(rust_whens, rust_else),
        *(item for pair in whens for item in pair),
        else_,
        pg_type=pg_type,
        recompile=lambda sp: RustExpr.case(
            [
                (cond._rust_for_search_path(sp), _resolve_rust_sp(val, sp, rv))
                for (cond, val), (_, rv) in zip(whens, rust_whens, strict=True)
            ],
            None if rust_else is None else _resolve_rust_sp(else_, sp, rust_else),
        ),
    )


# typing-boundary: json.dumps default hook accepts arbitrary Pydantic/dataclass/scalar values
def _json_default(obj: object) -> JsonValue:
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(
        obj,
        (
            UUID,
            Decimal,
            IPv4Address,
            IPv6Address,
            IPv4Interface,
            IPv6Interface,
            IPv4Network,
            IPv6Network,
        ),
    ):
        return str(obj)
    if isinstance(obj, Enum):
        val: object = obj.value
        return (
            val if val is None or isinstance(val, (bool, int, float, str)) else _json_default(val)
        )
    if isinstance(obj, _ModelDumpable):
        return obj.model_dump(mode="json")
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


# typing-boundary: accepts arbitrary Pydantic models, dataclasses, or JSON-serializable values
def dump_json(obj: object) -> str:
    """Serialize Python values to strict RFC 8259 JSON (rejecting NaN/Infinity, O8)."""
    if isinstance(obj, _ModelDumpable) or (is_dataclass(obj) and not isinstance(obj, type)):
        obj = _json_default(obj)
    return json.dumps(obj, default=_json_default, allow_nan=False)


def _kv_rust_args(items: Sequence[tuple[str, ExprArg]]) -> list[RustExpr]:
    return [arg for k, v in items for arg in (RustExpr.param(k, "text"), _to_rust_arg(v))]


def json_object(**fields: ExprArg) -> Expr[JsonObject]:
    """Build a PostgreSQL `json_build_object(...)` expression, auto-chunking >50 fields."""
    items = list(fields.items())
    if len(items) <= _MAX_JSON_OBJECT_FIELDS:
        return Expr(RustExpr.func("json_build_object", _kv_rust_args(items)), pg_type="json")
    chunks = [
        RustExpr.func("jsonb_build_object", _kv_rust_args(items[i : i + _MAX_JSON_OBJECT_FIELDS]))
        for i in range(0, len(items), _MAX_JSON_OBJECT_FIELDS)
    ]
    acc = chunks[0]
    for nxt in chunks[1:]:
        acc = RustExpr.binary(acc, "||", nxt)
    return Expr(RustExpr.cast(acc, "json"), pg_type="json")


def _fts_expr(fn: str, arg: ExprArg, config: str | None, pg_type: str = "tsquery") -> Expr[str]:
    args = (
        [RustExpr.cast(RustExpr.param(config, "text"), "regconfig"), _to_rust_arg(arg)]
        if config is not None
        else [_to_rust_arg(arg)]
    )
    return Expr(RustExpr.func(fn, args), pg_type=pg_type)


def to_tsvector(document: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("to_tsvector", document, config, pg_type="tsvector")


def to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("to_tsquery", query, config)


def plainto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("plainto_tsquery", query, config)


def phraseto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("phraseto_tsquery", query, config)


def websearch_to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return _fts_expr("websearch_to_tsquery", query, config)


def ts_rank(vector: ExprArg, query: ExprArg) -> Expr[float]:
    return Expr(
        RustExpr.func("ts_rank", [_to_rust_arg(vector), _to_rust_arg(query)]), pg_type="float4"
    )


def ts_rank_cd(vector: ExprArg, query: ExprArg) -> Expr[float]:
    return Expr(
        RustExpr.func("ts_rank_cd", [_to_rust_arg(vector), _to_rust_arg(query)]), pg_type="float4"
    )


def _table_qualifier(target: TableRef) -> str:
    alias: object = getattr(target, "__pg_alias__", None)
    return alias if isinstance(alias, str) else target.__pg_table__


def _whole_row_or_arg(target: type[Table] | TableAlias | ExprArg) -> RustExpr:
    if (isinstance(target, type) and issubclass(target, Table)) or isinstance(target, TableAlias):
        return RustExpr.table_row(_table_qualifier(target))
    return _to_rust_arg(target)


def table_row(target: TableRef) -> Expr[JsonObject]:
    """Emit a PostgreSQL whole-row composite reference (`"table_or_alias"`)."""
    return Expr(RustExpr.table_row(_table_qualifier(target)))


def row_to_json(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonObject]:
    """Emit PostgreSQL `row_to_json("table")` or `row_to_json(expr)`."""
    return Expr(RustExpr.func("row_to_json", [_whole_row_or_arg(target)]), pg_type="json")


def to_jsonb(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonValue]:
    """Emit PostgreSQL `to_jsonb("table")` or `to_jsonb(expr)`."""
    return Expr(RustExpr.func("to_jsonb", [_whole_row_or_arg(target)]), pg_type="jsonb")


def _expr_pg_type(item: object) -> str | None:
    if isinstance(item, ColBase):
        return item.pg_type
    if isinstance(item, ExprBase):
        return item._pg_type
    return None


@overload
def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: OrderByArg = (),
    returns: type[R],
) -> Expr[R]: ...


@overload
def func(
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: OrderByArg = (),
    returns: None = None,
) -> Expr[PgValue]: ...


def func[R: PgValue](
    name: str,
    *args: ExprArg,
    pg_type: str | None = None,
    order_by: OrderByArg = (),
    returns: type[R] | None = None,
) -> Expr[R] | Expr[PgValue]:
    """Call any PostgreSQL function with typed `Col`/`Expr`/parameter arguments."""
    _ = returns
    return make_func_expr(
        name, args, pg_type=pg_type, agg_order_by=_normalize_order_by_arg(order_by)
    )


def extract(field: ExtractField, source: ColBase | ExprBase | PgValue) -> Expr[Decimal]:
    """Emit a typed PostgreSQL `extract(<FIELD> FROM <source>)` expression."""
    _require_enum(field, ExtractField, param="field")
    return Expr(RustExpr.extract(field, _to_rust_arg(source)), pg_type="numeric")


def lit[T: PgValue](value: T, pg_type: str | CustomType | TypeFormLike | None = None) -> Expr[T]:
    """Bind a typed scalar literal parameter into an expression or `select_expr(...)`."""
    return make_lit_expr(value, pg_type=pg_type)


def int4(value: int) -> Expr[int]:
    """Bind an explicit 32-bit PostgreSQL `INTEGER` (`int4`) literal parameter."""
    if not is_plain_int(value):
        raise TypeError(f"pg.int4(...) expects an int, got {type(value).__name__}")
    return make_lit_expr(value, pg_type="int4")


def text_array(values: Sequence[str]) -> Expr[list[str]]:
    """Bind an explicit PostgreSQL `TEXT[]` array literal parameter."""
    if isinstance(values, (str, bytes, bytearray)) or not isinstance(values, Sequence):
        raise TypeError(
            f"pg.text_array(...) expects a sequence of str, got {type(values).__name__}"
        )
    items = list(values)
    if not all(isinstance(v, str) for v in items):
        raise TypeError("pg.text_array(...) elements must all be str")
    return make_lit_expr(items, pg_type="text[]")


@overload
def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue, pg_type: str | CustomType, *, returns: type[R]
) -> Expr[R]: ...


@overload
def cast(
    value: ColBase | ExprBase | PgValue, pg_type: str | CustomType, *, returns: None = None
) -> Expr[PgValue]: ...


@overload
def cast[R: PgValue](value: ColBase | ExprBase | PgValue, pg_type: TypeForm[R]) -> Expr[R]: ...


def cast[R: PgValue](
    value: ColBase | ExprBase | PgValue,
    pg_type: str | CustomType | TypeFormLike,
    *,
    returns: type[R] | None = None,
) -> Expr[R] | Expr[PgValue]:
    """Emit a typed PostgreSQL `cast(expr AS pg_type)` expression."""
    sql_ty = _resolve_cast_pg_type(pg_type, has_returns=returns is not None)
    return _unary_expr(
        lambda r: RustExpr.cast(r, sql_ty), value, _to_rust_arg(value), pg_type=sql_ty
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
    rust_items = [c._to_rust_value() for c in items]
    item_types = tuple(
        (c.pg_type if isinstance(c, ColBase) else (c._pg_type or "text")) for c in items
    )
    return Expr(RustExpr.tuple_(rust_items), tuple_types=item_types)


def _multi_arg_func[R](name: str, first: ExprArg, rest: tuple[ExprArg, ...]) -> Expr[R]:
    if not rest:
        raise QueryBuildError(f"pg.{name}(...) requires at least two arguments")
    return make_func_expr(name, (first, *rest), pg_type=_expr_pg_type(first))


def coalesce[T: PgValue](
    first: ValueExpr[T | None] | ValueExpr[T], *rest: TypedOperand[T]
) -> Expr[T]:
    """Emit PostgreSQL `coalesce(a, b, ...)` returning the first non-null argument."""
    return _multi_arg_func("coalesce", first, rest)


def nullif[T: PgValue](a: ValueExpr[T] | ValueExpr[T | None], b: TypedOperand[T]) -> Expr[T | None]:
    """Emit PostgreSQL `nullif(a, b)` returning `NULL` when `a = b`."""
    return make_func_expr("nullif", (a, b), pg_type=_expr_pg_type(a))


def greatest[T: PgValue](first: ValueExpr[T] | T, *rest: TypedOperand[T]) -> Expr[T]:
    """Emit PostgreSQL `greatest(a, b, ...)`."""
    return _multi_arg_func("greatest", first, rest)


def least[T: PgValue](first: ValueExpr[T] | T, *rest: TypedOperand[T]) -> Expr[T]:
    """Emit PostgreSQL `least(a, b, ...)`."""
    return _multi_arg_func("least", first, rest)
