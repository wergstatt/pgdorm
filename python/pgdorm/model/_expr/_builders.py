"""Core SQL expression builders (`lit`, `param`, `and_`, `or_`, `func`, `cast`, `tuple_`)."""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import overload
from uuid import UUID, uuid4, uuid7

from pgdorm._compat import TypeForm
from pgdorm.enums import ExtractField
from pgdorm.model._expr._ast import (
    BoolCombineNode,
    CastNode,
    ExprNode,
    ExtractNode,
    FilterNode,
    FuncCallOptions,
    FuncNode,
    LitNode,
    OrderSpec,
    TupleNode,
)
from pgdorm.model._expr._builtins import (
    lookup_builtin_func,
    validate_json_safe_func,
    validate_session_safe_func,
)
from pgdorm.model._expr._errors import SchemaLintError
from pgdorm.model._expr._expr import BoolPredicate, BoundExpr, Expr, ExprBase
from pgdorm.model._expr._expr_base import ExprMeta, coerce_bool_predicate
from pgdorm.model._expr._expr_domain import _normalize_order_by
from pgdorm.model._expr._expr_ops import reject_setting, resolve_cast_target, to_expr_node
from pgdorm.model._expr._guc import Setting, SettingValue
from pgdorm.model._expr._idents import validate_sql_func_name
from pgdorm.model._expr._pg_markers import CustomType, Interval
from pgdorm.model._expr._setting import (
    ParamRef,
    SlotBinder,
    TypeDecorator,
)
from pgdorm.model._expr._types import ResolvedType, infer_scalar_pg_type, resolve_pg_type

type _TArg[X] = X | Expr[X] | ParamRef[X]
type _OrderArg = OrderSpec | ExprBase | Sequence[OrderSpec | ExprBase] | None

_RAW_NILADIC = "current_user session_user current_role current_schema current_catalog current_date"
_NILADIC_KEYWORDS = frozenset(_RAW_NILADIC.split())
_RAW_NILADIC_NO_BUILDER = "current_time localtime localtimestamp system_user user"
_NILADIC_ONLY_NO_BUILDER = frozenset(_RAW_NILADIC_NO_BUILDER.split())
_BUILDER_GRAMMAR_KEYWORDS: dict[str, str] = {
    "current_timestamp": (
        "Cannot call SQL grammar keyword 'current_timestamp' via pg.func(); use pg.now() instead."
    ),
    "extract": (
        "Cannot call SQL grammar keyword 'extract' via pg.func(); "
        "use pg.extract(ExtractField.<FIELD>, expr) instead."
    ),
    "cast": (
        "Cannot call SQL grammar keyword 'cast' via pg.func(); use pg.cast(expr, target) instead."
    ),
}
_RAW_SPECIAL_GRAMMAR = (
    "collation treat xmlattributes xmlelement xmlforest xmlnamespaces "
    "xmlparse xmlpi xmlroot xmlserialize xmltable"
)
_SPECIAL_GRAMMAR_ONLY_KEYWORDS = frozenset(_RAW_SPECIAL_GRAMMAR.split())
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_U_INT_PG_TYPES = frozenset({"xid", "xid8", "oid8"})
_SQL_ARG_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _normalize_named_func_args(
    named: Mapping[str, object] | None,
) -> tuple[tuple[str, object], ...]:
    if named is None:
        return ()
    if not isinstance(named, Mapping):
        raise TypeError(f"func(..., named=...) expects a Mapping, got {type(named).__name__}")
    out: list[tuple[str, object]] = []
    for k, v in named.items():
        if not isinstance(k, str) or not _SQL_ARG_NAME_RE.match(k):
            raise ValueError(f"Invalid PostgreSQL named function argument: {k!r}")
        out.append((k, v))
    return tuple(out)


def _validate_pg_lsn(value: object) -> None:
    if not isinstance(value, str):
        raise TypeError(f"expected str for pg_lsn literal, got {type(value).__name__}")
    parts = value.split("/")
    if (
        len(parts) != 2
        or not (1 <= len(parts[0]) <= 8 and 1 <= len(parts[1]) <= 8)
        or any(ch not in _HEX_CHARS for part in parts for ch in part)
    ):
        raise ValueError(f"invalid pg_lsn literal: {value!r}")


