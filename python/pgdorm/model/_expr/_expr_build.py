"""Named expression base and stateless expression-node factory helpers."""

from collections.abc import Callable, Sequence

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._core import (
    BinaryExprOp,
    ExprArg,
    ExprBase,
    _build_arith_operands,
    _build_floordiv_rust,
    _build_in_any_rust,
    _collect_subqueries,
    _resolve_cast_pg_type,
    _resolve_rust_sp,
    _validate_infix_op,
)
from pgdorm.model._expr._expr_ops import OrderSpec, ParamRefBase, SlotBinder
from pgdorm.model._expr._types import SCALAR_PG_TYPES, CustomType
from pgdorm.model._expr._types_custom import InfixOp, PgValue, TypeFormLike

type SlotBinders = tuple[tuple[str, SlotBinder], ...]


def _item_slot_binders(item: object) -> SlotBinders:
    if isinstance(item, ExprBase):
        return item._slot_binders
    if isinstance(item, OrderSpec):
        return item._get_slot_binders()
    if isinstance(item, ParamRefBase):
        binder = item._slot_binder()
        return ((item.name, binder),) if binder is not None else ()
    return ()


def collect_slot_binders(*sources: object) -> SlotBinders:
    out: list[tuple[str, SlotBinder]] = []
    for src in sources:
        out.extend(_item_slot_binders(src))
    return tuple(out)


def _iter_arg_items(arg: object) -> tuple[object, ...]:
    if isinstance(arg, Sequence) and not isinstance(
        arg, (str, bytes, bytearray, ExprBase, OrderSpec)
    ):
        return tuple(arg)
    return (arg,)


def collect_window_slot_binders(partition_by: object, order_by: object) -> SlotBinders:
    return collect_slot_binders(*_iter_arg_items(partition_by), *_iter_arg_items(order_by))


def _pair_binder_for(target: object, other: object) -> SlotBinders:
    if isinstance(target, ParamRefBase):
        if (binder := target._slot_binder() or SlotBinder.from_col(other)) is not None:
            return ((target.name, binder),)
        return ()
    return _item_slot_binders(target)


def collect_pair_slot_binders(lhs: object, rhs: object) -> SlotBinders:
    return (*_pair_binder_for(lhs, rhs), *_pair_binder_for(rhs, lhs))


def collect_between_slot_binders(lhs: object, lo: object, hi: object) -> SlotBinders:
    return (*_item_slot_binders(lhs), *_pair_binder_for(lo, lhs), *_pair_binder_for(hi, lhs))


class NamedExprBase(ExprBase):
    """Non-generic base for expressions carrying a known SQL output column name."""

    __slots__ = ()

    @property
    def name(self) -> str:
        if self._alias is not None:
            return self._alias
        assert self._col_ref is not None
        return self._col_ref[1]


def build_floordiv_parts(
    lhs: object,
    lhs_rust: RustExpr,
    expr_pg_type: str | None,
    other: object,
    fallback_rhs: Callable[[], RustExpr],
    *,
    rev: bool,
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders, str | None]:
    lo, lr, ro, rr, pg = _build_arith_operands(
        lhs, lhs_rust, expr_pg_type, "/", other, fallback_rhs, rev=rev
    )
    is_int = pg not in ("numeric", "float8")
    rust = _build_floordiv_rust(lr, rr, is_int=is_int)
    res_pg = "int8" if is_int else pg

    def _recompile(sp: str | None) -> RustExpr:
        return _build_floordiv_rust(
            _resolve_rust_sp(lo, sp, lr), _resolve_rust_sp(ro, sp, rr), is_int=is_int
        )

    return rust, _collect_subqueries(lo, ro), _recompile, collect_pair_slot_binders(lo, ro), res_pg


def build_between_parts(
    lhs: object,
    lr: RustExpr,
    lo: object,
    lo_r: RustExpr,
    hi: object,
    hi_r: RustExpr,
    *,
    neg: bool,
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders]:
    rust = RustExpr.between(lr, lo_r, hi_r, neg)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.between(
            _resolve_rust_sp(lhs, sp, lr),
            _resolve_rust_sp(lo, sp, lo_r),
            _resolve_rust_sp(hi, sp, hi_r),
            neg,
        )

    return (
        rust,
        _collect_subqueries(lhs, lo, hi),
        _recompile,
        collect_between_slot_binders(lhs, lo, hi),
    )


def build_custom_op_parts[R = PgValue](
    lhs: object,
    lr: RustExpr,
    operator: InfixOp[R],
    rhs: ExprArg,
    rhs_fn: Callable[[], RustExpr],
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders, str | None]:
    op_desc = _validate_infix_op(operator, rhs)
    rr = rhs_fn()
    rust = RustExpr.custom_op(lr, op_desc.symbol, rr)
    pg_type = SCALAR_PG_TYPES.get(op_desc.returns)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.custom_op(
            _resolve_rust_sp(lhs, sp, lr), op_desc.symbol, _resolve_rust_sp(rhs, sp, rr)
        )

    return (
        rust,
        _collect_subqueries(lhs, rhs),
        _recompile,
        collect_pair_slot_binders(lhs, rhs),
        pg_type,
    )


def build_at_tz_parts(
    lhs: object, lr: RustExpr, tz: object
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders]:
    # typing-boundary: tz is str | Expr[str] validated by ExprOpsMixin.at_time_zone
    rr = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")  # ty: ignore[invalid-argument-type]
    rust = RustExpr.at_time_zone(lr, rr)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.at_time_zone(_resolve_rust_sp(lhs, sp, lr), _resolve_rust_sp(tz, sp, rr))

    return rust, _collect_subqueries(lhs, tz), _recompile, collect_slot_binders(lhs, tz)


def build_cast_parts(
    pg_type: str | CustomType | TypeFormLike, *, has_returns: bool
) -> tuple[str, Callable[[RustExpr], RustExpr]]:
    ty = _resolve_cast_pg_type(pg_type, has_returns=has_returns)
    return ty, lambda r: RustExpr.cast(r, ty)


def build_collate_fn(collation: str) -> Callable[[RustExpr], RustExpr]:
    return lambda r: RustExpr.collate(r, collation)


def build_unary_parts(
    fn: Callable[[RustExpr], RustExpr], src: object, sr: RustExpr
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders]:
    return (
        fn(sr),
        _collect_subqueries(src),
        lambda sp: fn(_resolve_rust_sp(src, sp, sr)),
        collect_slot_binders(src),
    )


def build_in_any_parts(
    lhs: object,
    lhs_rust: RustExpr,
    pg_type: str | None,
    values: Sequence[object] | ParamRefBase,
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders]:
    return (
        _build_in_any_rust(lhs_rust, pg_type, values),
        _collect_subqueries(lhs),
        lambda sp: _build_in_any_rust(_resolve_rust_sp(lhs, sp, lhs_rust), pg_type, values),
        collect_slot_binders(lhs, values),
    )


def build_binary_parts(
    op: BinaryExprOp,
    lhs: object,
    lhs_rust: RustExpr,
    rhs: object,
    rhs_rust: RustExpr,
    *,
    inherit_decorator: bool = True,
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders]:
    rust = RustExpr.binary(lhs_rust, op, rhs_rust)
    subs = _collect_subqueries(lhs, rhs)
    binders = (
        collect_pair_slot_binders(lhs, rhs) if inherit_decorator else collect_slot_binders(lhs, rhs)
    )

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.binary(
            _resolve_rust_sp(lhs, sp, lhs_rust), op, _resolve_rust_sp(rhs, sp, rhs_rust)
        )

    return rust, subs, _recompile, binders
