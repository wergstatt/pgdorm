"""Core expression base class, type aliases, and stateless Rust AST operand helpers."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Literal, Never, Protocol

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.model._expr._expr_ops import (
    Orderable,
    OrderSpec,
    ParamRefBase,
    SlotBinder,
    UntypedParamRef,
    WindowFrame,
    _call_to_rust_value,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _to_rust_arg,
    resolve_arith_pg_types,
    resolve_cmp_param_pg_type,
)
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._types import CustomType, Range, resolve_pg_type
from pgdorm.model._expr._types_custom import (
    InfixOp,
    PgValue,
    QueryBuildError,
    TypeFormLike,
    reject_setting_in_expr,
    validate_pg_type_name,
)


class _ToRustValue(Protocol):
    def _to_rust_value(self) -> RustExpr: ...


type ExprArg = ExprBase | _ToRustValue | ParamRefBase | PgValue
type PartitionByArg = ExprArg | Sequence[ExprArg]
type OrderByItem = OrderSpec | Orderable
type OrderByArg = OrderByItem | Sequence[OrderByItem]


class _NoColOrigin:
    __slots__ = ()


def _resolve_cast_pg_type(target: str | CustomType | TypeFormLike, *, has_returns: bool) -> str:
    if isinstance(target, str):
        return target
    if isinstance(target, CustomType):
        return validate_pg_type_name(target.pg_type)
    if has_returns:
        raise QueryBuildError(
            "cast(PythonType) infers the return type automatically; do not pass returns="
        )
    return resolve_pg_type(target, col_origin=_NoColOrigin).pg_type.removeprefix("custom:")


def _normalize_partition_by(partition_by: PartitionByArg) -> tuple[RustExpr, ...]:
    if isinstance(partition_by, (str, bytes, bytearray)) or not isinstance(partition_by, Sequence):
        return (_to_rust_arg(partition_by),)
    return tuple(_to_rust_arg(p) for p in partition_by)


def _normalize_order_by_arg(order_by: OrderByArg) -> tuple[OrderSpec, ...]:
    items: tuple[OrderByItem, ...] = (
        tuple(order_by)
        if isinstance(order_by, Sequence) and not isinstance(order_by, (OrderSpec, ExprBase))
        else (order_by,)
    )
    return tuple(o if isinstance(o, OrderSpec) else o.asc() for o in items)


def _raise_missing_expr_attr(cls_name: str, name: str) -> Never:
    if name in ("in_", "is_in"):
        raise AttributeError(
            f"{cls_name!r} object has no attribute {name!r}. "
            "Did you mean '.in_any()'? (pgdorm emits '= ANY($1)' for constant SQL shape)"
        )
    raise AttributeError(f"{cls_name!r} object has no attribute {name!r}")


class ExprBase:
    __slots__ = (
        "_alias",
        "_col_ref",
        "_func",
        "_is_null_lit",
        "_pg_type",
        "_rust",
        "_slot_binders",
        "_tuple_types",
    )

    def __init__(
        self,
        rust_expr: RustExpr,
        *,
        pg_type: str | None = None,
        alias: str | None = None,
        col_ref: tuple[str | None, str] | None = None,
        tuple_types: tuple[str, ...] | None = None,
        func: _FuncCallSpec | None = None,
        is_null_lit: bool = False,
        slot_binders: tuple[tuple[str, SlotBinder], ...] = (),
    ) -> None:
        self._rust = rust_expr
        self._pg_type = pg_type
        self._alias = alias
        self._col_ref = col_ref
        self._tuple_types = tuple_types
        self._func = func
        self._is_null_lit = is_null_lit
        self._slot_binders = slot_binders

    def _cmp_lhs(self) -> RustExpr:
        if (
            self._alias is not None
            and self._func is not None
            and (
                self._func.partition_by is not None
                or self._func.order_by is not None
                or self._func.frame is not None
            )
        ):
            return RustExpr.column(self._alias, None)
        return self._rust

    def _to_rust_value(self) -> RustExpr:
        return self._rust

    def _lhs_rust(self) -> RustExpr:
        return self._cmp_lhs()

    def _expr_pg_type(self) -> str | None:
        return self._pg_type

    def _null_cmp_error(self, op: str) -> TypeError:
        alt = (
            "`.is_null()` or `.is_not_distinct_from(val)`"
            if op == "=="
            else "`.is_not_null()` or `.is_distinct_from(val)`"
        )
        return TypeError(f"Comparing Expr {op} None is forbidden; use {alt}.")

    def _coerce_rhs(self, other: object) -> RustExpr:
        reject_setting_in_expr(other)
        if isinstance(other, ParamRefBase):
            pg_ty = other.pg_type or self._pg_type
            if pg_ty is None:
                raise TypeError(f"pg.param({other.name!r}) requires an explicit Python or PG type")
            return RustExpr.param_slot(other.name, pg_ty)
        if isinstance(other, ExprBase):
            return other._cmp_lhs()
        if (rhs_rust := _call_to_rust_value(other)) is not None:
            return rhs_rust
        if self._tuple_types is not None and isinstance(other, tuple):
            if len(other) != len(self._tuple_types):
                raise ValueError(
                    f"Tuple comparison arity mismatch: expected {len(self._tuple_types)} "
                    f"values, got {len(other)}"
                )
            items = [
                RustExpr.param(val, ty) for val, ty in zip(other, self._tuple_types, strict=True)
            ]
            return RustExpr.tuple_(items)
        pg_ty = self._pg_type or _infer_scalar_pg_type(other)
        # typing-boundary: non-expr scalar operand is a PgValue or TypeDecorator PyT
        return RustExpr.param(other, pg_ty)  # ty: ignore[invalid-argument-type]

    def _rust_for_search_path(self, search_path: str | None) -> RustExpr:
        _ = search_path
        return self._rust

    def _order_spec(self, *, descending: bool, nulls_first: bool, nulls_last: bool) -> OrderSpec:
        col = self._alias or (self._col_ref[1] if self._col_ref is not None else "")
        table = (
            None
            if self._alias is not None
            else (self._col_ref[0] if self._col_ref is not None else None)
        )
        return OrderSpec(
            column=col,
            descending=descending,
            nulls_first=nulls_first,
            nulls_last=nulls_last,
            table=table,
            expr=self._rust,
        )._with_slot_binders(self._slot_binders)

    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=False, nulls_first=nulls_first, nulls_last=nulls_last)

    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=True, nulls_first=nulls_first, nulls_last=nulls_last)

    def __getattr__(self, name: Never) -> Never:
        _raise_missing_expr_attr(type(self).__name__, name)


def _resolve_cmp_rhs_override(expr_pg_type: str | None, other: object) -> RustExpr | None:
    # perf: hasattr avoids @runtime_checkable Protocol MRO walk on every predicate operand
    if not hasattr(other, "_to_rust_value"):
        override = resolve_cmp_param_pg_type(expr_pg_type, other)
        if override is not None:
            # typing-boundary: mixed numeric scalar override verified by _arith
            return RustExpr.param(other, override)  # ty: ignore[invalid-argument-type]
    return None


type _ArithOp = Literal["+", "-", "*", "/", "%"]

type CmpOp = Literal[
    "=",
    "<>",
    "IS DISTINCT FROM",
    "IS NOT DISTINCT FROM",
    "<",
    "<=",
    ">",
    ">=",
    "LIKE",
    "NOT LIKE",
    "ILIKE",
    "NOT ILIKE",
    "~",
    "~*",
    "!~",
    "!~*",
    "<@",
    "<<",
    "<<=",
    ">>",
    ">>=",
]

type BinaryExprOp = (
    CmpOp | _ArithOp | Literal["AND", "OR", "||", "&&", "@>", "@@", "->", "->>", "?", "?|", "?&"]
)

_RANGE_ELEM_PG_TYPE: frozendict[str, RustPgType] = frozendict(
    {
        "INT4RANGE": RustPgType.parse("int4"),
        "INT8RANGE": RustPgType.parse("int8"),
        "NUMRANGE": RustPgType.parse("numeric"),
        "TSRANGE": RustPgType.parse("timestamp"),
        "TSTZRANGE": RustPgType.parse("timestamptz"),
        "DATERANGE": RustPgType.parse("date"),
    }
)


def _build_arith_operands(
    self_obj: object,
    lhs_rust: RustExpr,
    expr_pg_type: str | None,
    op: _ArithOp,
    other: object,
    fallback_rhs: Callable[[], RustExpr],
    *,
    rev: bool,
) -> tuple[object, RustExpr, object, RustExpr, str | None]:
    res_pg, other_pg = resolve_arith_pg_types(expr_pg_type, op, other, rev=rev)
    if (
        not isinstance(other, UntypedParamRef)
        and (rhs_rust := _call_to_rust_value(other)) is not None
    ):
        other_rust = rhs_rust
    elif other_pg is not None and not isinstance(other, (str, bytes)):
        # typing-boundary: numeric/temporal scalar bound with promoted PG type
        other_rust = RustExpr.param(other, other_pg)  # ty: ignore[invalid-argument-type]
    else:
        other_rust = fallback_rhs()
    if rev:
        return other, other_rust, self_obj, lhs_rust, res_pg
    return self_obj, lhs_rust, other, other_rust, res_pg


def _build_floordiv_rust(lhs: RustExpr, rhs: RustExpr, *, is_int: bool) -> RustExpr:
    num = RustExpr.cast(lhs, "numeric") if is_int else lhs
    floored = RustExpr.func("floor", [RustExpr.binary(num, "/", rhs)])
    return RustExpr.cast(floored, "int8") if is_int else floored


def _apply_filter_spec(func: _FuncCallSpec | None, predicate: _ToRustValue) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.filter(...)` can only be applied to aggregate expressions")
    return replace(func, filter_expr=predicate._to_rust_value())


def _apply_within_group_spec(
    func: _FuncCallSpec | None, order_by: tuple[OrderSpec | Orderable, ...]
) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.within_group(...)` can only be applied to aggregate expressions")
    if not order_by:
        raise ValueError("`.within_group(...)` requires at least one OrderSpec")
    specs = tuple(o if isinstance(o, OrderSpec) else o.asc() for o in order_by)
    return replace(func, within_group=specs)


def _apply_over_spec(
    func: _FuncCallSpec | None,
    partition_by: PartitionByArg,
    order_by: OrderByArg,
    frame: WindowFrame | None,
) -> _FuncCallSpec:
    if func is None:
        raise TypeError("`.over(...)` can only be applied to aggregate or window functions")
    if frame is not None and not isinstance(frame, WindowFrame):
        raise TypeError(
            "`.over(frame=...)` requires a typed pg.WindowFrame "
            "(raw SQL frame strings are forbidden)"
        )
    return replace(
        func,
        partition_by=_normalize_partition_by(partition_by),
        order_by=_normalize_order_by_arg(order_by),
        frame=frame,
    )


def _build_in_any_rust(
    lhs: RustExpr, pg_type: str | None, values: Sequence[object] | ParamRefBase
) -> RustExpr:
    if isinstance(values, ParamRefBase):
        pg_ty = values.pg_type or pg_type
        if pg_ty is None:
            raise TypeError(f"pg.param({values.name!r}) requires an explicit Python or PG type")
        return RustExpr.eq_any_slot(lhs, values.name, pg_ty)
    vals: list[PgValue] = list(values)  # ty: ignore[invalid-assignment]
    elem_ty = pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
    return RustExpr.eq_any(lhs, vals, elem_ty)


def _build_ne_all_rust(lhs: RustExpr, pg_type: str | None, values: Sequence[object]) -> RustExpr:
    vals: list[PgValue] = list(values)  # ty: ignore[invalid-assignment]
    elem_ty = pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
    return RustExpr.ne_all(lhs, vals, elem_ty)


def _to_rust_or_param(other: object, pg_type: str) -> RustExpr:
    reject_setting_in_expr(other)
    if (rhs_rust := _call_to_rust_value(other)) is not None:
        return rhs_rust
    # typing-boundary: non-_ToRustValue operand is a scalar literal for the given PG type
    return RustExpr.param(other, pg_type)  # ty: ignore[invalid-argument-type]


def _coerce_param_or_rust(value: object, *, default_pg_type: str) -> RustExpr | None:
    reject_setting_in_expr(value)
    if isinstance(value, ParamRefBase):
        return RustExpr.param_slot(value.name, value.pg_type or default_pg_type)
    return _call_to_rust_value(value)


def _json_key_rust(key: object) -> RustExpr:
    if (rust := _coerce_param_or_rust(key, default_pg_type="text")) is not None:
        return rust
    if isinstance(key, str):
        return RustExpr.param(key, "text")
    if isinstance(key, int) and not isinstance(key, bool):
        return RustExpr.param(key, "int4")
    raise TypeError(f"JSONB key must be str or int, got {type(key).__name__}")


def _json_str_key_rust(key: object) -> RustExpr:
    if (rust := _coerce_param_or_rust(key, default_pg_type="text")) is not None:
        return rust
    if isinstance(key, str):
        return RustExpr.param(key, "text")
    raise TypeError(f".json_has_key(...) expects a str key, got {type(key).__name__}")


def _json_contains_rust(value: object) -> RustExpr:
    if (rust := _coerce_param_or_rust(value, default_pg_type="jsonb")) is not None:
        return rust
    # typing-boundary: JSONB containment probe accepts Pydantic model, dataclass, or JSON dict/list
    return RustExpr.param(value, "jsonb")  # ty: ignore[invalid-argument-type]


def _json_keys_rust(keys: object, *, method: str) -> RustExpr:
    if (rust := _coerce_param_or_rust(keys, default_pg_type="text[]")) is not None:
        return rust
    if isinstance(keys, (str, bytes, bytearray)) or not isinstance(keys, Sequence):
        raise TypeError(f".{method}(...) expects a sequence of str keys, got {type(keys).__name__}")
    key_list = list(keys)
    if not all(isinstance(k, str) for k in key_list):
        raise TypeError(f".{method}(...) keys must all be str")
    return RustExpr.param(key_list, "text[]")


def _validate_expr_alias(name: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise QueryBuildError("Expression .alias(...) requires a non-empty alias name")
    return name


def _collect_subqueries(*sources: object) -> tuple[object, ...]:
    return tuple(sub for src in sources for sub in getattr(src, "_subqueries", ()))


def _resolve_rust_sp(val: object, search_path: str | None, fallback: RustExpr) -> RustExpr:
    fn = getattr(val, "_rust_for_search_path", None)
    if fn is not None and getattr(val, "_subqueries", ()):
        return fn(search_path)
    return fallback


def _resolve_contains_rhs(
    lhs_pg: str | None, other: object, fallback_rhs: Callable[[], RustExpr]
) -> RustExpr:
    if lhs_pg in ("custom:box", "box"):
        if isinstance(other, Point):
            return RustExpr.cast(RustExpr.param(str(other), "custom:point"), "point")
        if isinstance(other, ParamRefBase) and other.pg_type == "custom:point":
            return RustExpr.cast(RustExpr.param_slot(other.name, "custom:point"), "point")
    elem_pg = _RANGE_ELEM_PG_TYPE.get((lhs_pg or "").removeprefix("custom:").upper())
    if elem_pg is not None and not (
        isinstance(other, (ParamRefBase, ExprBase, Range)) or hasattr(other, "_to_rust_value")
    ):
        # typing-boundary: range containment scalar operand verified by PG range element type
        return RustExpr.param(other, elem_pg)  # ty: ignore[invalid-argument-type]
    return fallback_rhs()


def _resolve_contained_by_rhs(
    lhs_pg: str | None, other: object, fallback_rhs: Callable[[], RustExpr]
) -> RustExpr:
    if lhs_pg in ("custom:point", "point"):
        if isinstance(other, Box):
            return RustExpr.cast(RustExpr.param(str(other), "custom:box"), "box")
        if isinstance(other, ParamRefBase) and other.pg_type == "custom:box":
            return RustExpr.cast(RustExpr.param_slot(other.name, "custom:box"), "box")
    return fallback_rhs()


def _validate_infix_op(operator: object, rhs: object) -> InfixOp:
    if not isinstance(operator, InfixOp):
        raise TypeError(
            f".op(...) requires a typed pg.InfixOp descriptor, got {type(operator).__name__}"
        )
    reject_setting_in_expr(rhs)
    return operator