def _validate_tid(value: object) -> None:
    if not isinstance(value, tuple):
        raise TypeError(f"expected 2-tuple for PostgreSQL tid, got {type(value).__name__}")
    if len(value) != 2:
        raise ValueError(f"tid tuple must have exactly 2 elements, got {len(value)}")
    if isinstance(value[0], bool) or isinstance(value[1], bool):
        raise TypeError("cannot bind boolean element in PostgreSQL tid")


def _validate_lit_value(value: object, pg_type: str | None) -> None:
    if pg_type in _U_INT_PG_TYPES and isinstance(value, bool):
        raise TypeError(f"cannot bind boolean for PostgreSQL {pg_type}")
    if pg_type == "pg_lsn":
        _validate_pg_lsn(value)
    elif pg_type == "tid":
        _validate_tid(value)


class _DefaultExpr[T](Expr[T]):
    """Hybrid SQL `Expr[T]` also valid as a column `DEFAULT` with optional `client_factory`."""

    __slots__ = ("client_factory", "sql")

    def __init__(
        self, node: ExprNode, *, pg_type: str, sql: str, cf: Callable[[], object] | None = None
    ) -> None:
        super().__init__(node, pg_type=pg_type)
        self.sql = sql
        self.client_factory = cf


def now() -> _DefaultExpr[datetime]:
    """PostgreSQL `now()` expression, valid as both a column default and a SQL scalar expression."""
    return _DefaultExpr(FuncNode(name="now", args=()), pg_type="timestamptz", sql="now()")


def current_date() -> _DefaultExpr[date]:
    """PostgreSQL `CURRENT_DATE`, valid as both a column default and a SQL scalar expression."""
    return _DefaultExpr(
        FuncNode(name="CURRENT_DATE", niladic=True), pg_type="date", sql="CURRENT_DATE"
    )


def uuidv4(*, client_generated: bool = False) -> _DefaultExpr[UUID]:
    """PostgreSQL `gen_random_uuid()`, valid as both a column default and a SQL scalar `Expr`."""
    cf = uuid4 if client_generated else None
    return _DefaultExpr(
        FuncNode(name="gen_random_uuid", args=()), pg_type="uuid", sql="gen_random_uuid()", cf=cf
    )


def uuidv7(*, client_generated: bool = False) -> _DefaultExpr[UUID]:
    """PostgreSQL 18+ `uuidv7()`, valid as both a column default and a SQL scalar `Expr`."""
    cf = uuid7 if client_generated else None
    return _DefaultExpr(FuncNode(name="uuidv7", args=()), pg_type="uuid", sql="uuidv7()", cf=cf)


def lit[T](value: T, pg_type: str | CustomType | TypeForm[object] | None = None) -> Expr[T]:
    reject_setting(value)
    resolved_pg: str | None = None
    if pg_type is not None:
        if isinstance(pg_type, str):
            resolved_pg = pg_type
        elif isinstance(pg_type, CustomType):
            resolved_pg = f"custom:{pg_type.pg_type}"
        else:
            resolved_pg = resolve_pg_type(pg_type).pg_type
    if value is None:
        return Expr(
            LitNode(value=None, pg_type=resolved_pg, is_null_lit=True),
            pg_type=resolved_pg,
            is_null_lit=True,
        )
    if resolved_pg is None:
        resolved_pg = infer_scalar_pg_type(value)
    else:
        _validate_lit_value(value, resolved_pg)
    return Expr(LitNode(value=value, pg_type=resolved_pg), pg_type=resolved_pg)


