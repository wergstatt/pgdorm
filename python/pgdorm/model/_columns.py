from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Protocol, TypeForm, cast, disjoint_base, overload

from pgdorm._pgdorm import RustExpr, RustPgType, clamp_pg_ident
from pgdorm.enums import UniqueNulls
from pgdorm.model._defaults import _FieldSpec, apply_spec_type_modifiers, finalize_field_defaults
from pgdorm.model._expr import Expr, ExprArg, ExprBase, _ExprOpsMixin
from pgdorm.model._expr_ops import (
    OrderSpec,
    ParamRef,
    ParamRefBase,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
    _ToRustValue,
)
from pgdorm.model._types import (
    UNSET,
    PgValue,
    Range,
    ResolvedColType,
    TableRef,
    TypeFormLike,
    UnsetType,
    resolve_pg_type,
)


@disjoint_base
class ColBase:
    """Non-generic column descriptor base so heterogeneous column collections avoid `Col[Any]`."""

    __slots__ = (
        "comment",
        "default",
        "default_factory",
        "default_sql",
        "discriminator",
        "enum_type",
        "fk",
        "generated",
        "identity",
        "indexed",
        "json_adapter",
        "max_length",
        "name",
        "nullable",
        "nulls_not_distinct",
        "numeric_precision",
        "numeric_scale",
        "owner",
        "pg_type",
        "primary_key",
        "py_type",
        "rust_pg_type",
        "secret",
        "self_fk",
        "server_managed",
        "slot_name",
        "stamp",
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
        self.type_decorator, self.json_adapter = resolved.type_decorator, resolved.json_adapter
        self.primary_key, self.identity = spec.primary_key, spec.identity
        self.unique, self.indexed = spec.unique, spec.index
        self.nulls_not_distinct = spec.nulls is UniqueNulls.NOT_DISTINCT
        self.server_managed, self.secret, self.stamp = spec.server_managed, spec.secret, spec.stamp
        self.default, self.default_factory = spec.default, spec.default_factory
        self.default_sql = spec.default_sql
        self.fk, self.self_fk = spec.fk, spec.self_fk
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
                type_decorator=self.type_decorator,
                json_adapter=self.json_adapter,
            ),
            owner=owner,
            spec=spec,
            table_alias=table_alias,
        )

    def _bind_value(self, value: object) -> PgValue:
        if self.type_decorator is not None and value is not None:
            return self.type_decorator.process_bind_param(value)
        # typing-boundary: unbounded Col[T] scalar without TypeDecorator must be a wire PgValue
        return cast(PgValue, value)

    def _with_alias(self, alias: str) -> ColBase:
        spec = _FieldSpec(
            primary_key=self.primary_key,
            identity=self.identity,
            unique=self.unique,
            server_managed=self.server_managed,
            secret=self.secret,
            default=self.default,
            default_factory=self.default_factory,
            default_sql=self.default_sql,
            fk=self.fk,
            generated=self.generated,
            discriminator=self.discriminator,
            stamp=self.stamp,
        )
        return self._clone(owner=self.owner, spec=spec, table_alias=alias)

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

    def _eq_raw(self, other: PgValue) -> Expr[bool]:
        return Expr(
            RustExpr.binary(
                self._rust_col(),
                "=",
                RustExpr.param(self._bind_value(other), self.rust_pg_type),
            )
        )

    def _in_any_raw(self, values: Sequence[object]) -> Expr[bool]:
        bound = [self._bind_value(v) for v in values]
        return Expr(RustExpr.eq_any(self._rust_col(), bound, self.rust_pg_type))

    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...

    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...

    def cast[R: PgValue](
        self, pg_type: str, *, returns: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = returns
        return Expr(RustExpr.cast(self._rust_col(), pg_type), pg_type=pg_type)

    def asc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            column=self.name,
            descending=False,
            nulls_first=nulls_first,
            nulls_last=nulls_last,
            table=self.qualifier,
        )

    def desc(self, *, nulls_first: bool = False, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            column=self.name,
            descending=True,
            nulls_first=nulls_first,
            nulls_last=nulls_last,
            table=self.qualifier,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Assign:
    """Type-checked column assignment created via `Col[T].to(value)`."""

    column: ColBase
    value: PgValue | ExprBase | ColBase | ParamRefBase | UnsetType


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
        eff_resolved = replace(
            resolved,
            pg_type=eff_pg,
            nullable=resolved.nullable if nullable is None else nullable,
            py_type=resolved.py_type if isinstance(py_type, UnsetType) else py_type,
            enum_type=resolved_enum,
            max_length=max_len,
            numeric_precision=prec,
            numeric_scale=scale,
        )
        return cls(name=name, resolved=eff_resolved, owner=owner, spec=eff_spec)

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
        resolved=ResolvedColType(pg_type="xid", nullable=False, py_type=int),
        owner=table,
        spec=_FieldSpec(server_managed=True),
    )


class _AliasableTable(Protocol):
    __name__: str
    __pg_table__: str
    __pg_columns__: dict[str, ColBase]


def cti_qualifier(alias: str | None, owner_table: str, own_table: str) -> str:
    """Qualifier of a column owned by `owner_table` when `own_table` is referenced as `alias`.

    A joined-table (CTI) subtype keeps its inherited columns on its ancestors' tables, which an
    aliased subtype joins as `<alias>__<ancestor>` so two aliases of one subtype never collide.
    """
    if alias is None or alias == own_table:
        return owner_table
    if owner_table == own_table:
        return alias
    return clamp_pg_ident(f"{alias}__{owner_table}")


class TableAlias:
    """Lightweight typed alias proxy returned by `Table.alias('name')`."""

    __slots__ = ("__pg_alias__", "__pg_alias_target__", "_aliased_cols")

    def __init__(self, target: _AliasableTable, alias_name: str) -> None:
        self.__pg_alias__ = alias_name
        self.__pg_alias_target__ = target
        own = target.__pg_table__
        self._aliased_cols: dict[str, ColBase] = {
            col_name: col._with_alias(cti_qualifier(alias_name, col.owner.__pg_table__, own))
            for col_name, col in target.__pg_columns__.items()
        }

    @property
    def __name__(self) -> str:
        return f"{self.__pg_alias_target__.__name__}({self.__pg_alias__})"

    @property
    def __pg_columns__(self) -> dict[str, ColBase]:
        return self._aliased_cols

    def __getattr__(self, item: str) -> Any:  # typing-boundary: dynamic proxy to aliased Table cls
        if item in self._aliased_cols:
            return self._aliased_cols[item]
        if item == "pk" and getattr(self.__pg_alias_target__, "__pg_is_type_table__", False):
            pk_name = f"{getattr(self.__pg_alias_target__, '__pg_table__', '')}_id"
            return self._aliased_cols[pk_name]
        return getattr(self.__pg_alias_target__, item)


def alias_table[T: _AliasableTable](cls: T, name: str) -> T:
    if not name or not name.strip():
        raise ValueError("Table alias must be a non-empty string")
    return cast(T, TableAlias(cls, name))  # typing-boundary: TableAlias proxies Table/TypeTable


def unwrap_table_alias[T: _AliasableTable](table: T) -> tuple[T, str | None]:
    raw: object = table
    if isinstance(raw, TableAlias):
        t: T = raw.__pg_alias_target__  # ty: ignore[invalid-assignment]
        return t, raw.__pg_alias__
    return table, None
