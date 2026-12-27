"""Conditional and variadic SQL builders (`case`, `coalesce`, `nullif`, `greatest`, `least`)."""

from collections.abc import Sequence
from typing import overload

from pgdorm._compat import TypeForm
from pgdorm.model._expr._ast import CaseNode, ExprNode, FuncNode
from pgdorm.model._expr._errors import QueryBuildError
from pgdorm.model._expr._expr import BoolPredicate, Expr, ExprBase, ValueExpr, coerce_bool_predicate
from pgdorm.model._expr._expr_arith import reject_setting, to_expr_node
from pgdorm.model._expr._setting import ParamRef, SlotBinder
from pgdorm.model._expr._types import infer_scalar_pg_type, resolve_pg_type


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


@overload
def case[T](
    *whens: tuple[BoolPredicate, ValueExpr[T]],
    else_: ValueExpr[T],
    pg_type: str | None = None,
) -> Expr[T]: ...
@overload
def case[T](
    *whens: tuple[BoolPredicate, ValueExpr[T]],
    else_: T,
    pg_type: str | None = None,
) -> Expr[T]: ...
@overload
def case[T](
    *whens: tuple[BoolPredicate, T | ValueExpr[T]],
    else_: T | ValueExpr[T],
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T]: ...
@overload
def case[T](
    *whens: tuple[BoolPredicate, ValueExpr[T] | None],
    else_: ValueExpr[T] | T | None = ...,
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T | None]: ...
@overload
def case[T](
    *whens: tuple[BoolPredicate, T | ValueExpr[T] | None],
    else_: T | ValueExpr[T] | None,
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T | None]: ...
@overload
def case[T](
    *whens: tuple[BoolPredicate, T | ValueExpr[T] | None],
    pg_type: str | TypeForm[T] | None = None,
) -> Expr[T | None]: ...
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
    when_nodes: list[tuple[ExprNode, ExprNode]] = []
    binders: list[tuple[str, SlotBinder]] = []
    for cond, val in whens:
        c_expr = coerce_bool_predicate(cond, context="case() condition")
        binders.extend(c_expr._slot_binders)
        v_node, b = to_expr_node(val, expected_pg_type=bind_sibling)
        binders.extend(b)
        when_nodes.append((c_expr._as_expr_node(), v_node))
    else_node: ExprNode | None = None
    if else_ is not ...:
        else_node, b = to_expr_node(else_, expected_pg_type=bind_sibling)
        binders.extend(b)
    out_pg = explicit_pg or expr_sibling
    if (
        out_pg
        and out_pg.startswith("custom:")
        and not any(isinstance(v, ParamRef) for v in results)
    ):
        out_pg = out_pg.removeprefix("custom:")
    return Expr(
        CaseNode(whens=tuple(when_nodes), else_expr=else_node),
        pg_type=out_pg,
        slot_binders=tuple(binders),
    )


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
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for a in args:
        n, b = to_expr_node(a, expected_pg_type=bind_sibling)
        nodes.append(n)
        binders.extend(b)
    return Expr(
        FuncNode(name=name, args=tuple(nodes)), pg_type=expr_sibling, slot_binders=tuple(binders)
    )


@overload
def coalesce[T](first: ValueExpr[T], *rest: ValueExpr[T | None] | T | None) -> Expr[T]: ...
@overload
def coalesce[T](
    first: None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...
@overload
def coalesce[T](first: None, second: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...
@overload
def coalesce[T](
    first: ValueExpr[T | None] | None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...
@overload
def coalesce[T](
    first: T | ValueExpr[T | None] | None,
    second: T | ValueExpr[T],
    *rest: T | ValueExpr[T | None] | None,
) -> Expr[T]: ...
@overload
def coalesce[T](first: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...
def coalesce(*args: object) -> Expr[object]:
    return _variadic_sibling_func("coalesce", args, min_args=2)


@overload
def nullif(a: None, b: None) -> Expr[None]: ...
@overload
def nullif[T](a: ValueExpr[T], b: ValueExpr[T | None] | T | None) -> Expr[T | None]: ...
@overload
def nullif[T](a: None, b: ValueExpr[T]) -> Expr[T | None]: ...
@overload
def nullif[T](a: None, b: T) -> Expr[T | None]: ...
@overload
def nullif[T](
    a: T | ValueExpr[T | None] | None, b: T | ValueExpr[T | None] | None
) -> Expr[T | None]: ...
def nullif(a: object, b: object) -> Expr[object]:
    return _variadic_sibling_func("nullif", (a, b), min_args=2)


@overload
def greatest[T](first: ValueExpr[T], *rest: ValueExpr[T] | T) -> Expr[T]: ...
@overload
def greatest[T](
    first: None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...
@overload
def greatest[T](first: None, second: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...
@overload
def greatest[T](
    first: ValueExpr[T | None] | None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...
@overload
def greatest[T](
    first: T | ValueExpr[T | None] | None,
    second: T | ValueExpr[T],
    *rest: T | ValueExpr[T | None] | None,
) -> Expr[T]: ...
@overload
def greatest[T](first: T, *rest: T | ValueExpr[T]) -> Expr[T]: ...
def greatest(*args: object) -> Expr[object]:
    return _variadic_sibling_func("greatest", args, min_args=2)


@overload
def least[T](first: ValueExpr[T], *rest: ValueExpr[T] | T) -> Expr[T]: ...
@overload
def least[T](
    first: None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...
@overload
def least[T](first: None, second: T, *rest: T | ValueExpr[T | None] | None) -> Expr[T]: ...
@overload
def least[T](
    first: ValueExpr[T | None] | None, second: ValueExpr[T], *rest: ValueExpr[T | None] | T | None
) -> Expr[T]: ...
@overload
def least[T](
    first: T | ValueExpr[T | None] | None,
    second: T | ValueExpr[T],
    *rest: T | ValueExpr[T | None] | None,
) -> Expr[T]: ...
@overload
def least[T](first: T, *rest: T | ValueExpr[T]) -> Expr[T]: ...
def least(*args: object) -> Expr[object]:
    return _variadic_sibling_func("least", args, min_args=2)


__all__ = ["case", "coalesce", "greatest", "least", "nullif"]
