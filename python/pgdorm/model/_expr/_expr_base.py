"""Non-generic expression base (`ExprBase`), `BoolPredicate`, and boolean coercion guard."""

from collections.abc import Sequence

from pgdorm.model._expr import _ast as _a
from pgdorm.model._expr import _ddl_sql as _ds
from pgdorm.model._expr._setting import OrderSpec, SlotBinder

type _Binders = tuple[tuple[str, SlotBinder], ...]
type _NodeBinders = tuple[_a.ExprNode, _Binders]
type _NodeTyBinders = tuple[_a.ExprNode, str | None, _Binders]
type _PBy = ExprBase | str | Sequence[ExprBase | str] | None
type _OBy = OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None


class ExprBase:
    """Common non-generic base for `Col[T]` and `Expr[T]` holding shared SQL metadata & helpers."""

    __slots__ = ()
    _pg_type: str | None
    _slot_binders: _Binders
    _is_null_lit: bool

    def _as_expr_node(self) -> _a.ExprNode:
        raise NotImplementedError

    @property
    def node(self) -> _a.ExprNode:
        return self._as_expr_node()

    def _col_slot_binder(self) -> SlotBinder | None:
        return None

    def to_ddl_sql(self) -> str:
        return _ds.to_ddl_sql(self._as_expr_node())

    def to_policy_sql(self) -> str:
        return _ds.to_policy_sql(self._as_expr_node())

    @property
    def _tuple_types(self) -> tuple[str, ...]:
        n = self._as_expr_node()
        if isinstance(n, _a.TupleNode):
            typed_nodes = (
                _a.ColNode,
                _a.LitNode,
                _a.ParamNode,
                _a.CastNode,
                _a.ExcludedNode,
                _a.OldNewNode,
                _a.SubqueryNode,
            )
            return tuple(
                (i.pg_type or "text") if isinstance(i, typed_nodes) else "text" for i in n.items
            )
        return ()

    @property
    def _subqueries(self) -> tuple[object, ...]:
        return _ds.collect_subquery_nodes(self._as_expr_node())

    def policy_subqueries(self) -> tuple[_a.PolicySubqueryCheck, ...]:
        return _ds.policy_subqueries(self._as_expr_node())

    def contains_aggregate(self) -> bool:
        return _ds.contains_aggregate(self._as_expr_node())

    def contains_window(self) -> bool:
        return _ds.contains_window(self._as_expr_node())

    def __bool__(self) -> bool:
        raise TypeError(
            "Boolean truth value of SQL Col/Expr is undefined; use &, |, ~, or .is_null()."
        )

    def __getattr__(self, name: str) -> object:
        if name in ("in_", "is_in"):
            raise AttributeError(
                f"{type(self).__name__!r} has no attribute {name!r}. "
                "Did you mean '.in_any()'? (pgdorm emits '= ANY($1)' for constant SQL shape)"
            )
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    __hash__ = object.__hash__

    def __and__(self, other: object) -> ExprBase:
        raise NotImplementedError

    def __or__(self, other: object) -> ExprBase:
        raise NotImplementedError

    def __invert__(self) -> ExprBase:
        raise NotImplementedError

    def alias(self, name: str) -> ExprBase:
        raise NotImplementedError

    def asc(self, *, nulls_first: bool | None = None, nulls_last: bool | None = None) -> OrderSpec:
        return OrderSpec(
            expr=self, descending=False, nulls_first=nulls_first, nulls_last=nulls_last
        )

    def desc(self, *, nulls_first: bool | None = None, nulls_last: bool | None = None) -> OrderSpec:
        return OrderSpec(expr=self, descending=True, nulls_first=nulls_first, nulls_last=nulls_last)


def coerce_bool_predicate(val: object, *, context: str) -> ExprBase:
    """Validate that `val` is a boolean `Expr[bool]` or `Col[bool]` (never a raw string or int)."""
    if not isinstance(val, ExprBase):
        raise TypeError(
            f"{context} requires a typed pg.Expr[bool] or pg.Col[bool], got {type(val).__name__}"
        )
    if val._pg_type is not None and val._pg_type != "bool":
        msg = f"{context} requires a boolean pg.Expr[bool] or pg.Col[bool], got {val._pg_type!r}"
        raise TypeError(msg)
    return val


__all__ = [
    "ExprBase",
    "_Binders",
    "_NodeBinders",
    "_NodeTyBinders",
    "_OBy",
    "_PBy",
    "coerce_bool_predicate",
]
