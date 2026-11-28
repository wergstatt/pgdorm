from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, cast, overload

from pgdorm._pgdorm import RustExpr, RustPgType, new_uuidv7
from pgdorm.schema._expr import Expr, ExprArg, OrderSpec, ParamRef, _ExprOpsMixin
from pgdorm.schema._types import (
    UNSET,
    BindParamProto,
    DiscriminatorSpec,
    ForeignKeySpec,
    GeneratedSpec,
    JsonAdapterProto,
    PgValue,
    ReferentialAction,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    UnsetType,
    _FieldSpec,
    resolve_pg_type,
)


class ColBase(_ExprOpsMixin):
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
        py_type: TypeFormLike = None,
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

    def _bind_value(self, value: PgValue) -> PgValue:
        if self.type_decorator is not None and value is not None:
            return self.type_decorator.process_bind_param(value)
        return value

    def _with_alias(self, alias: str) -> ColBase:
        spec = _FieldSpec(
            primary_key=self.primary_key,
            identity=self.identity,
            unique=self.unique,
            server_managed=self.server_managed,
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

    def _lhs_rust(self) -> RustExpr:
        return self._rust_col()

    def _rhs_rust(self, other: ExprArg) -> RustExpr:
        return _coerce_rhs(self, other)

    def _expr_pg_type(self) -> str | None:
        return self.pg_type

    def __hash__(self) -> int:
        return object.__hash__(self)

    def __eq__(self, other: ExprArg) -> Expr:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        if other is None:
            raise TypeError(
                f"Comparing {self.owner.__pg_table__}.{self.name} == None is forbidden "
                "(it silently splits pg_stat_statements shapes and conflates SQL `=` with NULL). "
                "Use `.is_null()` for static NULL checks, or `.is_not_distinct_from(val)` for "
                "nullable variables with a single constant SQL shape."
            )
        return Expr(RustExpr.binary(self._rust_col(), "=", _coerce_rhs(self, other)))

    def __ne__(self, other: ExprArg) -> Expr:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        if other is None:
            raise TypeError(
                f"Comparing {self.owner.__pg_table__}.{self.name} != None is forbidden "
                "(it silently splits pg_stat_statements shapes and conflates SQL `<>` with NULL). "
                "Use `.is_not_null()` for static NOT NULL checks, or `.is_distinct_from(val)` for "
                "nullable variables with a single constant SQL shape."
            )
        return Expr(RustExpr.binary(self._rust_col(), "<>", _coerce_rhs(self, other)))

    def is_distinct_from(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "IS DISTINCT FROM", _coerce_rhs(self, other)))

    def is_not_distinct_from(self, other: ExprArg) -> Expr:
        return Expr(
            RustExpr.binary(self._rust_col(), "IS NOT DISTINCT FROM", _coerce_rhs(self, other))
        )

    def __lt__(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "<", _coerce_rhs(self, other)))

    def __le__(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "<=", _coerce_rhs(self, other)))

    def __gt__(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), ">", _coerce_rhs(self, other)))

    def __ge__(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), ">=", _coerce_rhs(self, other)))

    def is_null(self) -> Expr:
        return Expr(RustExpr.is_null(self._rust_col()))

    def is_not_null(self) -> Expr:
        return Expr(RustExpr.is_not_null(self._rust_col()))

    def in_any(self, values: Sequence[PgValue] | ParamRef) -> Expr:
        if isinstance(values, ParamRef):
            return Expr(RustExpr.eq_any_slot(self._rust_col(), values.name, self.rust_pg_type))
        bound = [self._bind_value(v) for v in values]
        return Expr(RustExpr.eq_any(self._rust_col(), bound, self.rust_pg_type))

    def ne_all(self, values: Sequence[PgValue]) -> Expr:
        bound = [self._bind_value(v) for v in values]
        return Expr(RustExpr.ne_all(self._rust_col(), bound, self.rust_pg_type))

    def like(self, pattern: str) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "LIKE", RustExpr.param(pattern, "text")))

    def not_like(self, pattern: str) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "NOT LIKE", RustExpr.param(pattern, "text")))

    def ilike(self, pattern: str) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "ILIKE", RustExpr.param(pattern, "text")))

    def cast(self, pg_type: str) -> Expr:
        return Expr(RustExpr.cast(self._rust_col(), pg_type), pg_type=pg_type)

    def overlaps(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "&&", _coerce_rhs(self, other)))

    def contains(self, other: ExprArg) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "@>", _coerce_rhs(self, other)))

    def asc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            column=self.name, descending=False, nulls_last=nulls_last, table=self.qualifier
        )

    def desc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            column=self.name, descending=True, nulls_last=nulls_last, table=self.qualifier
        )


class Col[T](ColBase):
    __slots__ = ()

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
        py_type: TypeFormLike = UNSET,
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
        return cast(T, getattr(instance, self.slot_name))

    def __set__(self, instance: object, value: T) -> None:
        object.__setattr__(instance, self.slot_name, value)


def _coerce_rhs(col: ColBase, other: ExprArg) -> RustExpr:
    if isinstance(other, ParamRef):
        return RustExpr.param_slot(other.name, other.pg_type or col.rust_pg_type)
    if isinstance(other, ColBase):
        return RustExpr.column(other.name, other.qualifier)
    if isinstance(other, Expr):
        return other._rust
    return RustExpr.param(col._bind_value(cast(PgValue, other)), col.rust_pg_type)


def param(name: str, py_type: TypeFormLike = None, *, pg_type: str | None = None) -> ParamRef:
    """Declare a named parameter placeholder for compile-once / bind-many queries (E7)."""
    if not name.strip():
        raise ValueError("param name must be non-empty")
    resolved_pg: str | None = pg_type
    if resolved_pg is None and py_type is not None:
        resolved_pg = resolve_pg_type(py_type, col_origin=Col).pg_type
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
    default: PgValue | ServerDefault | UnsetType = UNSET,
    default_factory: Callable[[], PgValue] | None = None,
) -> Any:  # typing-boundary: PEP 681 dataclass_transform field_specifier
    if isinstance(default, ServerDefault):
        return _FieldSpec(
            unique=unique,
            server_managed=server_managed,
            identity=default.is_identity,
            default_sql=default.sql,
            default_factory=default.client_factory,
        )
    return _FieldSpec(
        unique=unique,
        server_managed=server_managed,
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
