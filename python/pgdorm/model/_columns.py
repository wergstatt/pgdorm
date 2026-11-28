import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Literal, TypeForm, cast, disjoint_base, overload

from pgdorm._pgdorm import RustExpr, RustPgType, new_uuidv7
from pgdorm.model._constraints import DiscriminatorSpec, ForeignKeySpec, GeneratedSpec, _FieldSpec
from pgdorm.model._expr import (
    Expr,
    ExprArg,
    ExprBase,
    OrderSpec,
    ParamRef,
    ParamRefBase,
    TypedOperand,
    UntypedParamRef,
    ValueExpr,
    _ExprOpsMixin,
    _ToRustValue,
)
from pgdorm.model._types import (
    UNSET,
    BindParamProto,
    JsonAdapterProto,
    PgValue,
    ReferentialAction,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    UnsetType,
    resolve_pg_type,
)


@disjoint_base
class ColBase:
    """Non-generic column descriptor base so heterogeneous column collections avoid `Col[Any]`."""

    __slots__ = (
        "alias",
        "default",
        "default_factory",
        "default_sql",
        "discriminator",
        "enum_type",
        "fk",
        "generated",
        "identity",
        "json_adapter",
        "max_length",
        "name",
        "nullable",
        "numeric_precision",
        "numeric_scale",
        "owner",
        "pg_type",
        "primary_key",
        "py_type",
        "rust_pg_type",
        "secret",
        "server_managed",
        "slot_name",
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
        alias: str | None = None,
    ) -> None:
        self.name = name
        self.slot_name = f"_col_{name}"
        self.pg_type = pg_type
        self.rust_pg_type = RustPgType.parse(pg_type)
        self.nullable = nullable
        self.owner = owner
        self.alias = alias
        self.py_type = py_type
        self.enum_type = enum_type
        self.max_length = max_length
        self.numeric_precision = numeric_precision
        self.numeric_scale = numeric_scale
        self.type_decorator = type_decorator
        self.json_adapter = json_adapter
        self.primary_key = spec.primary_key
        self.identity = spec.identity
        self.unique = spec.unique
        self.server_managed = spec.server_managed
        self.secret = spec.secret
        self.default = spec.default
        self.default_factory = spec.default_factory
        self.default_sql = spec.default_sql
        self.fk = spec.fk
        self.generated = spec.generated
        self.discriminator = spec.discriminator

    @property
    def qualifier(self) -> str:
        return self.alias or self.owner.__pg_table__

    def _clone(
        self,
        *,
        owner: TableRef,
        spec: _FieldSpec,
        nullable: bool | None = None,
        alias: str | None = None,
    ) -> ColBase:
        return Col(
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
            alias=alias,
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
        )
        return self._clone(owner=self.owner, spec=spec, alias=alias)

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

    def asc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            column=self.name, descending=False, nulls_last=nulls_last, table=self.qualifier
        )

    def desc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            column=self.name, descending=True, nulls_last=nulls_last, table=self.qualifier
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Assign:
    """Type-checked column assignment created via `Col[T].to(value)`."""

    column: ColBase
    value: PgValue | ExprBase | ColBase | ParamRefBase | UnsetType


