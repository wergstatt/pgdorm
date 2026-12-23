"""Subquery-carrying `Expr` subclasses and expression node factories."""

from collections.abc import Callable
from string.templatelib import Template

import pgdorm.model._expr._core as _c
import pgdorm.model._expr._expr_build as _eb
import pgdorm.model._expr._expr_ops as _eo
import pgdorm.model._expr._methods as _m
import pgdorm.model._expr._templates as _tpl
from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._types_custom import PgValue


class _SubqueryCarrierExpr[T = PgValue, S = object](_m.Expr[T]):
    __slots__ = ("_recompile", "_subqueries")
    _subqueries: tuple[S, ...]
    _recompile: Callable[[str | None], RustExpr]

    def __init__(
        self,
        rust: RustExpr,
        *,
        subqueries: tuple[S, ...],
        recompile: Callable[[str | None], RustExpr],
        pg_type: str | None = None,
        alias: str | None = None,
        tuple_types: tuple[str, ...] | None = None,
        func: _eo._FuncCallSpec | None = None,
        slot_binders: _eb.SlotBinders = (),
    ) -> None:
        super().__init__(
            rust,
            pg_type=pg_type,
            alias=alias,
            tuple_types=tuple_types,
            func=func,
            slot_binders=slot_binders,
        )
        self._subqueries = subqueries
        self._recompile = recompile

    def _rust_for_search_path(self, search_path: str | None) -> RustExpr:
        return self._rust if search_path is None else self._recompile(search_path)

    def alias(self, name: str) -> _m.AliasedExpr[T]:
        _c._validate_expr_alias(name)
        return _AliasedSubqueryCarrierExpr(
            self._rust,
            subqueries=self._subqueries,
            recompile=self._recompile,
            pg_type=self._pg_type,
            alias=name,
            func=self._func,
            slot_binders=self._slot_binders,
        )


class _AliasedSubqueryCarrierExpr[T = PgValue, S = object](
    _SubqueryCarrierExpr[T, S], _m.AliasedExpr[T]
):
    __slots__ = ()


def _build_carrier[R](
    rust: RustExpr,
    subs: tuple[object, ...],
    recompile: Callable[[str | None], RustExpr],
    binders: _eb.SlotBinders,
    pg_type: str | None,
) -> _m.Expr[R]:
    return _SubqueryCarrierExpr(
        rust, subqueries=subs, recompile=recompile, pg_type=pg_type, slot_binders=binders
    )


def _make_expr[R](
    rust_expr: RustExpr,
    *sources: object,
    pg_type: str | None = None,
    recompile: Callable[[str | None], RustExpr],
) -> _m.Expr[R]:
    return _m._wrap_expr(
        rust_expr,
        _c._collect_subqueries(*sources),
        recompile,
        _eb.collect_slot_binders(*sources),
        pg_type,
    )


def _binary_expr[R](
    op: _c.BinaryExprOp,
    lhs: object,
    lhs_rust: RustExpr,
    rhs: object,
    rhs_rust: RustExpr,
    *,
    pg_type: str | None = None,
) -> _m.Expr[R]:
    rust, subs, rec, binders = _eb.build_binary_parts(op, lhs, lhs_rust, rhs, rhs_rust)
    return _m._wrap_expr(rust, subs, rec, binders, pg_type)


def _unary_expr[R](
    fn: Callable[[RustExpr], RustExpr],
    src: object,
    src_rust: RustExpr,
    *,
    pg_type: str | None = None,
) -> _m.Expr[R]:
    return _m._wrap_expr(
        fn(src_rust),
        _c._collect_subqueries(src),
        lambda sp: fn(_c._resolve_rust_sp(src, sp, src_rust)),
        _eb.collect_slot_binders(src),
        pg_type,
    )


def concat_template(template: Template) -> _m.Expr[str]:
    """Compose a PostgreSQL `concat(...)` expression from a PEP 750 t-string template.

    Static segments are bound as `$N::text` parameters and are never parsed as SQL.
    """
    return _m._wrap_expr(*_tpl.build_concat_template_parts(template))


_m._register_carrier_builder(_build_carrier)
