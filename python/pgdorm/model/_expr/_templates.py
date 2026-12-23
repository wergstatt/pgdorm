"""PEP 750 t-string expression builders (`concat_template`, `like_template`, `ilike_template`)."""

from enum import Enum
from string.templatelib import Interpolation, Template

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr._core import (
    ExprBase,
    _collect_subqueries,
    _reject_null_operand,
    _resolve_rust_sp,
)
from pgdorm.model._expr._expr_build import (
    ExprParts,
    _ExprLhs,
    collect_slot_binders,
    escape_like,
)
from pgdorm.model._expr._expr_ops import ParamRefBase, _call_to_rust_value
from pgdorm.model._expr._types import SCALAR_PG_TYPES
from pgdorm.model._expr._types_custom import reject_setting_in_expr


def _require_template(template: object, *, caller: str) -> Template:
    if not isinstance(template, Template):
        raise TypeError(
            f"{caller} requires a PEP 750 t-string Template (t'...'), got {type(template).__name__}"
        )
    return template


def _reject_format_or_conversion(interp: Interpolation, *, caller: str) -> None:
    if interp.conversion is not None or interp.format_spec:
        raise ValueError(
            f"{caller} forbids interpolation conversions and format specs; "
            f"got {interp.expression!r} with conversion={interp.conversion!r}, "
            f"format_spec={interp.format_spec!r}"
        )


def _concat_interp_to_rust(val: object) -> RustExpr:
    reject_setting_in_expr(val)
    if isinstance(val, ParamRefBase):
        return RustExpr.param_slot(val.name, val.pg_type or "text")
    if isinstance(val, ExprBase):
        return val._cmp_lhs()
    if (rv := _call_to_rust_value(val)) is not None:
        return rv
    if val is None:
        return RustExpr.param(None, "text")
    scalar = val.value if isinstance(val, Enum) else val
    if (pg_ty := SCALAR_PG_TYPES.get(type(scalar))) is not None:
        # typing-boundary: type(scalar) verified against SCALAR_PG_TYPES wire scalar map
        return RustExpr.param(scalar, pg_ty)  # ty: ignore[invalid-argument-type]
    raise TypeError(
        "concat_template() interpolation must be a Col, Expr, ParamRef, or scalar value, "
        f"got {type(val).__name__}"
    )


def build_concat_template_parts(template: object) -> ExprParts:
    tpl = _require_template(template, caller="concat_template()")
    items: list[tuple[object, RustExpr]] = []
    for part in tpl:
        if isinstance(part, str):
            items.append((part, RustExpr.param(part, "text")))
        else:
            _reject_format_or_conversion(part, caller="concat_template()")
            items.append((part.value, _concat_interp_to_rust(part.value)))
    if not items:
        items.append(("", RustExpr.param("", "text")))
    sources = tuple(src for src, _ in items)
    rust_args = [r for _, r in items]
    rust = RustExpr.func("concat", rust_args)
    return (
        rust,
        _collect_subqueries(*sources),
        lambda sp: RustExpr.func("concat", [_resolve_rust_sp(s, sp, r) for s, r in items]),
        collect_slot_binders(*sources),
        "text",
    )


def build_like_template_parts(lhs: _ExprLhs, template: object, case_sensitive: bool) -> ExprParts:
    method = "like_template" if case_sensitive else "ilike_template"
    caller = f".{method}()"
    tpl = _require_template(template, caller=caller)
    segments: list[str] = []
    for part in tpl:
        if isinstance(part, str):
            segments.append(part)
        else:
            _reject_format_or_conversion(part, caller=caller)
            val = part.value
            _reject_null_operand(val, op=caller)
            if not isinstance(val, str):
                raise TypeError(
                    f"{caller} interpolations must be str values, got {type(val).__name__}"
                )
            segments.append(escape_like(val))
    lhs_rust = lhs._lhs_rust()
    pat = RustExpr.param("".join(segments), "text")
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