def param[T](
    name: str,
    py_type: TypeForm[T],
    *,
    pg_type: str | None = None,
    _jsonb_resolver: Callable[[object], ResolvedType] | None = None,
) -> ParamRef[T]:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("param name must be non-empty")
    if pg_type is not None:
        binder = _try_resolve_param_binder(py_type, _jsonb_resolver=_jsonb_resolver)
        return ParamRef(name=name, pg_type=pg_type, py_type=py_type, binder=binder)
    resolved_pg, binder = _resolve_param_type_and_binder(py_type, _jsonb_resolver=_jsonb_resolver)
    return ParamRef(name=name, pg_type=resolved_pg, py_type=py_type, binder=binder)


def _try_resolve_param_binder(
    py_type: object, *, _jsonb_resolver: Callable[[object], ResolvedType] | None
) -> SlotBinder | None:
    try:
        _, binder = _resolve_param_type_and_binder(py_type, _jsonb_resolver=_jsonb_resolver)
    except TypeError, ValueError, LookupError, ImportError:
        return None
    else:
        return binder


def _resolve_param_type_and_binder(
    py_type: object, *, _jsonb_resolver: Callable[[object], ResolvedType] | None
) -> tuple[str, SlotBinder | None]:
    try:
        res = resolve_pg_type(py_type)
    except TypeError as exc:
        if _jsonb_resolver is None:
            raise
        try:
            res = _jsonb_resolver(py_type)
        except SchemaLintError:
            raise exc from None
    return res.pg_type, _binder_from_resolved(res)


def _binder_from_resolved(res: ResolvedType) -> SlotBinder | None:
    dec = res.type_decorator
    if not isinstance(dec, TypeDecorator):
        # coverage-boundary: ResolvedType.type_decorator is TypeDecorator or None
        return None  # pragma: no cover
    is_arr = res.pg_type.endswith("[]") and not str(dec.impl).endswith("[]")
    return SlotBinder(fn=dec.process_bind_param, elementwise=is_arr)


def _combine_bool_preds(op: str, preds: tuple[BoolPredicate | None, ...]) -> Expr[bool] | None:
    live = [coerce_bool_predicate(p, context=f"{op.lower()}_()") for p in preds if p is not None]
    if not live:
        return None
    if len(live) == 1:
        p0 = live[0]
        return Expr(p0._as_expr_node(), pg_type="bool", slot_binders=p0._slot_binders)
    items: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for p in live:
        n = p._as_expr_node()
        if isinstance(n, BoolCombineNode) and n.op == op:
            items.extend(n.items)
        else:
            items.append(n)
        binders.extend(p._slot_binders)
    return Expr(
        BoolCombineNode(op=op, items=tuple(items)), pg_type="bool", slot_binders=tuple(binders)
    )


@overload
def and_(first: BoolPredicate, /, *rest: BoolPredicate | None) -> Expr[bool]: ...
@overload
def and_(
    first: BoolPredicate | None, second: BoolPredicate, /, *rest: BoolPredicate | None
) -> Expr[bool]: ...
@overload
def and_(*preds: BoolPredicate | None) -> Expr[bool] | None: ...
def and_(*preds: BoolPredicate | None) -> Expr[bool] | None:
    return _combine_bool_preds("AND", preds)


@overload
def or_(first: BoolPredicate, /, *rest: BoolPredicate | None) -> Expr[bool]: ...
@overload
def or_(
    first: BoolPredicate | None, second: BoolPredicate, /, *rest: BoolPredicate | None
) -> Expr[bool]: ...
@overload
def or_(*preds: BoolPredicate | None) -> Expr[bool] | None: ...
def or_(*preds: BoolPredicate | None) -> Expr[bool] | None:
    return _combine_bool_preds("OR", preds)


def _validate_func_grammar(name: str) -> None:
    low = name.lower()
    bare = low.split(".", 1)[1] if low.startswith("pg_catalog.") else low
    if bare in _NILADIC_KEYWORDS:
        raise SchemaLintError(
            f"Cannot call niladic SQL keyword {bare!r} via pg.func(); use pg.{bare}() instead."
        )
    if bare in _NILADIC_ONLY_NO_BUILDER:
        raise SchemaLintError(f"Cannot call niladic SQL keyword {bare!r} via pg.func().")
    if (builder_msg := _BUILDER_GRAMMAR_KEYWORDS.get(bare)) is not None:
        raise SchemaLintError(builder_msg)
    if bare in _SPECIAL_GRAMMAR_ONLY_KEYWORDS:
        raise SchemaLintError(
            f"SQL grammar construct {bare!r} uses dedicated SQL syntax and cannot be called "
            "via pg.func()."
        )


