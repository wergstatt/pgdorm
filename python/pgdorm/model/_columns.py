from collections.abc import Sequence
from enum import Enum
from typing import TypeForm, cast, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model._col_base import Assign, ColBase
from pgdorm.model._defaults import apply_spec_type_modifiers, finalize_field_defaults
from pgdorm.model._expr import Expr, ExprArg, ExprBase, _ExprOpsMixin
from pgdorm.model._expr_ops import (
    ParamRef,
    ParamRefBase,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
    _ToRustValue,
)
from pgdorm.model._field_specs import _FieldSpec
from pgdorm.model._types import (
    UNSET,
    Range,
    ResolvedColType,
    TableRef,
    TypeFormLike,
    UnsetType,
    resolve_pg_type,
)

__all__ = ["Assign", "Col", "ColBase", "param", "xmin"]

_RANGE_ELEM_PG_TYPE: frozendict[str, str] = frozendict(
    {
        "INT4RANGE": "INTEGER",
        "INT8RANGE": "BIGINT",
        "TSTZRANGE": "TIMESTAMPTZ",
        "DATERANGE": "DATE",
    }
)


class Col[T](ColBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def alias(self, name: str) -> Expr[T]:
        return Expr(
            self._rust_col(),
            pg_type=self.pg_type,
            alias=name,
            col_ref=(self.qualifier, self.name),
        )

    def _rhs_rust(self, other: TypedOperand[T] | ExprArg) -> RustExpr:
        if isinstance(other, ParamRefBase):
            return RustExpr.param_slot(other.name, other.pg_type or self.rust_pg_type)
        if isinstance(other, ExprBase):
            return other._rust
        if isinstance(other, _ToRustValue):
            return other._to_rust_value()
        return RustExpr.param(self._bind_value(other), self.rust_pg_type)

    def in_any(
        self,
        values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef,
    ) -> Expr[bool]:
        if isinstance(values, ParamRefBase):
            return Expr(RustExpr.eq_any_slot(self._rust_col(), values.name, self.rust_pg_type))
        return self._in_any_raw(values)

    def ne_all(self, values: Sequence[T]) -> Expr[bool]:
        bound = [self._bind_value(v) for v in values]
        return Expr(RustExpr.ne_all(self._rust_col(), bound, self.rust_pg_type))

    def overlaps(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust_col(), "&&", self._rhs_rust(other)))

    def contains(self, other: ExprArg) -> Expr[bool]:
        elem_pg = _RANGE_ELEM_PG_TYPE.get(self.pg_type.upper())
        if elem_pg is not None and not isinstance(
            other, (ParamRefBase, ExprBase, _ToRustValue, Range)
        ):
            rhs = RustExpr.param(self._bind_value(other), elem_pg)
        else:
            rhs = self._rhs_rust(other)
        return Expr(RustExpr.binary(self._rust_col(), "@>", rhs))

    def to(self, value: TypedOperand[T] | UnsetType) -> Assign:
        """Create a type-checked assignment for `Update.set`, `ON CONFLICT`, or `Merge` (ER2)."""
        if isinstance(value, (UnsetType, ColBase, ExprBase, ParamRefBase)):
            return Assign(column=self, value=value)
        return Assign(
            column=self,
            value=Expr(self._rhs_rust(value), pg_type=self.pg_type),
        )

    @classmethod
    def from_resolved(
        cls,
        *,
        name: str,
        resolved: ResolvedColType,
        owner: TableRef,
        spec: _FieldSpec,
        pg_type: str | None = None,
        nullable: bool | None = None,
        py_type: TypeFormLike | UnsetType | None = UNSET,
        enum_type: type[Enum] | UnsetType | None = UNSET,
    ) -> ColBase:
        resolved_enum: type[Enum] | None = (
            resolved.enum_type if isinstance(enum_type, UnsetType) else enum_type
        )
        base_pg = resolved.pg_type if pg_type is None else pg_type
        eff_pg, max_len, prec, scale = apply_spec_type_modifiers(name, base_pg, resolved, spec)
        eff_spec = finalize_field_defaults(spec, eff_pg)
        return cls(
            name=name,
            pg_type=eff_pg,
            nullable=resolved.nullable if nullable is None else nullable,
            owner=owner,
            spec=eff_spec,
            py_type=resolved.py_type if isinstance(py_type, UnsetType) else py_type,
            enum_type=resolved_enum,
            max_length=max_len,
            numeric_precision=prec,
            numeric_scale=scale,
            type_decorator=resolved.type_decorator,
            json_adapter=resolved.json_adapter,
        )

    # typing-boundary: Python descriptor protocol binds `instance` and `owner` dynamically
    @overload
    def __get__(self, instance: None, owner: type[object]) -> Col[T]: ...

    @overload
    def __get__(self, instance: object, owner: type[object]) -> T: ...

    def __get__(self, instance: object | None, owner: type[object]) -> Col[T] | T:
        if instance is None:
            return self
        # typing-boundary: Python descriptor protocol binds instance slot values dynamically
        return cast(T, getattr(instance, self.slot_name))

    def __set__(self, instance: object, value: T) -> None:
        object.__setattr__(instance, self.slot_name, value)


@overload
def param[T](name: str, py_type: TypeForm[T], *, pg_type: str | None = None) -> ParamRef[T]: ...


@overload
def param(name: str, py_type: None = None, *, pg_type: str | None = None) -> UntypedParamRef: ...


def param(
    name: str, py_type: TypeFormLike | None = None, *, pg_type: str | None = None
) -> ParamRefBase:
    """Declare a named parameter placeholder for compile-once / bind-many queries (E7)."""
    if not name.strip():
        raise ValueError("param name must be non-empty")
    resolved_pg: str | None = pg_type
    if resolved_pg is None and py_type is not None:
        resolved_pg = resolve_pg_type(py_type, col_origin=Col).pg_type
    if py_type is None:
        return UntypedParamRef(name=name, pg_type=resolved_pg)
    return ParamRef(name=name, pg_type=resolved_pg)


def xmin(table: TableRef) -> Col[int]:
    """Return a typed descriptor for PostgreSQL's system `xmin` column (E9)."""
    return Col(
        name="xmin",
        pg_type="xid",
        nullable=False,
        owner=table,
        spec=_FieldSpec(server_managed=True),
        py_type=int,
    )
