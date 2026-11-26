import re
from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Callable, Sequence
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

from pgdorm._pgdorm import RustExpr, new_uuidv7, render_svg_erd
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


@dataclass(frozen=True, slots=True)
class Range[T]:
    """PostgreSQL native range (`INT4RANGE`, `INT8RANGE`, `TSTZRANGE`)."""

    lower: T | None = None
    upper: T | None = None
    lower_inc: bool = True
    upper_inc: bool = False
    empty: bool = False


@dataclass(frozen=True, slots=True)
class GeneratedSpec:
    expr_sql: str
    stored: bool = False


@dataclass(frozen=True, slots=True)
class SetNull:
    """PG 15+ column-targeted `ON DELETE SET NULL (col1, ...)` for composite foreign keys."""

    col_refs: tuple[Any, ...]

    def __init__(self, *cols: Any) -> None:
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, slots=True)
class ForeignKey:
    """Table-level single or composite foreign key constraint for `__constraints__`."""

    local_refs: tuple[Any, ...]
    ref_cols: tuple[Col[Any], ...]
    on_delete: ReferentialAction | SetNull | None = None
    auto_index: bool = True
    name: str | None = None


@dataclass(frozen=True, slots=True)
class PrimaryKey:
    """Table-level composite primary key constraint for `__constraints__`."""

    col_refs: tuple[Any, ...]

    def __init__(self, *cols: Any) -> None:
        if not cols:
            raise ValueError("PrimaryKey requires at least one column")
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, slots=True)
class TemporalPrimaryKey:
    """PG 18: `PRIMARY KEY (c1, ..., range_col WITHOUT OVERLAPS)`."""

    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, *cols: Any, name: str | None = None) -> None:
        if not cols:
            raise ValueError("TemporalPrimaryKey requires at least a range column")
        object.__setattr__(self, "col_refs", cols)
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, slots=True)
class TemporalUnique:
    """PG 18: `UNIQUE (c1, ..., range_col WITHOUT OVERLAPS)`."""

    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, *cols: Any, name: str | None = None) -> None:
        if not cols:
            raise ValueError("TemporalUnique requires at least a range column")
        object.__setattr__(self, "col_refs", cols)
        object.__setattr__(self, "name", name)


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
    generated: GeneratedSpec | None = None


class Col[T]:
    """Typed column descriptor: `Model.col` is `Col[T]` (SQL expr), `inst.col` is `T`."""

    __slots__ = (
        "default",
        "default_factory",
        "default_sql",
        "fk",
        "generated",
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
        self.generated = spec.generated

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
        return RustExpr.column(self.name, self.owner.__pg_table__)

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

    def overlaps(self, other: Any) -> Expr:
        """PostgreSQL range/array overlap operator `&&`."""
        return Expr(RustExpr.binary(self._rust_col(), "&&", _coerce_rhs(self, other)))

    def contains(self, other: Any) -> Expr:
        """PostgreSQL range/array containment operator `@>`."""
        return Expr(RustExpr.binary(self._rust_col(), "@>", _coerce_rhs(self, other)))

    def asc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            self.name, descending=False, nulls_last=nulls_last, table=self.owner.__pg_table__
        )

    def desc(self, *, nulls_last: bool = False) -> OrderSpec:
        return OrderSpec(
            self.name, descending=True, nulls_last=nulls_last, table=self.owner.__pg_table__
        )


@dataclass(frozen=True, slots=True)
class ServerDefault:
    """Marker for PostgreSQL-side defaults (`pg.identity()`, `pg.now()`, `pg.uuidv7()`)."""

    sql: str | None = None
    is_identity: bool = False
    client_factory: Callable[[], Any] | None = None


def identity() -> Any:
    """PostgreSQL `GENERATED BY DEFAULT AS IDENTITY` primary-key default."""
    return ServerDefault(is_identity=True)


def now() -> Any:
    """PostgreSQL `DEFAULT now()` server timestamp default."""
    return ServerDefault(sql="now()")


def uuidv7(*, client_generated: bool = False) -> Any:
    """PG 18 native `DEFAULT uuidv7()`, optionally client-generated in Rust for 1-RTT pipelines."""
    return ServerDefault(
        sql="uuidv7()",
        client_factory=new_uuidv7 if client_generated else None,
    )


def generated(
    expr_sql: str,
    *,
    mode: Literal["virtual", "stored"] = "virtual",
    init: bool = False,
) -> Any:
    """PG 18 generated column (`GENERATED ALWAYS AS (...) VIRTUAL` by default, read-only)."""
    _ = init
    return _FieldSpec(
        default=None,
        generated=GeneratedSpec(expr_sql=expr_sql, stored=(mode == "stored")),
    )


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
            default_factory=default.client_factory,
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
            default_factory=default.client_factory,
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

    # `Range[T]` -> PG `INT4RANGE` / `INT8RANGE` / `TSTZRANGE`
    if origin is Range:
        elem = get_args(annotation)[0]
        elem_ty, _ = _resolve_pg_type(elem)
        if elem_ty == "int4":
            return "int4range", False
        if elem_ty == "int8":
            return "int8range", False
        if elem_ty == "timestamptz":
            return "tstzrange", False
        raise TypeError(f"Unsupported PostgreSQL Range element type: {elem!r}")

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
            annotate = get_annotate_from_class_namespace(namespace)
            anns = (
                call_annotate_function(annotate, Format.FORWARDREF)
                if annotate is not None
                else namespace.get("__annotations__", {})
            )
            slot_names = tuple(
                f"_col_{name}"
                for name, ann in anns.items()
                if not name.startswith("_")
                and get_origin(ann) is not ClassVar
                and not str(ann).startswith("ClassVar")
            )
            namespace["__slots__"] = slot_names
        return super().__new__(mcs, cls_name, bases, namespace, **kwargs)


