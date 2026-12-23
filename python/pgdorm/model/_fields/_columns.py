import copy
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Never, TypeForm, cast, disjoint_base, overload

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.enums import UniqueNulls
from pgdorm.model._expr import (
    AliasedExpr,
    Expr,
    ExprArg,
    ExprBase,
    OrderSpec,
    ParamRef,
    ParamRefBase,
    PgValue,
    ResolvedColType,
    SchemaLintError,
    SlotBinder,
    TableRef,
    TypedOperand,
    TypeFormLike,
    UnsetType,
    UntypedParamRef,
    ValueExpr,
    _expr_bool_error,
    _ExprOpsMixin,
    _FieldSpec,
    _raise_missing_expr_attr,
    _validate_expr_alias,
    finalize_field_defaults,
    reject_setting_in_expr,
    resolve_jsonb_type,
    resolve_pg_type,
    validate_in_any_values,
)


@disjoint_base
class ColBase:
    """Non-generic column descriptor base so heterogeneous column collections avoid `Col[Any]`."""

    __slots__ = (
        "allows_infinity",
        "collation",
        "comment",
        "default",
        "default_factory",
        "default_sql",
        "discriminator",
        "enum_type",
        "extension",
        "fk",
        "generated",
        "identity",
        "immutable",
        "indexed",
        "is_pg_interval",
        "is_public_id",
        "logical_fk",
        "max_length",
        "name",
        "nullable",
        "nulls_not_distinct",
        "numeric_precision",
        "numeric_scale",
        "owner",
        "partition_key",
        "pg_type",
        "primary_key",
        "py_type",
        "rust_pg_type",
        "secret",
        "self_fk",
        "server_managed",
        "slot_name",
        "stamp",
        "stamp_ignore",
        "table_alias",
        "type_decorator",
        "unique",
    )

    def __init__(
        self,
        *,
        name: str,
        resolved: ResolvedColType,
        owner: TableRef,
        spec: _FieldSpec,
        table_alias: str | None = None,
    ) -> None:
        self.name, self.slot_name = name, f"_col_{name}"
        self.pg_type, self.rust_pg_type = resolved.pg_type, RustPgType.parse(resolved.pg_type)
        self.nullable, self.owner, self.table_alias = resolved.nullable, owner, table_alias
        self.py_type, self.enum_type = resolved.py_type, resolved.enum_type
        self.max_length = resolved.max_length
        self.numeric_precision, self.numeric_scale = (
            resolved.numeric_precision,
            resolved.numeric_scale,
        )
        self.collation = resolved.collation
        self.type_decorator = resolved.type_decorator
        self.extension = resolved.extension
        self.allows_infinity = resolved.allows_infinity
        self.is_pg_interval = resolved.is_pg_interval
        self.primary_key, self.partition_key, self.identity = (
            spec.primary_key,
            spec.partition_key,
            spec.identity,
        )
        self.unique, self.indexed, self.is_public_id = spec.unique, spec.index, spec.is_public_id
        self.nulls_not_distinct = spec.nulls is UniqueNulls.NOT_DISTINCT
        self.server_managed, self.secret, self.stamp = spec.server_managed, spec.secret, spec.stamp
        self.stamp_ignore = spec.stamp_ignore
        self.immutable = spec.immutable or spec.primary_key or spec.is_public_id
        self.default, self.default_factory = spec.default, spec.default_factory
        self.default_sql = spec.default_sql
        self.fk, self.self_fk, self.logical_fk = spec.fk, spec.self_fk, spec.logical_fk
        self.generated, self.discriminator = spec.generated, spec.discriminator
        self.comment = spec.comment

    @property
    def qualifier(self) -> str:
        return self.table_alias or self.owner.__pg_table__

    def _clone(
        self,
        *,
        owner: TableRef,
        spec: _FieldSpec,
        nullable: bool | None = None,
        table_alias: str | None = None,
    ) -> ColBase:
        return type(self)(
            name=self.name,
            resolved=ResolvedColType(
                pg_type=self.pg_type,
                nullable=self.nullable if nullable is None else nullable,
                py_type=self.py_type,
                enum_type=self.enum_type,
                max_length=self.max_length,
                numeric_precision=self.numeric_precision,
                numeric_scale=self.numeric_scale,
                collation=self.collation,
                type_decorator=self.type_decorator,
                extension=self.extension,
                allows_infinity=self.allows_infinity,
                is_pg_interval=self.is_pg_interval,
            ),
            owner=owner,
            spec=spec,
            table_alias=table_alias,
        )

    def _bind_value(self, value: object) -> PgValue:
        reject_setting_in_expr(value)
        if self.type_decorator is not None and value is not None:
            return self.type_decorator.process_bind_param(value)
        # typing-boundary: unbounded Col[T] scalar without TypeDecorator must be a wire PgValue
        return cast(PgValue, value)

    def _with_alias(self, alias: str) -> ColBase:
        cloned = copy.copy(self)
        cloned.table_alias = alias
        return cloned

    def _rust_col(self) -> RustExpr:
        return RustExpr.column(self.name, self.qualifier)

    def _to_rust_value(self) -> RustExpr:
        return self._rust_col()

    def _lhs_rust(self) -> RustExpr:
        return self._rust_col()

    def _expr_pg_type(self) -> str | None:
        return self.pg_type

    def _null_cmp_error(self, op: str) -> TypeError:
        sql_op, alt = (
            ("`=`", "`.is_null()` for static NULL checks, or `.is_not_distinct_from(val)`")
            if op == "=="
            else (
                "`<>`",
                "`.is_not_null()` for static NOT NULL checks, or `.is_distinct_from(val)`",
            )
        )
        return TypeError(
            f"Comparing {self.owner.__pg_table__}.{self.name} {op} None is forbidden "
            f"(it silently splits pg_stat_statements shapes and conflates SQL {sql_op} with NULL). "
            f"Use {alt} for nullable variables with a single constant SQL shape."
        )

    def __hash__(self) -> int:
        return object.__hash__(self)

    def __bool__(self) -> Never:
        raise _expr_bool_error()

    def __repr__(self) -> str:
        return f"Col({self.qualifier}.{self.name}: {self.pg_type})"

    def _eq_raw(self, other: PgValue) -> Expr[bool]:
        return Expr(
            RustExpr.binary(
                self._rust_col(),
                "=",
                RustExpr.param(self._bind_value(other), self.rust_pg_type),
            )
        )

    def _in_any_raw(self, values: Sequence[object]) -> Expr[bool]:
        vals = validate_in_any_values(values, method="in_any")
        bound = [self._bind_value(v) for v in vals]
        return Expr(RustExpr.eq_any(self._rust_col(), bound, self.rust_pg_type))

    def _order_spec(self, *, descending: bool, nulls_first: bool, nulls_last: bool) -> OrderSpec:
        return OrderSpec(
            column=self.name,
            descending=descending,
            nulls_first=nulls_first,
            nulls_last=nulls_last,
            table=self.qualifier,
        )

    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=False, nulls_first=nulls_first, nulls_last=nulls_last)

    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return self._order_spec(descending=True, nulls_first=nulls_first, nulls_last=nulls_last)

    def __getattr__(self, name: Never) -> Never:
        _raise_missing_expr_attr(type(self).__name__, name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Assign[OwnerT = Never]:
    """Type-checked column assignment created via `Col[T].to(value)`."""

    column: ColBase
    value: PgValue | ExprBase | ColBase | ParamRefBase | UnsetType

    def _accepts_owner(self, _owner: OwnerT) -> None:
        raise NotImplementedError  # pragma: no cover


class Col[T](ColBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def alias(self, name: str) -> AliasedExpr[T]:
        _validate_expr_alias(name)
        return AliasedExpr(
            self._rust_col(),
            pg_type=self.pg_type,
            alias=name,
            col_ref=(self.qualifier, self.name),
        )

    def _rhs_rust(self, other: TypedOperand[T] | ExprArg) -> RustExpr:
        reject_setting_in_expr(other)
        if isinstance(other, ParamRefBase):
            return RustExpr.param_slot(other.name, other.pg_type or self.rust_pg_type)
        if isinstance(other, ExprBase):
            return other._rust
        # perf: getattr avoids @runtime_checkable Protocol MRO walk on every predicate operand
        to_rust = getattr(other, "_to_rust_value", None)
        if to_rust is not None:
            return to_rust()
        return RustExpr.param(self._bind_value(other), self.rust_pg_type)

    def in_any(
        self,
        values: Sequence[T] | ParamRef[Sequence[T]] | ParamRef[list[T]] | UntypedParamRef,
    ) -> Expr[bool]:
        if isinstance(values, ParamRefBase):
            binder = (
                SlotBinder(decorator=self.type_decorator, elementwise=True)
                if self.type_decorator is not None
                else values._slot_binder()
            )
            slot_binders = ((values.name, binder),) if binder is not None else ()
            return Expr(
                RustExpr.eq_any_slot(self._rust_col(), values.name, self.rust_pg_type),
                slot_binders=slot_binders,
            )
        return self._in_any_raw(values)

    def ne_all(self, values: Sequence[T]) -> Expr[bool]:
        vals = validate_in_any_values(values, method="ne_all")
        bound = [self._bind_value(v) for v in vals]
        return Expr(RustExpr.ne_all(self._rust_col(), bound, self.rust_pg_type))

    def to(self, value: TypedOperand[T] | UnsetType) -> Assign[Never]:
        """Create a type-checked assignment for `Update.set`, `ON CONFLICT`, or `Merge`."""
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
    ) -> ColBase:
        eff_spec = finalize_field_defaults(spec, resolved.pg_type)
        return cls(name=name, resolved=resolved, owner=owner, spec=eff_spec)

    # typing-boundary: Python descriptor protocol binds `instance` and `owner` dynamically
    @overload
    def __get__[OwnerT](self, instance: None, owner: type[OwnerT]) -> BoundCol[OwnerT, T]: ...

    @overload
    def __get__(self, instance: object, owner: type[object]) -> T: ...

    def __get__(self, instance: object | None, owner: type[object]) -> Col[T] | T:
        if instance is None:
            return self
        # typing-boundary: Python descriptor protocol binds instance slot values dynamically
        return cast(T, getattr(instance, self.slot_name))

    def __set__(self, instance: object, value: T) -> None:
        if self.generated is not None:
            raise ValueError(f"Cannot manually assign generated column {self.name!r}")
        object.__setattr__(instance, self.slot_name, value)
        bit: int = object.__getattribute__(type(instance), "__pg_col_bits__")[self.name]
        omitted: int = getattr(instance, "_pg_omitted_mask", 0)
        supplied: int = getattr(instance, "_pg_supplied_mask", 0)
        object.__setattr__(instance, "_pg_omitted_mask", omitted & ~bit)
        object.__setattr__(instance, "_pg_supplied_mask", supplied | bit)


class BoundCol[OwnerT, T](Col[T]):
    """Class-level column descriptor carrying its owning `Table` type for static DML safety."""

    __slots__ = ()

    def to(self, value: TypedOperand[T] | UnsetType) -> Assign[OwnerT]:
        raise NotImplementedError  # pragma: no cover


def _resolve_param_type(py_type: TypeFormLike) -> ResolvedColType:
    try:
        return resolve_pg_type(py_type, col_origin=Col)
    except TypeError as exc:
        try:
            return resolve_jsonb_type(py_type, col_origin=Col)
        except SchemaLintError, ImportError:
            raise exc from None


def _try_resolve_param_type(
    py_type: TypeFormLike, *, allow_unknown: bool
) -> ResolvedColType | None:
    try:
        return _resolve_param_type(py_type)
    except TypeError:
        if allow_unknown:
            return None
        raise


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
    if py_type is None:
        return UntypedParamRef(name=name, pg_type=pg_type)
    resolved = _try_resolve_param_type(py_type, allow_unknown=pg_type is not None)
    if resolved is None:
        return ParamRef(name=name, pg_type=pg_type)
    dec = resolved.type_decorator
    elem = resolved.array_dims > 0 and not getattr(dec, "_binds_sequence", False)
    return ParamRef(
        name=name, pg_type=pg_type or resolved.pg_type, type_decorator=dec, elementwise=elem
    )