class Col[T](ColBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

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
        return Expr(RustExpr.binary(self._rust_col(), "@>", self._rhs_rust(other)))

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
        return cls(
            name=name,
            pg_type=resolved.pg_type if pg_type is None else pg_type,
            nullable=resolved.nullable if nullable is None else nullable,
            owner=owner,
            spec=spec,
            py_type=resolved.py_type if isinstance(py_type, UnsetType) else py_type,
            enum_type=resolved_enum,
            max_length=resolved.max_length,
            numeric_precision=resolved.numeric_precision,
            numeric_scale=resolved.numeric_scale,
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


@dataclass(frozen=True, kw_only=True, slots=True)
class ServerDefault:
    sql: str | None = None
    is_identity: bool = False
    client_factory: Callable[[], PgValue] | None = None


def identity() -> ServerDefault:
    return ServerDefault(is_identity=True)


def now() -> ServerDefault:
    return ServerDefault(sql="now()")


def uuidv7(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="uuidv7()",
        client_factory=new_uuidv7 if client_generated else None,
    )


def default_literal(value: bool | int | float | str | Decimal) -> ServerDefault:
    """Declare a typed PostgreSQL literal column `DEFAULT` (e.g. `default_literal(False)`)."""
    if isinstance(value, bool):
        return ServerDefault(sql="true" if value else "false")
    if isinstance(value, int):
        return ServerDefault(sql=str(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"default_literal() requires a finite Decimal, got {value!r}")
        return ServerDefault(sql=str(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"default_literal() requires a finite float, got {value!r}")
        return ServerDefault(sql=repr(value))
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        return ServerDefault(sql=f"'{escaped}'")
    raise TypeError(f"Unsupported default_literal() value type: {type(value).__name__}")


def default_expr(expr_sql: str) -> ServerDefault:
    """Declare a PostgreSQL server-side column `DEFAULT` expression (e.g. `nextval(...)`)."""
    stripped = expr_sql.strip()
    if not stripped:
        raise ValueError("default_expr() requires a non-empty SQL expression")
    return ServerDefault(sql=stripped)


def generated(
    expr_sql: str,
    *,
    mode: Literal["virtual", "stored"] = "virtual",
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
    return _FieldSpec(
        default=None,
        generated=GeneratedSpec(expr_sql=expr_sql, stored=(mode == "stored")),
    )


def col(
    *,
    unique: bool = False,
    server_managed: bool = False,
    secret: bool = False,
    default: PgValue | ServerDefault | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    if isinstance(default, ServerDefault):
        return _FieldSpec(
            unique=unique,
            server_managed=server_managed,
            secret=secret,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
        )
    return _FieldSpec(
        unique=unique,
        server_managed=server_managed,
        secret=secret,
        default=default,
        default_factory=default_factory,
    )


def pk(
    *,
    default: PgValue | ServerDefault | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    if isinstance(default, ServerDefault):
        return _FieldSpec(
            primary_key=True,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
        )
    return _FieldSpec(primary_key=True, default=default, default_factory=default_factory)


def fk(
    target: ColBase,
    *,
    on_delete: ReferentialAction | None = None,
    auto_index: bool = True,
    default: PgValue | UnsetType = UNSET,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    return _FieldSpec(
        default=default,
        fk=ForeignKeySpec(
            ref_table=target.owner.__pg_table__,
            ref_column=target.name,
            ref_schema=target.owner.__pg_schema__,
            on_delete=on_delete,
            auto_index=auto_index,
        ),
    )


def discriminator(
    target: ColBase,
    *,
    on_delete: ReferentialAction = "restrict",
    auto_index: bool = True,
    init: Literal[False] = False,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    _ = init
    if not isinstance(target, ColBase):
        raise SchemaLintError(
            "pg.discriminator(target) requires a TypeTable primary key column "
            "(e.g. pg.discriminator(PaymentType.payment_type_id)); string discriminators "
            "are forbidden."
        )
    owner = target.owner
    enum_cls = getattr(owner, "__pg_type_enum__", None)
    if not getattr(owner, "__pg_is_type_table__", False) or enum_cls is None:
        raise SchemaLintError(
            f"pg.discriminator({owner.__name__}.{target.name}) target must belong to a "
            "pg.TypeTable subclass backed by an Enum."
        )
    if not target.primary_key:
        raise SchemaLintError(
            f"pg.discriminator({owner.__name__}.{target.name}) must reference the TypeTable's "
            "primary key column."
        )
    return _FieldSpec(
        default=None,
        fk=ForeignKeySpec(
            ref_table=owner.__pg_table__,
            ref_column=target.name,
            ref_schema=owner.__pg_schema__,
            on_delete=on_delete,
            auto_index=auto_index,
        ),
        discriminator=DiscriminatorSpec(
            type_table=owner,
            ref_column=target.name,
            enum_type=enum_cls,
            pg_type=target.pg_type,
        ),
    )