@dataclass_transform(kw_only_default=True, field_specifiers=(col, pk, fk, generated))
class Table(metaclass=TableMeta):
    """Base class for PostgreSQL tables in `pgdorm`."""

    __slots__ = ()
    __pg_schema__: ClassVar[str | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_temp_mode__: ClassVar[Literal["delete_rows", "drop"] | None] = None
    __pg_columns__: ClassVar[dict[str, Col[Any]]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[dict[str, Any], ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[dict[str, Any], ...]] = ()
    __constraints__: ClassVar[Sequence[Any]] = ()

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        name: str | None = None,
        temp: bool = False,
        on_commit: Literal["delete_rows", "drop"] = "delete_rows",
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        cls.__pg_schema__ = schema
        cls.__pg_table__ = name or _camel_to_snake(cls.__name__)
        cls.__pg_temp_mode__ = on_commit if temp else None

        hints = get_type_hints(cls, include_extras=True)
        columns: dict[str, Col[Any]] = {}
        order: list[str] = []
        spec_id_to_name: dict[int, str] = {}

        for field_name, ann in hints.items():
            if field_name.startswith("_") or get_origin(ann) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            if isinstance(raw_spec, _FieldSpec):
                spec_id_to_name[id(raw_spec)] = field_name
                spec = raw_spec
            else:
                spec = _FieldSpec(default=raw_spec)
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

        def _resolve_ref(ref: Any) -> str:
            if isinstance(ref, str):
                return ref
            if isinstance(ref, Col):
                return ref.name
            if id(ref) in spec_id_to_name:
                return spec_id_to_name[id(ref)]
            raise TypeError(f"Unrecognized column reference in constraint: {ref!r}")

        resolved_fks: list[dict[str, Any]] = []
        for col_name in order:
            c = columns[col_name]
            if c.fk is not None:
                resolved_fks.append(
                    {
                        "name": None,
                        "columns": [c.name],
                        "ref_schema": c.fk.ref_schema,
                        "ref_table": c.fk.ref_table,
                        "ref_columns": [c.fk.ref_column],
                        "on_delete": c.fk.on_delete,
                        "on_delete_columns": [],
                        "auto_index": c.fk.auto_index,
                    }
                )

        resolved_temporal: list[dict[str, Any]] = []
        for constraint in cls.__dict__.get("__constraints__", ()):
            if isinstance(constraint, PrimaryKey):
                for ref in constraint.col_refs:
                    columns[_resolve_ref(ref)].primary_key = True
            elif isinstance(constraint, ForeignKey):
                local_cols = [_resolve_ref(r) for r in constraint.local_refs]
                if not constraint.ref_cols:
                    raise ValueError("ForeignKey requires referenced columns")
                if len(local_cols) != len(constraint.ref_cols):
                    raise ValueError("ForeignKey local and referenced column counts must match")
                ref_owner = constraint.ref_cols[0].owner
                ref_cols = [c.name for c in constraint.ref_cols]
                on_del: str | None
                on_del_cols: list[str] = []
                if isinstance(constraint.on_delete, SetNull):
                    on_del = "set_null"
                    on_del_cols = [_resolve_ref(r) for r in constraint.on_delete.col_refs]
                else:
                    on_del = constraint.on_delete
                resolved_fks.append(
                    {
                        "name": constraint.name,
                        "columns": local_cols,
                        "ref_schema": ref_owner.__pg_schema__,
                        "ref_table": ref_owner.__pg_table__,
                        "ref_columns": ref_cols,
                        "on_delete": on_del,
                        "on_delete_columns": on_del_cols,
                        "auto_index": constraint.auto_index,
                    }
                )
            elif isinstance(constraint, (TemporalPrimaryKey, TemporalUnique)):
                names = [_resolve_ref(ref) for ref in constraint.col_refs]
                resolved_temporal.append(
                    {
                        "name": constraint.name,
                        "columns": names[:-1],
                        "range_column": names[-1],
                        "is_primary_key": isinstance(constraint, TemporalPrimaryKey),
                    }
                )
        cls.__pg_resolved_fks__ = tuple(resolved_fks)
        cls.__pg_resolved_temporal__ = tuple(resolved_temporal)

    def __init__(self, **kwargs: Any) -> None:
        for name in self.__pg_column_order__:
            c = self.__pg_columns__[name]
            if name in kwargs:
                if c.generated is not None:
                    raise ValueError(f"Cannot manually assign generated column {name!r}")
                object.__setattr__(self, c.slot_name, kwargs[name])
            elif c.default_factory is not None:
                object.__setattr__(self, c.slot_name, c.default_factory())
            elif c.default is not _UNSET:
                object.__setattr__(self, c.slot_name, c.default)
            elif c.identity or c.default_sql is not None or c.generated is not None:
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
                    "generated": (
                        {"expr_sql": c.generated.expr_sql, "stored": c.generated.stored}
                        if c.generated is not None
                        else None
                    ),
                }
            )
        return {
            "schema": cls.__pg_schema__,
            "name": cls.__pg_table__,
            "columns": cols_spec,
            "foreign_keys": list(cls.__pg_resolved_fks__),
            "indexes": [],
            "temporal_constraints": list(cls.__pg_resolved_temporal__),
            "temp_mode": cls.__pg_temp_mode__,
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
