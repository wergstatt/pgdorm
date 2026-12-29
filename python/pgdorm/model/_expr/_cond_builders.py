"""Conditional and variadic SQL builders (`case`, `coalesce`, `nullif`, `greatest`, `least`)."""

from collections.abc import Sequence
from typing import overload

from pgdorm._compat import TypeForm
from pgdorm.model._expr._ast import CaseNode, ExprNode, FuncNode
from pgdorm.model._expr._errors import QueryBuildError
from pgdorm.model._expr._expr import BoolPredicate, BoundExpr, Expr, ExprBase, NamedExpr, ValueExpr
from pgdorm.model._expr._expr_base import ExprMeta, coerce_bool_predicate
from pgdorm.model._expr._expr_ops import reject_setting, to_expr_node
from pgdorm.model._expr._setting import ParamRef, SlotBinder
from pgdorm.model._expr._types import infer_scalar_pg_type, resolve_pg_type

type _V[T] = ValueExpr[T]
type _VN[T] = ValueExpr[T | None] | None
type _TN[T] = T | ValueExpr[T | None] | None
type _W[T] = tuple[BoolPredicate, T]
type _WT[T] = _W[T | _V[T]]
type _WN[T] = _W[T | _V[T] | None]
type _PG[T] = str | TypeForm[T] | None


def _infer_sibling_pg_type(values: Sequence[object]) -> str | None:
    for v in values:
        if v is None or (isinstance(v, ExprBase) and v._is_null_lit):
            continue
        if isinstance(v, ExprBase):
            if v._pg_type is not None:
                return v._pg_type
        elif isinstance(v, ParamRef):
            return v.pg_type
        elif (inferred := infer_scalar_pg_type(v)) is not None:
            return inferred
    return None


def _has_typed_expr_sibling(values: Sequence[object]) -> str | None:
    for v in values:
        if isinstance(v, ExprBase) and v._pg_type is not None:
            return v._pg_type
        if isinstance(v, ParamRef):
            return v.pg_type
    return None


def _src_binder_of(expr: ExprBase) -> tuple[ExprBase | None, SlotBinder | None]:
    if expr._source_col is not None:
        return expr._source_col, expr._col_slot_binder()
    if (b := expr._col_slot_binder()) is not None:
        return (None if isinstance(expr, (NamedExpr, BoundExpr)) else expr), b
    return None, None


def _infer_sibling_source(
    values: Sequence[object],
) -> tuple[ExprBase | None, SlotBinder | None, str | None]:
    src: ExprBase | None = None
    binder: SlotBinder | None = None
    ext_schema: str | None = None
    for v in values:
        if not isinstance(v, ExprBase):
            continue
        if ext_schema is None:
            ext_schema = v._expr_ext_schema()
        if binder is None and src is None:
            src, binder = _src_binder_of(v)
    return src, binder, ext_schema


@overload
def case[S: (str, bytes, bool, int)](
    *whens: _WT[S], else_: S | _V[S], pg_type: str | None = None
) -> Expr[S]: ...
@overload
def case[T](*whens: _W[_V[T]], else_: _V[T], pg_type: str | None = None) -> Expr[T]: ...
@overload
def case[T](*whens: _W[_V[T]], else_: T, pg_type: str | None = None) -> Expr[T]: ...
@overload
def case[T](*whens: _WT[T], else_: T | _V[T], pg_type: str | None = None) -> Expr[T]: ...
@overload
def case[T](*whens: _WT[T], else_: T | _V[T], pg_type: TypeForm[T]) -> Expr[T]: ...
@overload
def case[S: (str, bytes, bool, int)](
    *whens: _WN[S], else_: S | _V[S] | None = ..., pg_type: str | None = None
) -> Expr[S | None]: ...
@overload
def case[T](
    *whens: _W[_V[T] | None], else_: _V[T] | T | None = ..., pg_type: _PG[T] = None
) -> Expr[T | None]: ...
@overload
def case[T](*whens: _WN[T], else_: T | _V[T] | None, pg_type: _PG[T] = None) -> Expr[T | None]: ...
@overload
def case[T](*whens: _WN[T], pg_type: _PG[T] = None) -> Expr[T | None]: ...
def case(
    *whens: tuple[BoolPredicate, object],
    else_: object = ...,
    pg_type: str | TypeForm[object] | None = None,
) -> Expr[object]:
    if not whens:
        raise ValueError("pg.case() requires at least one (condition, value) pair.")
    results = [val for _, val in whens]
    if else_ is not ...:
        results.append(else_)
    explicit_pg: str | None = None
    if pg_type is not None:
        explicit_pg = pg_type if isinstance(pg_type, str) else resolve_pg_type(pg_type).pg_type
    expr_sibling = _has_typed_expr_sibling(results)
    bind_sibling = explicit_pg or _infer_sibling_pg_type(results)
    sib_src, sib_binder, sib_ext = _infer_sibling_source(results)
    when_nodes: list[tuple[ExprNode, ExprNode]] = []
    binders: list[tuple[str, SlotBinder]] = []
    for cond, val in whens:
        c_expr = coerce_bool_predicate(cond, context="case() condition")
        binders.extend(c_expr._slot_binders)
        v_node, b = to_expr_node(val, expected_pg_type=bind_sibling, col_binder=sib_binder)
        binders.extend(b)
        when_nodes.append((c_expr._as_expr_node(), v_node))
    else_node: ExprNode | None = None
    if else_ is not ...:
        else_node, b = to_expr_node(else_, expected_pg_type=bind_sibling, col_binder=sib_binder)
        binders.extend(b)
    out_pg = explicit_pg or expr_sibling
    if (
        out_pg
        and out_pg.startswith("custom:")
        and not any(isinstance(v, ParamRef) for v in results)
    ):
        out_pg = out_pg.removeprefix("custom:")
    node = CaseNode(whens=tuple(when_nodes), else_expr=else_node)
    if sib_src is not None or sib_binder is not None or sib_ext is not None:
        meta = ExprMeta(source_col=sib_src, col_binder=sib_binder, ext_schema=sib_ext)
        return BoundExpr(node, pg_type=out_pg, slot_binders=tuple(binders), meta=meta)
    return Expr(node, pg_type=out_pg, slot_binders=tuple(binders))


