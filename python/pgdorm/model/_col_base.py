from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import cast, disjoint_base, overload

from pgdorm._pgdorm import RustExpr, RustPgType
from pgdorm.enums import UniqueNulls
from pgdorm.model._expr import Expr, ExprBase
from pgdorm.model._expr_ops import OrderSpec, ParamRefBase
from pgdorm.model._field_specs import _FieldSpec
from pgdorm.model._types import (
    BindParamProto,
    JsonAdapterProto,
    PgValue,
    TableRef,
    TypeFormLike,
    UnsetType,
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
        pg_type: str,
        nullable: bool,
        owner: TableRef,
        spec: _FieldSpec,
        py_type: TypeFormLike | None = None,
        enum_type: type[Enum] | None = None,
        max_length: int | None = None,
        numeric_precision: int | None = None,
        numeric_scale: int | None = None,
        type_decorator: BindParamProto | None = None,
        json_adapter: JsonAdapterProto | None = None,
        table_alias: str | None = None,
    ) -> None:
        self.name, self.slot_name = name, f"_col_{name}"
        self.pg_type, self.rust_pg_type = pg_type, RustPgType.parse(pg_type)
        self.nullable, self.owner, self.table_alias = nullable, owner, table_alias
        self.py_type, self.enum_type = py_type, enum_type
        self.max_length = max_length
        self.numeric_precision, self.numeric_scale = numeric_precision, numeric_scale
        self.type_decorator, self.json_adapter = type_decorator, json_adapter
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
            pg_type=self.pg_type,
            nullable=self.nullable if nullable is None else nullable,
            owner=owner,
            spec=spec,
            py_type=self.py_type,
            enum_type=self.enum_type,
            max_length=self.max_length,
            numeric_precision=self.numeric_precision,
            numeric_scale=self.numeric_scale,
            type_decorator=self.type_decorator,
            json_adapter=self.json_adapter,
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