def _func_int_type(arg: object) -> str | None:
    return "int4" if type(arg) is int and -(2**31) <= arg < 2**31 else None


def build_func_expr(
    name: str,
    args: tuple[object, ...],
    *,
    options: FuncCallOptions | None = None,
) -> Expr[object]:
    valid_name = validate_sql_func_name(name)
    _validate_func_grammar(valid_name)
    validate_session_safe_func(valid_name, args)
    validate_json_safe_func(valid_name)
    opts = options or FuncCallOptions()
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    for arg in args:
        reject_setting(arg)
        n, b = to_expr_node(arg, expected_pg_type=_func_int_type(arg))
        nodes.append(n)
        binders.extend(b)
    named_nodes: list[tuple[str, ExprNode]] = []
    for arg_name, arg_val in opts.named_args:
        reject_setting(arg_val)
        n, b = to_expr_node(arg_val, expected_pg_type=_func_int_type(arg_val))
        named_nodes.append((arg_name, n))
        binders.extend(b)
    for sp in (*opts.order_by, *opts.within_group):
        assert isinstance(sp.expr, ExprBase)
        binders.extend(sp.expr._slot_binders)
    meta = lookup_builtin_func(valid_name)
    is_agg = opts.is_aggregate or (meta is not None and meta.kind == "aggregate")
    is_win = opts.is_window or (meta is not None and meta.kind == "window")
    fn_node: ExprNode = FuncNode(
        name=valid_name,
        args=tuple(nodes),
        named_args=tuple(named_nodes),
        distinct=opts.distinct,
        order_by=opts.order_by,
        within_group=opts.within_group,
        is_aggregate=is_agg,
        is_window=is_win,
    )
    if opts.filter_expr is not None:
        pred = coerce_bool_predicate(opts.filter_expr, context="FILTER (WHERE ...)")
        binders.extend(pred._slot_binders)
        fn_node = FilterNode(agg=fn_node, predicate=pred._as_expr_node())
    return Expr(fn_node, pg_type=opts.pg_type, slot_binders=tuple(binders))


_OMITTED_RETURNS = object()


class _FuncNamespace:
    """Callable SQL function builder supporting both `func('lower', x)` and `func.lower(x)`."""

    __slots__ = ()

    @overload
    def __call__(
        self,
        name: str,
        *args: object,
        named: Mapping[str, object] | None = None,
        returns: None,
        order_by: _OrderArg = None,
    ) -> Expr[None]: ...
    @overload
    def __call__[R](
        self,
        name: str,
        *args: object,
        named: Mapping[str, object] | None = None,
        returns: TypeForm[R],
        order_by: _OrderArg = None,
    ) -> Expr[R]: ...
    @overload
    def __call__(
        self,
        name: str,
        *args: object,
        named: Mapping[str, object] | None = None,
        order_by: _OrderArg = None,
    ) -> Expr[object]: ...
    def __call__(
        self,
        name: str,
        *args: object,
        named: Mapping[str, object] | None = None,
        returns: object = _OMITTED_RETURNS,
        order_by: _OrderArg = None,
    ) -> Expr[object]:
        return self._call_impl(name, args, named=named, returns=returns, order_by=order_by)

    def _call_impl(
        self,
        name: str,
        args: tuple[object, ...],
        *,
        named: Mapping[str, object] | None = None,
        returns: object = _OMITTED_RETURNS,
        order_by: _OrderArg = None,
    ) -> Expr[object]:
        if returns is _OMITTED_RETURNS:
            pg_t: str | None = None
        elif returns is None or returns is type(None):
            pg_t = "void"
        else:
            pg_t = resolve_pg_type(returns).pg_type
        order_specs = _normalize_order_by(order_by)
        named_pairs = _normalize_named_func_args(named)
        return build_func_expr(
            name,
            args,
            options=FuncCallOptions(pg_type=pg_t, named_args=named_pairs, order_by=order_specs),
        )

    def __getattr__(self, name: str) -> Callable[..., Expr[object]]:
        if name.startswith("_"):
            raise AttributeError(name)

        def _invoke(
            *args: object,
            named: Mapping[str, object] | None = None,
            returns: object = _OMITTED_RETURNS,
            order_by: _OrderArg = None,
        ) -> Expr[object]:
            return self._call_impl(name, args, named=named, returns=returns, order_by=order_by)

        return _invoke