def _variadic_sibling_func(
    name: str, args: tuple[object, ...], *, min_args: int = 2
) -> Expr[object]:
    if len(args) < min_args:
        word = "two" if min_args == 2 else str(min_args)
        raise QueryBuildError(f"pg.{name}() requires at least {word} arguments.")
    for a in args:
        reject_setting(a)
    expr_sibling = _has_typed_expr_sibling(args)
    bind_sibling = _infer_sibling_pg_type(args)
    sib_src, sib_binder, sib_ext = _infer_sibling_source(args)
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for a in args:
        n, b = to_expr_node(a, expected_pg_type=bind_sibling, col_binder=sib_binder)
        nodes.append(n)
        binders.extend(b)
    node = FuncNode(name=name, args=tuple(nodes))
    if sib_src is not None or sib_binder is not None or sib_ext is not None:
        meta = ExprMeta(source_col=sib_src, col_binder=sib_binder, ext_schema=sib_ext)
        return BoundExpr(node, pg_type=expr_sibling, slot_binders=tuple(binders), meta=meta)
    return Expr(node, pg_type=expr_sibling, slot_binders=tuple(binders))


@overload
def coalesce[T](first: None, second: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def coalesce[T](first: None, second: T, *rest: _TN[T]) -> Expr[T]: ...
@overload
def coalesce[T](first: _VN[T], second: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def coalesce[T](first: _TN[T], second: T | _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def coalesce[T](first: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def coalesce[T](first: T, *rest: _TN[T]) -> Expr[T]: ...
def coalesce(*args: object) -> Expr[object]:
    return _variadic_sibling_func("coalesce", args, min_args=2)


@overload
def nullif(a: None, b: None) -> Expr[None]: ...
@overload
def nullif[T](a: _V[T], b: _TN[T]) -> Expr[T | None]: ...
@overload
def nullif[T](a: None, b: _V[T]) -> Expr[T | None]: ...
@overload
def nullif[T](a: None, b: T) -> Expr[T | None]: ...
@overload
def nullif[T](a: _TN[T], b: _TN[T]) -> Expr[T | None]: ...
def nullif(a: object, b: object) -> Expr[object]:
    return _variadic_sibling_func("nullif", (a, b), min_args=2)


@overload
def greatest[T](first: _V[T], *rest: _V[T] | T) -> Expr[T]: ...
@overload
def greatest[T](first: None, second: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def greatest[T](first: None, second: T, *rest: _TN[T]) -> Expr[T]: ...
@overload
def greatest[T](first: _VN[T], second: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def greatest[T](first: _TN[T], second: T | _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def greatest[T](first: T, *rest: T | _V[T]) -> Expr[T]: ...
def greatest(*args: object) -> Expr[object]:
    return _variadic_sibling_func("greatest", args, min_args=2)


@overload
def least[T](first: _V[T], *rest: _V[T] | T) -> Expr[T]: ...
@overload
def least[T](first: None, second: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def least[T](first: None, second: T, *rest: _TN[T]) -> Expr[T]: ...
@overload
def least[T](first: _VN[T], second: _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def least[T](first: _TN[T], second: T | _V[T], *rest: _TN[T]) -> Expr[T]: ...
@overload
def least[T](first: T, *rest: T | _V[T]) -> Expr[T]: ...
def least(*args: object) -> Expr[object]:
    return _variadic_sibling_func("least", args, min_args=2)
