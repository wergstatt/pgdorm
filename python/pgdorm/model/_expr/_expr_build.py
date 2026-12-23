"""Named expression base and stateless expression-node factory helpers."""

from collections.abc import Callable, Sequence
from typing import Protocol

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._core import (
    BinaryExprOp,
    ExprArg,
    ExprBase,
    _ArithOp,
    _build_arith_operands,
    _collect_subqueries,
    _reject_null_operand,
    _resolve_cast_pg_type,
    _resolve_cmp_rhs_override,
    _resolve_contained_by_rhs,
    _resolve_contains_rhs,
    _resolve_rust_sp,
    _validate_expr_alias,
    _validate_infix_op,
)
from pgdorm.model._expr._expr_ops import (
    OrderSpec,
    ParamRefBase,
    SlotBinder,
    _FuncCallSpec,
    _infer_scalar_pg_type,
)
from pgdorm.model._expr._types import SCALAR_PG_TYPES, CustomType
from pgdorm.model._expr._types_custom import InfixOp, PgValue, TypeFormLike

type SlotBinders = tuple[tuple[str, SlotBinder], ...]


class _ExprLhs(Protocol):
    def _lhs_rust(self) -> RustExpr: ...
    def _expr_pg_type(self) -> str | None: ...
    def _rhs_fn(self, other: object, /) -> Callable[[], RustExpr]: ...
    def _null_cmp_error(self, op: str, /) -> TypeError: ...


type ExprParts = tuple[
    RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders, str | None
]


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


def _build_floordiv_rust(lhs: RustExpr, rhs: RustExpr, *, is_int: bool) -> RustExpr:
    num = RustExpr.cast(lhs, "numeric") if is_int else lhs
    floored = RustExpr.func("floor", [RustExpr.binary(num, "/", rhs)])
    return RustExpr.cast(floored, "int8") if is_int else floored


def _build_mod_rust(lhs: RustExpr, rhs: RustExpr, *, pg_type: str | None) -> RustExpr:
    if pg_type == "float8":
        quot = RustExpr.func("floor", [RustExpr.binary(lhs, "/", rhs)])
        return RustExpr.binary(lhs, "-", RustExpr.binary(quot, "*", rhs))
    is_int = pg_type != "numeric"
    num = RustExpr.cast(lhs, "numeric") if is_int else lhs
    rem = RustExpr.binary(RustExpr.binary(RustExpr.binary(num, "%", rhs), "+", rhs), "%", rhs)
    return RustExpr.cast(rem, "int8") if is_int else rem


def build_mod_parts(
    lhs: _ExprLhs, other: object, *, rev: bool
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders, str | None]:
    lo, lr, ro, rr, pg = _build_arith_operands(
        lhs, lhs._lhs_rust(), lhs._expr_pg_type(), "%", other, lhs._rhs_fn(other), rev=rev
    )
    res_pg = pg if pg in ("numeric", "float8") else "int8"
    rust = _build_mod_rust(lr, rr, pg_type=res_pg)

    def _recompile(sp: str | None) -> RustExpr:
        return _build_mod_rust(
            _resolve_rust_sp(lo, sp, lr), _resolve_rust_sp(ro, sp, rr), pg_type=res_pg
        )

    return rust, _collect_subqueries(lo, ro), _recompile, collect_pair_slot_binders(lo, ro), res_pg


def escape_like(text: str, *, escape: str = "\\") -> str:
    """Escape SQL `LIKE`/`ILIKE` wildcards (`%`, `_`) and the escape character itself."""
    if not isinstance(text, str):
        raise TypeError(f"escape_like() expects str, got {type(text).__name__}")
    if not isinstance(escape, str) or len(escape) != 1:
        raise ValueError(f"escape_like(..., escape=...) must be a single character, got {escape!r}")
    escaped = text.replace(escape, escape + escape)
    return escaped.replace("%", f"{escape}%").replace("_", f"{escape}_")


def is_string_pg_type(pg_type: str | None) -> bool:
    if pg_type is None:
        return False
    norm = pg_type.removeprefix("custom:").lower()
    return norm in ("text", "varchar", "char", "bpchar", "citext", "name") or norm.startswith(
        ("varchar(", "char(", "character(")
    )


