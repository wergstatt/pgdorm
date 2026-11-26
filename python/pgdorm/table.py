"""Declarative PostgreSQL `Table` modeling with pure Python types and `Col[T]` descriptors."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import UnionType
from typing import (
    Annotated,
    Any,
    ClassVar,
    Literal,
    Union,
    dataclass_transform,
    get_args,
    get_origin,
    get_type_hints,
    overload,
)
from uuid import UUID

from pgdorm._pgdorm import RustExpr, render_svg_erd
from pgdorm.expr import Expr, OrderSpec, _coerce_rhs

_UNSET: Any = object()

ReferentialAction = Literal["no_action", "restrict", "cascade", "set_null"]


# -----------------------------------------------------------------------------
# Annotated PG type modifiers (only needed when overriding sensible PG defaults)
# -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Int4Marker:
    pass


Int4 = Annotated[int, _Int4Marker()]


@dataclass(frozen=True, slots=True)
class MaxLen:
    length: int


@dataclass(frozen=True, slots=True)
class Numeric:
    precision: int
    scale: int | None = None


# -----------------------------------------------------------------------------
# Field & Constraint Descriptors
# -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForeignKeySpec:
    ref_table: str
    ref_column: str
    ref_schema: str | None = None
    on_delete: ReferentialAction | None = None
    auto_index: bool = True


@dataclass(slots=True)
class _FieldSpec:
    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    default: Any = _UNSET
    default_factory: Callable[[], Any] | None = None
    default_sql: str | None = None
    fk: ForeignKeySpec | None = None


class Col[T]:
    """Typed column descriptor: `Model.col` is `Col[T]` (SQL expr), `inst.col` is `T`."""

    __slots__ = (
        "default",
        "default_factory",
        "default_sql",
        "fk",
        "identity",
        "name",
        "nullable",
        "owner",
        "pg_type",
        "primary_key",
        "slot_name",
        "unique",
    )

    def __init__(
        self,
        *,
        name: str,
        pg_type: str,
        nullable: bool,
        owner: type[Table],
        spec: _FieldSpec,
    ) -> None:
        self.name = name
        self.slot_name = f"_col_{name}"
        self.pg_type = pg_type
        self.nullable = nullable
        self.owner = owner
        self.primary_key = spec.primary_key
        self.identity = spec.identity
        self.unique = spec.unique
        self.default = spec.default
        self.default_factory = spec.default_factory
        self.default_sql = spec.default_sql
        self.fk = spec.fk

    @overload
    def __get__(self, instance: None, owner: type[Any]) -> Col[T]: ...

    @overload
    def __get__(self, instance: object, owner: type[Any]) -> T: ...

    def __get__(self, instance: object | None, owner: type[Any]) -> Col[T] | T:
        if instance is None:
            return self
        return getattr(instance, self.slot_name)

    def __set__(self, instance: object, value: T) -> None:
        object.__setattr__(instance, self.slot_name, value)

    def _rust_col(self) -> RustExpr:
        return RustExpr.column(self.name)

    def __hash__(self) -> int:
        return object.__hash__(self)

    def __eq__(self, other: object) -> Expr:  # ty: ignore[incompatible-method-override]
        if other is None:
            return self.is_null()
        return Expr(RustExpr.binary(self._rust_col(), "=", _coerce_rhs(self, other)))

    def __ne__(self, other: object) -> Expr:  # ty: ignore[incompatible-method-override]
        if other is None:
            return self.is_not_null()
        return Expr(RustExpr.binary(self._rust_col(), "<>", _coerce_rhs(self, other)))

    def __lt__(self, other: Any) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "<", _coerce_rhs(self, other)))

    def __le__(self, other: Any) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), "<=", _coerce_rhs(self, other)))

    def __gt__(self, other: Any) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), ">", _coerce_rhs(self, other)))

    def __ge__(self, other: Any) -> Expr:
        return Expr(RustExpr.binary(self._rust_col(), ">=", _coerce_rhs(self, other)))

    def is_null(self) -> Expr:
        return Expr(RustExpr.is_null(self._rust_col()))

    def is_not_null(self) -> Expr:
        return Expr(RustExpr.is_not_null(self._rust_col()))

    def in_any(self, values: list[Any] | tuple[Any, ...]) -> Expr:
        """PostgreSQL-native `col = ANY($N::T[])` (never variable-length `IN (...)`)."""
        return Expr(RustExpr.eq_any(self._rust_col(), list(values), self.pg_type))

    def asc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(self.name, descending=False, nulls_last=nulls_last)

    def desc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(self.name, descending=True, nulls_last=nulls_last)


@dataclass(frozen=True, slots=True)
class ServerDefault:
    """Marker for PostgreSQL-side defaults (`pg.identity()`, `pg.now()`, etc.)."""

    sql: str | None = None
    is_identity: bool = False


def identity() -> Any:
    """PostgreSQL `GENERATED BY DEFAULT AS IDENTITY` primary-key default."""
    return ServerDefault(is_identity=True)


def now() -> Any:
    """PostgreSQL `DEFAULT now()` server timestamp default."""
    return ServerDefault(sql="now()")


def col(
    *,
    unique: bool = False,
    default: Any = _UNSET,
    default_factory: Callable[[], Any] | None = None,
) -> Any:
    if isinstance(default, ServerDefault):
        return _FieldSpec(
            unique=unique,
            identity=default.is_identity,
            default_sql=default.sql,
        )
    return _FieldSpec(
        unique=unique,
        default=default,
        default_factory=default_factory,
    )


def pk(
    *,
    default: Any = _UNSET,
    default_factory: Callable[[], Any] | None = None,
) -> Any:
    if isinstance(default, ServerDefault):
        return _FieldSpec(
            primary_key=True,
            identity=default.is_identity,
            default_sql=default.sql,
        )
    return _FieldSpec(
        primary_key=True,
        default=default,
        default_factory=default_factory,
    )


def fk(
    target: Col[Any],
    *,
    on_delete: ReferentialAction | None = None,
    auto_index: bool = True,
    default: Any = _UNSET,
) -> Any:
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


# -----------------------------------------------------------------------------
# Python Type Annotation -> PostgreSQL Type Resolver
# -----------------------------------------------------------------------------


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _resolve_pg_type(annotation: Any) -> tuple[str, bool]:
    """Resolve a Python type annotation (including `Col[T]`, `T | None`, `Annotated`, `list[T]`)."""
    origin = get_origin(annotation)

    # Unwrap `Col[T]`
    if origin is Col:
        inner = get_args(annotation)[0]
        return _resolve_pg_type(inner)

    # Unwrap `T | None` / `Optional[T]`
    if origin is UnionType or origin is Union:
        args = [a for a in get_args(annotation) if a is not type(None)]
        has_none = len(args) < len(get_args(annotation))
        if len(args) != 1:
            raise TypeError(f"Unsupported union type in pgdorm column: {annotation!r}")
        pg_ty, _ = _resolve_pg_type(args[0])
        return pg_ty, has_none

    # Unwrap `Annotated[T, ...]`
    if origin is Annotated:
        args = get_args(annotation)
        base, metadata = args[0], args[1:]
        pg_ty, nullable = _resolve_pg_type(base)
        for meta in metadata:
            if isinstance(meta, _Int4Marker):
                pg_ty = "int4"
            elif isinstance(meta, MaxLen):
                pg_ty = f"varchar({meta.length})"
            elif isinstance(meta, Numeric):
                pg_ty = (
                    f"numeric({meta.precision},{meta.scale})"
                    if meta.scale is not None
                    else f"numeric({meta.precision})"
                )
        return pg_ty, nullable

    # `list[T]` -> PG `T[]`
    if origin is list:
        elem = get_args(annotation)[0]
        elem_ty, _ = _resolve_pg_type(elem)
        return f"{elem_ty}[]", False

    # Core Python scalar types -> optimal PostgreSQL defaults
    if annotation is bool:
        return "bool", False
    if annotation is int:
        return "int8", False
    if annotation is float:
        return "float8", False
    if annotation is str:
        return "text", False
    if annotation is bytes:
        return "bytea", False
    if annotation is UUID:
        return "uuid", False
    if annotation is datetime:
        return "timestamptz", False
    if annotation is Decimal:
        return "numeric", False

    raise TypeError(f"Unsupported Python type for PostgreSQL column: {annotation!r}")


# -----------------------------------------------------------------------------
# Table Base Class (True __slots__ via minimal TableMeta, ZERO __dict__ bloat!)
# -----------------------------------------------------------------------------


class TableMeta(type):
    """Lightweight metaclass injecting `__slots__` at class creation time."""

    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        if bases and "__slots__" not in namespace:
            anns = namespace.get("__annotations__", {})
            slot_names = tuple(
                f"_col_{name}"
                for name in anns
                if not name.startswith("_") and not str(anns[name]).startswith("ClassVar")
            )
            namespace["__slots__"] = slot_names
        return super().__new__(mcs, cls_name, bases, namespace, **kwargs)


@dataclass_transform(kw_only_default=True, field_specifiers=(col, pk, fk))
class Table(metaclass=TableMeta):
    """Base class for PostgreSQL tables in `pgdorm`."""

    __slots__ = ()
    __pg_schema__: ClassVar[str | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_columns__: ClassVar[dict[str, Col[Any]]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        name: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        cls.__pg_schema__ = schema
        cls.__pg_table__ = name or _camel_to_snake(cls.__name__)

        hints = get_type_hints(cls, include_extras=True)
        columns: dict[str, Col[Any]] = {}
        order: list[str] = []

        for field_name, ann in hints.items():
            if field_name.startswith("_") or get_origin(ann) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            spec = raw_spec if isinstance(raw_spec, _FieldSpec) else _FieldSpec(default=raw_spec)
            pg_ty, nullable = _resolve_pg_type(ann)
            descriptor: Col[Any] = Col(
                name=field_name,
                pg_type=pg_ty,
                nullable=nullable,
                owner=cls,
                spec=spec,
            )
            setattr(cls, field_name, descriptor)
            columns[field_name] = descriptor
            order.append(field_name)

        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = tuple(order)

    def __init__(self, **kwargs: Any) -> None:
        for name in self.__pg_column_order__:
            c = self.__pg_columns__[name]
            if name in kwargs:
                object.__setattr__(self, c.slot_name, kwargs[name])
            elif c.default_factory is not None:
                object.__setattr__(self, c.slot_name, c.default_factory())
            elif c.default is not _UNSET:
                object.__setattr__(self, c.slot_name, c.default)
            elif c.identity or c.default_sql is not None:
                object.__setattr__(self, c.slot_name, None)
            else:
                raise TypeError(f"{type(self).__name__}() missing required argument: {name!r}")

    @classmethod
    def _from_row[RowT: "Table"](cls: type[RowT], row: tuple[Any, ...]) -> RowT:
        """Fast positional hydration straight from Rust binary row tuples (skips __init__)."""
        inst = object.__new__(cls)
        for name, val in zip(cls.__pg_column_order__, row, strict=True):
            object.__setattr__(inst, cls.__pg_columns__[name].slot_name, val)
        return inst

    @classmethod
    def _to_ir_spec(cls) -> dict[str, Any]:
        cols_spec = []
        fks_spec = []
        for name in cls.__pg_column_order__:
            c = cls.__pg_columns__[name]
            cols_spec.append(
                {
                    "name": c.name,
                    "pg_type": c.pg_type,
                    "nullable": c.nullable,
                    "primary_key": c.primary_key,
                    "unique": c.unique,
                    "identity": c.identity,
                    "default_sql": c.default_sql,
                }
            )
            if c.fk is not None:
                fks_spec.append(
                    {
                        "name": None,
                        "columns": [c.name],
                        "ref_schema": c.fk.ref_schema,
                        "ref_table": c.fk.ref_table,
                        "ref_columns": [c.fk.ref_column],
                        "on_delete": c.fk.on_delete,
                        "auto_index": c.fk.auto_index,
                    }
                )
        return {
            "schema": cls.__pg_schema__,
            "name": cls.__pg_table__,
            "columns": cols_spec,
            "foreign_keys": fks_spec,
            "indexes": [],
        }

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{name}={getattr(self, self.__pg_columns__[name].slot_name)!r}"
            for name in self.__pg_column_order__
        )
        return f"{type(self).__name__}({fields})"

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        return all(
            getattr(self, self.__pg_columns__[n].slot_name)
            == getattr(other, self.__pg_columns__[n].slot_name)
            for n in self.__pg_column_order__
        )


def to_svg_erd(*tables: type[Table]) -> str:
    """Render a crisp, GitLab/GitHub-native SVG ERD directly from `pgdorm-ir`."""
    return render_svg_erd([t._to_ir_spec() for t in tables])
