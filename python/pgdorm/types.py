from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin
from uuid import UUID

_UNSET: Any = object()

ReferentialAction = Literal["no_action", "restrict", "cascade", "set_null"]


@dataclass(frozen=True, kw_only=True, slots=True)
class _Int4Marker:
    pass


Int4 = Annotated[int, _Int4Marker()]


@dataclass(frozen=True, kw_only=True, slots=True)
class _JsonbMarker:
    pass


type Jsonb[T] = Annotated[T, _JsonbMarker()]


@dataclass(frozen=True, kw_only=True, slots=True)
class MaxLen:
    length: int


@dataclass(frozen=True, kw_only=True, slots=True)
class Numeric:
    precision: int
    scale: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class Range[T]:
    lower: T | None = None
    upper: T | None = None
    lower_inc: bool = True
    upper_inc: bool = False
    empty: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class GeneratedSpec:
    expr_sql: str
    stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    expr_sql: str
    name: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionBy:
    strategy: Literal["range", "list", "hash"]
    columns: tuple[str, ...]

    @classmethod
    def range(cls, *columns: str | Any) -> PartitionBy:
        return cls(
            strategy="range",
            columns=tuple(c if isinstance(c, str) else c.name for c in columns),
        )

    @classmethod
    def list(cls, *columns: str | Any) -> PartitionBy:
        return cls(
            strategy="list",
            columns=tuple(c if isinstance(c, str) else c.name for c in columns),
        )

    @classmethod
    def hash(cls, *columns: str | Any) -> PartitionBy:
        return cls(
            strategy="hash",
            columns=tuple(c if isinstance(c, str) else c.name for c in columns),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNull:
    col_refs: tuple[Any, ...]

    def __init__(self, *cols: Any) -> None:
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKey:
    local_refs: tuple[Any, ...]
    ref_cols: tuple[Any, ...]
    on_delete: ReferentialAction | SetNull | None = None
    auto_index: bool = True
    name: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class PrimaryKey:
    col_refs: tuple[Any, ...]

    def __init__(self, *cols: Any) -> None:
        if not cols:
            raise ValueError("PrimaryKey requires at least one column")
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class Unique:
    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, *cols: Any, name: str | None = None) -> None:
        if not cols:
            raise ValueError("Unique requires at least one column")
        object.__setattr__(self, "col_refs", cols)
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalPrimaryKey:
    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, *cols: Any, name: str | None = None) -> None:
        if not cols:
            raise ValueError("TemporalPrimaryKey requires at least a range column")
        object.__setattr__(self, "col_refs", cols)
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalUnique:
    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, *cols: Any, name: str | None = None) -> None:
        if not cols:
            raise ValueError("TemporalUnique requires at least a range column")
        object.__setattr__(self, "col_refs", cols)
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeySpec:
    ref_table: str
    ref_column: str
    ref_schema: str | None = None
    on_delete: ReferentialAction | None = None
    auto_index: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class _FieldSpec:
    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    default: Any = _UNSET
    default_factory: Callable[[], Any] | None = None
    default_sql: str | None = None
    fk: ForeignKeySpec | None = None
    generated: GeneratedSpec | None = None
    is_discriminator: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedForeignKey:
    name: str | None = None
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str | None = None
    on_delete_columns: tuple[str, ...] = ()
    auto_index: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedUnique:
    name: str | None = None
    columns: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedTemporal:
    name: str | None = None
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedCheck:
    name: str | None = None
    expr_sql: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedIndex:
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    where_sql: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnIrSpec:
    name: str
    pg_type: str
    nullable: bool
    primary_key: bool
    unique: bool
    identity: bool
    is_discriminator: bool = False
    default_sql: str | None = None
    generated: GeneratedSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class TableIrSpec:
    schema: str | None
    name: str
    columns: tuple[ColumnIrSpec, ...]
    foreign_keys: tuple[ResolvedForeignKey, ...] = ()
    unique_constraints: tuple[ResolvedUnique, ...] = ()
    indexes: tuple[ResolvedIndex, ...] = ()
    temporal_constraints: tuple[ResolvedTemporal, ...] = ()
    checks: tuple[ResolvedCheck, ...] = ()
    partition_by: PartitionBy | None = None
    temp_mode: Literal["delete_rows", "drop"] | None = None


def resolve_pg_type(annotation: Any, *, col_origin: Any) -> tuple[str, bool]:
    origin = get_origin(annotation)

    if origin is col_origin:
        return resolve_pg_type(get_args(annotation)[0], col_origin=col_origin)

    if origin is Union or origin is UnionType:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) != 1:
            raise TypeError(f"Unsupported union type for PG column: {annotation!r}")
        pg_ty, _ = resolve_pg_type(args[0], col_origin=col_origin)
        return pg_ty, True

    if origin is Jsonb:
        return "jsonb", False

    if origin is Annotated:
        args = get_args(annotation)
        base, metadata = args[0], args[1:]
        for meta in metadata:
            if isinstance(meta, _JsonbMarker):
                return "jsonb", False
        pg_ty, nullable = resolve_pg_type(base, col_origin=col_origin)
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

    if origin is Range:
        elem = get_args(annotation)[0]
        elem_ty, _ = resolve_pg_type(elem, col_origin=col_origin)
        if elem_ty == "int4":
            return "int4range", False
        if elem_ty == "int8":
            return "int8range", False
        if elem_ty == "timestamptz":
            return "tstzrange", False
        raise TypeError(f"Unsupported PostgreSQL Range element type: {elem!r}")

    if origin is list:
        elem = get_args(annotation)[0]
        elem_ty, _ = resolve_pg_type(elem, col_origin=col_origin)
        return f"{elem_ty}[]", False

    scalar_map: dict[Any, str] = {
        bool: "bool",
        int: "int8",
        float: "float8",
        str: "text",
        bytes: "bytea",
        UUID: "uuid",
        datetime: "timestamptz",
        Decimal: "numeric",
    }
    if annotation in scalar_map:
        return scalar_map[annotation], False

    raise TypeError(f"Unsupported Python type for PostgreSQL column: {annotation!r}")