def build_contains_parts(lhs: _ExprLhs, other: object, *, case_sensitive: bool | None) -> ExprParts:
    pg_type = lhs._expr_pg_type()
    if (
        case_sensitive is not None
        or is_string_pg_type(pg_type)
        or (pg_type is None and isinstance(other, str))
    ):
        cs = True if case_sensitive is None else case_sensitive
        return build_like_match_parts(
            lhs, other, prefix="%", suffix="%", case_sensitive=cs, method="contains"
        )
    rhs = _resolve_contains_rhs(pg_type, other, lhs._rhs_fn(other))
    return (*build_binary_parts("@>", lhs, lhs._lhs_rust(), other, rhs), None)


def build_like_match_parts(
    lhs: _ExprLhs,
    value: object,
    *,
    prefix: str,
    suffix: str,
    case_sensitive: bool,
    method: str,
) -> ExprParts:
    lhs_rust = lhs._lhs_rust()
    _reject_null_operand(value, op=f".{method}()")
    if not isinstance(value, str):
        raise TypeError(
            f".{method}(...) expects a str substring, got {type(value).__name__} "
            "(for dynamic SQL patterns, use `.like(...)` with `pg.escape_like(...)`)"
        )
    if not isinstance(case_sensitive, bool):
        raise TypeError(
            f".{method}(..., case_sensitive=...) expects bool, got {type(case_sensitive).__name__}"
        )
    pat = RustExpr.param(f"{prefix}{escape_like(value)}{suffix}", "text")
    esc = RustExpr.param("\\", "text")
    case_insensitive = not case_sensitive
    rust = RustExpr.like_escape(
        lhs_rust, pat, esc, negated=False, case_insensitive=case_insensitive
    )
    return (
        rust,
        _collect_subqueries(lhs),
        lambda sp: RustExpr.like_escape(
            _resolve_rust_sp(lhs, sp, lhs_rust),
            pat,
            esc,
            negated=False,
            case_insensitive=case_insensitive,
        ),
        collect_slot_binders(lhs),
        None,
    )


def validate_in_any_values(values: object, *, method: str) -> list[PgValue]:
    if isinstance(values, (str, bytes, bytearray, memoryview)):
        raise TypeError(
            f".{method}(...) expects a collection of values (e.g. list or tuple), "
            f"not a bare {type(values).__name__}; wrap a single value in a list."
        )
    if not isinstance(values, Sequence):
        raise TypeError(f".{method}(...) expects a sequence of values, got {type(values).__name__}")
    vals: list[PgValue] = list(values)
    if any(v is None or (isinstance(v, ExprBase) and v._is_null_lit) for v in vals):
        alt = (
            "col.in_any(non_nulls) | col.is_null()"
            if method == "in_any"
            else "col.ne_all(non_nulls) & col.is_not_null()"
        )
        raise TypeError(
            f".{method}(...) forbids None in literal values because SQL `= ANY`/`<> ALL` with "
            f"NULL uses three-valued logic; filter out None and combine with `{alt}`."
        )
    return vals


def _build_in_any_rust(
    lhs: RustExpr, pg_type: str | None, values: Sequence[object] | ParamRefBase
) -> RustExpr:
    if isinstance(values, ParamRefBase):
        pg_ty = values.pg_type or pg_type
        if pg_ty is None:
            raise TypeError(f"pg.param({values.name!r}) requires an explicit Python or PG type")
        return RustExpr.eq_any_slot(lhs, values.name, pg_ty)
    vals = validate_in_any_values(values, method="in_any")
    elem_ty = pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
    return RustExpr.eq_any(lhs, vals, elem_ty)


def build_ne_all_rust(lhs: RustExpr, pg_type: str | None, values: Sequence[object]) -> RustExpr:
    vals = validate_in_any_values(values, method="ne_all")
    elem_ty = pg_type or (_infer_scalar_pg_type(vals[0]) if vals else "text")
    return RustExpr.ne_all(lhs, vals, elem_ty)


def build_floordiv_parts(
    lhs: _ExprLhs, other: object, *, rev: bool
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders, str | None]:
    lo, lr, ro, rr, pg = _build_arith_operands(
        lhs, lhs._lhs_rust(), lhs._expr_pg_type(), "/", other, lhs._rhs_fn(other), rev=rev
    )
    is_int = pg not in ("numeric", "float8")
    rust = _build_floordiv_rust(lr, rr, is_int=is_int)
    res_pg = "int8" if is_int else pg

    def _recompile(sp: str | None) -> RustExpr:
        return _build_floordiv_rust(
            _resolve_rust_sp(lo, sp, lr), _resolve_rust_sp(ro, sp, rr), is_int=is_int
        )

    return rust, _collect_subqueries(lo, ro), _recompile, collect_pair_slot_binders(lo, ro), res_pg


