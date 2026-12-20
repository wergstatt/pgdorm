"""Named expression base and stateless expression-node factory helpers."""

from collections.abc import Callable

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._core import (
    BinaryExprOp,
    ExprArg,
    ExprBase,
    _build_arith_operands,
    _build_floordiv_rust,
    _collect_subqueries,
    _resolve_cast_pg_type,
    _resolve_rust_sp,
    _validate_infix_op,
)
from pgdorm.model._expr._types import SCALAR_PG_TYPES, CustomType
from pgdorm.model._expr._types_custom import InfixOp, PgValue, TypeFormLike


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
) -> tuple[RustExpr, object, object, str | None, Callable[[str | None], RustExpr]]:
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

    return rust, lo, ro, res_pg, _recompile


def build_between_parts(
    lhs: object,
    lr: RustExpr,
    lo: object,
    lo_r: RustExpr,
    hi: object,
    hi_r: RustExpr,
    *,
    neg: bool,
) -> tuple[RustExpr, Callable[[str | None], RustExpr]]:
    rust = RustExpr.between(lr, lo_r, hi_r, neg)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.between(
            _resolve_rust_sp(lhs, sp, lr),
            _resolve_rust_sp(lo, sp, lo_r),
            _resolve_rust_sp(hi, sp, hi_r),
            neg,
        )

    return rust, _recompile


def build_custom_op_parts[R = PgValue](
    lhs: object,
    lr: RustExpr,
    operator: InfixOp[R],
    rhs: ExprArg,
    rhs_fn: Callable[[], RustExpr],
) -> tuple[RustExpr, str | None, Callable[[str | None], RustExpr]]:
    op_desc = _validate_infix_op(operator, rhs)
    rr = rhs_fn()
    rust = RustExpr.custom_op(lr, op_desc.symbol, rr)
    pg_type = SCALAR_PG_TYPES.get(op_desc.returns)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.custom_op(
            _resolve_rust_sp(lhs, sp, lr), op_desc.symbol, _resolve_rust_sp(rhs, sp, rr)
        )

    return rust, pg_type, _recompile


def build_at_tz_parts(
    lhs: object, lr: RustExpr, tz: object
) -> tuple[RustExpr, Callable[[str | None], RustExpr]]:
    # typing-boundary: tz is str | Expr[str] validated by ExprOpsMixin.at_time_zone
    rr = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")  # ty: ignore[invalid-argument-type]
    rust = RustExpr.at_time_zone(lr, rr)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.at_time_zone(_resolve_rust_sp(lhs, sp, lr), _resolve_rust_sp(tz, sp, rr))

    return rust, _recompile


def build_cast_parts(
    pg_type: str | CustomType | TypeFormLike, *, has_returns: bool
) -> tuple[str, Callable[[RustExpr], RustExpr]]:
    ty = _resolve_cast_pg_type(pg_type, has_returns=has_returns)
    return ty, lambda r: RustExpr.cast(r, ty)


def build_binary_parts(
    op: BinaryExprOp,
    lhs: object,
    lhs_rust: RustExpr,
    rhs: object,
    rhs_rust: RustExpr,
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr]]:
    rust = RustExpr.binary(lhs_rust, op, rhs_rust)
    subs = _collect_subqueries(lhs, rhs)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.binary(
            _resolve_rust_sp(lhs, sp, lhs_rust), op, _resolve_rust_sp(rhs, sp, rhs_rust)
        )

    return rust, subs, _recompile
