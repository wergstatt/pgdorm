from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum, IntEnum
from types import UnionType
from typing import Annotated, Any, Literal, Protocol, Union, get_args, get_origin
from uuid import UUID


class UnsetType:
    """Sentinel type distinguishing an omitted field (`UNSET`) from SQL `NULL` (`None`)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET = UnsetType()
_UNSET: Any = UNSET

ReferentialAction = Literal["no_action", "restrict", "cascade", "set_null"]


class TableRef(Protocol):
    __name__: str
    __pg_table__: str
    __pg_schema__: str | None


class SchemaLintError(ValueError):
    """Raised when a Table or TypeTable definition violates pgdorm schema hygiene rules."""


@dataclass(frozen=True, kw_only=True, slots=True)
class _Int2Marker:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class _Int4Marker:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class _BigIntMarker:
    pass


Int2 = Annotated[int, _Int2Marker()]
Int4 = Annotated[int, _Int4Marker()]
BigInt = Annotated[int, _BigIntMarker()]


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
class DiscriminatorSpec:
    type_table: TableRef
    ref_column: str
    enum_type: type[Enum]
    pg_type: str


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
    discriminator: DiscriminatorSpec | None = None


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


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedColType:
    pg_type: str
    nullable: bool
    enum_type: type[Enum] | None = None
    explicit_int_width: bool = False


def resolve_pg_type(annotation: Any, *, col_origin: Any) -> ResolvedColType:
    origin = get_origin(annotation)

    if origin is col_origin:
        return resolve_pg_type(get_args(annotation)[0], col_origin=col_origin)

    if origin is Union or origin is UnionType:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) != 1:
            raise TypeError(f"Unsupported union type for PG column: {annotation!r}")
        inner = resolve_pg_type(args[0], col_origin=col_origin)
        return ResolvedColType(
            pg_type=inner.pg_type,
            nullable=True,
            enum_type=inner.enum_type,
            explicit_int_width=inner.explicit_int_width,
        )

    if origin is Jsonb:
        return ResolvedColType(pg_type="jsonb", nullable=False)

    if origin is Annotated:
        args = get_args(annotation)
        base, raw_metadata = args[0], args[1:]
        metadata: list[Any] = []
        for meta in raw_metadata:
            if get_origin(meta) is Annotated:
                metadata.extend(get_args(meta)[1:])
            else:
                metadata.append(meta)
        for meta in metadata:
            if isinstance(meta, _JsonbMarker):
                return ResolvedColType(pg_type="jsonb", nullable=False)
        inner = resolve_pg_type(base, col_origin=col_origin)
        pg_ty = inner.pg_type
        explicit_width = inner.explicit_int_width
        for meta in metadata:
            if isinstance(meta, _Int2Marker):
                pg_ty = "int2"
                explicit_width = True
            elif isinstance(meta, _Int4Marker):
                pg_ty = "int4"
                explicit_width = True
            elif isinstance(meta, _BigIntMarker):
                pg_ty = "int8"
                explicit_width = True
            elif isinstance(meta, MaxLen):
                pg_ty = f"varchar({meta.length})"
            elif isinstance(meta, Numeric):
                pg_ty = (
                    f"numeric({meta.precision},{meta.scale})"
                    if meta.scale is not None
                    else f"numeric({meta.precision})"
                )
        return ResolvedColType(
            pg_type=pg_ty,
            nullable=inner.nullable,
            enum_type=inner.enum_type,
            explicit_int_width=explicit_width,
        )

    if origin is Range:
        elem = get_args(annotation)[0]
        elem_ty = resolve_pg_type(elem, col_origin=col_origin).pg_type
        if elem_ty == "int4":
            return ResolvedColType(pg_type="int4range", nullable=False)
        if elem_ty == "int8":
            return ResolvedColType(pg_type="int8range", nullable=False)
        if elem_ty == "timestamptz":
            return ResolvedColType(pg_type="tstzrange", nullable=False)
        raise TypeError(f"Unsupported PostgreSQL Range element type: {elem!r}")

    if origin is list:
        elem = get_args(annotation)[0]
        elem_ty = resolve_pg_type(elem, col_origin=col_origin).pg_type
        return ResolvedColType(pg_type=f"{elem_ty}[]", nullable=False)

    if isinstance(annotation, type) and issubclass(annotation, Enum):
        members = list(annotation)
        if not members:
            raise SchemaLintError(f"Enum {annotation.__name__!r} must define at least one member")
        vals = [m.value for m in members]
        if issubclass(annotation, IntEnum) or all(
            isinstance(v, int) and not isinstance(v, bool) for v in vals
        ):
            # Opinionated default: TypeTable / lookup IntEnums map to compact 4-byte INTEGER
            # (`int4`), whereas plain `int` entity PKs stay 8-byte BIGINT (`int8`) to prevent
            # 32-bit sequence wraparound. Override via `Annotated[MyEnum, pg.Int2 | pg.BigInt]`.
            return ResolvedColType(pg_type="int4", nullable=False, enum_type=annotation)
        if all(isinstance(v, UUID) for v in vals):
            return ResolvedColType(pg_type="uuid", nullable=False, enum_type=annotation)
        if any(isinstance(v, str) for v in vals):
            raise SchemaLintError(
                f"Enum {annotation.__name__!r} uses string values; pgdorm forbids string-keyed "
                "enums/discriminators — use IntEnum (int4/int2/int8) or a UUID-valued Enum "
                "backed by a pg.TypeTable."
            )
        raise TypeError(f"Unsupported Enum member value types on {annotation.__name__!r}")

    # Opinionated default: plain Python `int` maps to 8-byte BIGINT (`int8`) so entity primary keys
    # never risk 32-bit sequence exhaustion; use `pg.Int4` / `pg.Int2` (or an `IntEnum` TypeTable)
    # when a narrower integer width is intended.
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
        return ResolvedColType(pg_type=scalar_map[annotation], nullable=False)

    raise TypeError(f"Unsupported Python type for PostgreSQL column: {annotation!r}")