def build_between_parts(lhs: _ExprLhs, lo: object, hi: object, *, neg: bool) -> ExprParts:
    lr, lo_r, hi_r = lhs._lhs_rust(), lhs._rhs_fn(lo)(), lhs._rhs_fn(hi)()
    op = "NOT BETWEEN" if neg else "BETWEEN"
    _reject_null_operand(lo, op=op)
    _reject_null_operand(hi, op=op)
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
        None,
    )


def build_custom_op_parts[R = PgValue](
    lhs: _ExprLhs, operator: InfixOp[R], rhs: ExprArg
) -> tuple[RustExpr, tuple[object, ...], Callable[[str | None], RustExpr], SlotBinders, str | None]:
    lr = lhs._lhs_rust()
    op_desc = _validate_infix_op(operator, rhs)
    rr = lhs._rhs_fn(rhs)()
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


def build_at_tz_parts(lhs: _ExprLhs, tz: object) -> ExprParts:
    lr = lhs._lhs_rust()
    # typing-boundary: tz is str | Expr[str] validated by ExprOpsMixin.at_time_zone
    rr = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")  # ty: ignore[invalid-argument-type]
    rust = RustExpr.at_time_zone(lr, rr)

    def _recompile(sp: str | None) -> RustExpr:
        return RustExpr.at_time_zone(_resolve_rust_sp(lhs, sp, lr), _resolve_rust_sp(tz, sp, rr))

    return rust, _collect_subqueries(lhs, tz), _recompile, collect_slot_binders(lhs, tz), None


def build_cast_expr_parts(
    lhs: _ExprLhs, pg_type: str | CustomType | TypeFormLike, *, has_returns: bool
) -> ExprParts:
    ty = _resolve_cast_pg_type(pg_type, has_returns=has_returns)
    return (*build_unary_parts(lambda r: RustExpr.cast(r, ty), lhs, lhs._lhs_rust()), ty)


def build_arith_parts(
    lhs: _ExprLhs, op: _ArithOp, other: object, *, rev: bool = False
) -> ExprParts:
    lo, lr, ro, rr, pg = _build_arith_operands(
        lhs,
        lhs._lhs_rust(),
        lhs._expr_pg_type(),
        op,
        other,
        lhs._rhs_fn(other),
        rev=rev,
    )
    return (*build_binary_parts(op, lo, lr, ro, rr), pg)


def build_contained_by_parts(lhs: _ExprLhs, other: object) -> ExprParts:
    rhs = _resolve_contained_by_rhs(lhs._expr_pg_type(), other, lhs._rhs_fn(other))
    return (*build_binary_parts("<@", lhs, lhs._lhs_rust(), other, rhs), None)


def build_cmp_parts(lhs: _ExprLhs, op: BinaryExprOp, other: object) -> ExprParts:
    ov = _resolve_cmp_rhs_override(lhs._expr_pg_type(), other)
    rhs = ov if ov is not None else lhs._rhs_fn(other)()
    return (*build_binary_parts(op, lhs, lhs._lhs_rust(), other, rhs), None)


def build_nn_cmp_parts(lhs: _ExprLhs, op: BinaryExprOp, other: object) -> ExprParts:
    _reject_null_operand(other, op=op)
    return build_cmp_parts(lhs, op, other)


def build_null_cmp_parts(lhs: _ExprLhs, op: BinaryExprOp, other: object) -> ExprParts:
    if other is None or (isinstance(other, ExprBase) and other._is_null_lit):
        raise lhs._null_cmp_error("==" if op == "=" else "!=")
    return build_cmp_parts(lhs, op, other)


def make_aliased_expr[A: ExprBase](expr: ExprBase, cls: type[A], name: str) -> A:
    return cls(
        expr._rust,
        pg_type=expr._pg_type,
        alias=_validate_expr_alias(name),
        col_ref=expr._col_ref,
        tuple_types=expr._tuple_types,
        func=expr._func,
        slot_binders=expr._slot_binders,
    )


def clone_expr_with_func[E: ExprBase](expr: E, spec: _FuncCallSpec, extra: SlotBinders) -> E:
    return type(expr)(
        spec.to_rust(),
        pg_type=expr._pg_type,
        alias=expr._alias,
        func=spec,
        slot_binders=(*expr._slot_binders, *extra),
    )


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