func = _FuncNamespace()


@overload
def cast[R](value: object, target: TypeForm[R], *, returns: None = None) -> Expr[R]: ...
@overload
def cast[R](value: object, target: str | CustomType, *, returns: TypeForm[R]) -> Expr[R]: ...
def cast(value: object, target: object, *, returns: object = None) -> Expr[object]:
    reject_setting(value)
    pg_t = resolve_cast_target(target, returns=returns)
    inner, binders = to_expr_node(value)
    out_pg = pg_t.removeprefix("custom:") if pg_t in ("custom:point", "custom:box") else pg_t
    ext_schema = (
        target.extension.schema
        if isinstance(target, CustomType)
        and target.extension is not None
        and target.extension.schema not in (None, "public")
        else None
    )
    node = CastNode(expr=inner, pg_type=pg_t)
    if ext_schema is not None:
        return BoundExpr(
            node, pg_type=out_pg, slot_binders=binders, meta=ExprMeta(ext_schema=ext_schema)
        )
    return Expr(node, pg_type=out_pg, slot_binders=binders)


def extract(
    field: ExtractField,
    expr: ExprBase | date | datetime | time | timedelta | Interval,
) -> Expr[Decimal]:
    if not isinstance(field, ExtractField):
        raise TypeError(f"extract() field must be ExtractField, got {type(field).__name__}")
    inner, binders = to_expr_node(expr)
    return Expr(ExtractNode(field=field, expr=inner), pg_type="numeric", slot_binders=binders)


@overload
def tuple_[T1](a: _TArg[T1]) -> Expr[tuple[T1]]: ...
@overload
def tuple_[T1, T2](a: _TArg[T1], b: _TArg[T2]) -> Expr[tuple[T1, T2]]: ...
@overload
def tuple_[T1, T2, T3](a: _TArg[T1], b: _TArg[T2], c: _TArg[T3]) -> Expr[tuple[T1, T2, T3]]: ...
@overload
def tuple_[T1, T2, T3, T4](
    a: _TArg[T1], b: _TArg[T2], c: _TArg[T3], d: _TArg[T4]
) -> Expr[tuple[T1, T2, T3, T4]]: ...
@overload
def tuple_(*items: object) -> Expr[tuple[object, ...]]: ...
def tuple_(*items: object) -> Expr[tuple[object, ...]]:
    if not items:
        raise ValueError("pg.tuple_() requires at least one element.")
    nodes: list[ExprNode] = []
    binders: list[tuple[str, SlotBinder]] = []
    item_binders: list[SlotBinder | None] = []
    item_ext_schemas: list[str | None] = []
    for item in items:
        n, b = to_expr_node(item)
        nodes.append(n)
        binders.extend(b)
        item_binders.append(item._col_slot_binder() if isinstance(item, ExprBase) else None)
        item_ext_schemas.append(item._expr_ext_schema() if isinstance(item, ExprBase) else None)
    node = TupleNode(items=tuple(nodes))
    if any(item_binders) or any(item_ext_schemas):
        meta = ExprMeta(
            tuple_binders=tuple(item_binders),
            tuple_ext_schemas=tuple(item_ext_schemas),
        )
        return BoundExpr(node, slot_binders=tuple(binders), meta=meta)
    return Expr(node, slot_binders=tuple(binders))


def setting[T: SettingValue](name: str, value_type: type[T]) -> Setting[T]:
    return Setting(name=name, value_type=value_type)
