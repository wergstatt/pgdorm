import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, IntEnum
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from types import UnionType
from typing import (
    Annotated,
    Any,
    Literal,
    Protocol,
    Union,
    get_args,
    get_origin,
    runtime_checkable,
)
from uuid import UUID

from pydantic import TypeAdapter


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, (UUID, Decimal, IPv4Address, IPv6Address, IPv4Interface, IPv6Interface)):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def dump_json(obj: Any) -> str:
    """Serialize Python values to strict RFC 8259 JSON (rejecting NaN/Infinity, O8)."""
    if hasattr(obj, "model_dump"):
        obj = obj.model_dump(mode="json")
    elif is_dataclass(obj) and not isinstance(obj, type):
        obj = asdict(obj)
    return json.dumps(obj, default=_json_default, allow_nan=False)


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


class PgdormError(Exception):
    """Base exception for all Python-side pgdorm errors."""


class SchemaLintError(PgdormError, ValueError):
    """Raised when a Table or TypeTable definition violates pgdorm schema hygiene rules."""


class QueryBuildError(PgdormError, ValueError):
    """Raised when a query violates pgdorm static safety or join linting rules."""


class NoResultError(PgdormError, LookupError):
    """Raised by `.one()` when a query returns zero rows."""


class MultipleResultsError(PgdormError, LookupError):
    """Raised by `.one()` or `.one_or_none()` when a query returns more than one row."""


class OptimisticLockError(PgdormError, RuntimeError):
    """Raised when an `xmin`-versioned update detects a concurrent modification (E9)."""


def is_plain_int(value: object) -> bool:
    """True for `int` values excluding `bool` (since `isinstance(True, int)` is True)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _col_names(columns: tuple[str | Any, ...]) -> tuple[str, ...]:
    return tuple(c if isinstance(c, str) else c.name for c in columns)


@runtime_checkable
class _TypeModifier(Protocol):
    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class _PgTypeHint:
    pg_type: str
    explicit_int_width: bool = False

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(
            inner,
            pg_type=self.pg_type,
            explicit_int_width=self.explicit_int_width or inner.explicit_int_width,
        )


Int2 = Annotated[int, _PgTypeHint(pg_type="int2", explicit_int_width=True)]
Int4 = Annotated[int, _PgTypeHint(pg_type="int4", explicit_int_width=True)]
BigInt = Annotated[int, _PgTypeHint(pg_type="int8", explicit_int_width=True)]
Float4 = Annotated[float, _PgTypeHint(pg_type="float4")]

type Json[T] = Annotated[T, _PgTypeHint(pg_type="json")]
type Jsonb[T] = Annotated[T, _PgTypeHint(pg_type="jsonb")]


@dataclass(frozen=True, kw_only=True, slots=True)
class CustomType:
    """Bind a custom/extension PostgreSQL type (PG enum, domain, citext, vector) via text format."""

    pg_type: str

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        if not self.pg_type.strip():
            raise SchemaLintError("CustomType.pg_type must be non-empty")
        return replace(inner, pg_type=f"custom:{self.pg_type.strip()}")


class TypeDecorator[PyT, WireT]:
    """App-level Python <-> PostgreSQL type adapter attached via `Annotated[PyT, MyDecorator()]`."""

    impl: str = "text"

    def process_bind_param(self, value: PyT) -> WireT:
        raise NotImplementedError  # pragma: no cover

    def process_result_value(self, value: WireT) -> PyT:
        raise NotImplementedError  # pragma: no cover

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(inner, pg_type=self.impl, type_decorator=self)


@dataclass(frozen=True, kw_only=True, slots=True)
class MaxLen:
    length: int

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(inner, pg_type=f"varchar({self.length})", max_length=self.length)


@dataclass(frozen=True, kw_only=True, slots=True)
class Numeric:
    precision: int
    scale: int | None = None

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        pg_ty = (
            f"numeric({self.precision},{self.scale})"
            if self.scale is not None
            else f"numeric({self.precision})"
        )
        return replace(
            inner,
            pg_type=pg_ty,
            numeric_precision=self.precision,
            numeric_scale=self.scale,
        )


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
        return cls(strategy="range", columns=_col_names(columns))

    @classmethod
    def list(cls, *columns: str | Any) -> PartitionBy:
        return cls(strategy="list", columns=_col_names(columns))

    @classmethod
    def hash(cls, *columns: str | Any) -> PartitionBy:
        return cls(strategy="hash", columns=_col_names(columns))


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

    def __init__(self, first: Any, *rest: Any) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True)
class Unique:
    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, first: Any, *rest: Any, name: str | None = None) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level B-tree index (supports composite, unique, and partial `where=`)."""

    col_refs: tuple[Any, ...]
    name: str | None = None
    unique: bool = False
    where_sql: str | None = None

    def __init__(
        self,
        first: Any,
        *rest: Any,
        name: str | None = None,
        unique: bool = False,
        where: str | None = None,
    ) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "unique", unique)
        object.__setattr__(self, "where_sql", where)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalPrimaryKey:
    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, first: Any, *rest: Any, name: str | None = None) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "name", name)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalUnique:
    col_refs: tuple[Any, ...]
    name: str | None = None

    def __init__(self, first: Any, *rest: Any, name: str | None = None) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))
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
class PlainInheritance:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscriminatedRootInfo:
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class StiVariantInfo:
    root: type[Any]
    variant: Enum
    discriminator_col: str


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiDisjointSpec:
    variant: Enum
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiSubtypeInfo:
    parent: type[Any]
    pk_name: str
    disjoint: CtiDisjointSpec | None = None


type InheritanceInfo = PlainInheritance | DiscriminatedRootInfo | StiVariantInfo | CtiSubtypeInfo

PLAIN_INHERITANCE = PlainInheritance()


def fixed_variant(info: InheritanceInfo) -> tuple[str, Enum] | None:
    """Return `(discriminator_col, variant)` if this table fixes a single variant."""
    match info:
        case StiVariantInfo(discriminator_col=d, variant=v):
            return (d, v)
        case CtiSubtypeInfo(disjoint=CtiDisjointSpec(discriminator_col=d, variant=v)):
            return (d, v)
        case _:
            return None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FieldSpec:
    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    server_managed: bool = False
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
    py_type: Any = Any
    enum_type: type[Enum] | None = None
    explicit_int_width: bool = False
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    type_decorator: TypeDecorator[Any, Any] | None = None
    json_adapter: Any | None = None


def _build_json_adapter(elem: Any) -> Any | None:
    if isinstance(elem, type) and (is_dataclass(elem) or hasattr(elem, "model_validate")):
        return TypeAdapter(elem)
    return None


def resolve_pg_type(annotation: Any, *, col_origin: Any) -> ResolvedColType:
    origin = get_origin(annotation)

    if origin is col_origin:
        return resolve_pg_type(get_args(annotation)[0], col_origin=col_origin)

    if origin is Union or origin is UnionType:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) != 1:
            raise TypeError(f"Unsupported union type for PG column: {annotation!r}")
        inner = resolve_pg_type(args[0], col_origin=col_origin)
        return replace(inner, nullable=True)

    if origin is Jsonb:
        elem = get_args(annotation)[0]
        return ResolvedColType(
            pg_type="jsonb", nullable=False, py_type=elem, json_adapter=_build_json_adapter(elem)
        )

    if origin is Json:
        elem = get_args(annotation)[0]
        return ResolvedColType(
            pg_type="json", nullable=False, py_type=elem, json_adapter=_build_json_adapter(elem)
        )

    if origin is Annotated:
        args = get_args(annotation)
        base, raw_metadata = args[0], args[1:]
        metadata: list[Any] = []
        for meta in raw_metadata:
            if get_origin(meta) is Annotated:
                metadata.extend(get_args(meta)[1:])
            else:
                metadata.append(meta)
        has_decorator_or_custom = any(isinstance(m, (TypeDecorator, CustomType)) for m in metadata)
        if has_decorator_or_custom:
            resolved = ResolvedColType(pg_type="text", nullable=False, py_type=base)
        else:
            resolved = resolve_pg_type(base, col_origin=col_origin)
        for meta in metadata:
            if isinstance(meta, _TypeModifier):
                resolved = meta.apply_pg_type(resolved)
        return resolved

    if origin is Range:
        elem = get_args(annotation)[0]
        elem_ty = resolve_pg_type(elem, col_origin=col_origin).pg_type
        if elem_ty == "int4":
            return ResolvedColType(pg_type="int4range", nullable=False, py_type=annotation)
        if elem_ty == "int8":
            return ResolvedColType(pg_type="int8range", nullable=False, py_type=annotation)
        if elem_ty == "timestamptz":
            return ResolvedColType(pg_type="tstzrange", nullable=False, py_type=annotation)
        if elem_ty == "date":
            return ResolvedColType(pg_type="daterange", nullable=False, py_type=annotation)
        raise TypeError(f"Unsupported PostgreSQL Range element type: {elem!r}")

    if origin is list:
        elem = get_args(annotation)[0]
        elem_ty = resolve_pg_type(elem, col_origin=col_origin).pg_type
        return ResolvedColType(pg_type=f"{elem_ty}[]", nullable=False, py_type=annotation)

    if isinstance(annotation, type) and issubclass(annotation, Enum):
        members = list(annotation)
        if not members:
            raise SchemaLintError(f"Enum {annotation.__name__!r} must define at least one member")
        vals = [m.value for m in members]
        if issubclass(annotation, IntEnum) or all(is_plain_int(v) for v in vals):
            # Opinionated default: TypeTable / lookup IntEnums map to compact 4-byte INTEGER
            # (`int4`), whereas plain `int` entity PKs stay 8-byte BIGINT (`int8`) to prevent
            # 32-bit sequence wraparound. Override via `Annotated[MyEnum, pg.Int2 | pg.BigInt]`.
            return ResolvedColType(
                pg_type="int4", nullable=False, py_type=annotation, enum_type=annotation
            )
        if all(isinstance(v, UUID) for v in vals):
            return ResolvedColType(
                pg_type="uuid", nullable=False, py_type=annotation, enum_type=annotation
            )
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
        date: "date",
        time: "time",
        datetime: "timestamptz",
        timedelta: "interval",
        Decimal: "numeric",
        IPv4Address: "inet",
        IPv6Address: "inet",
        IPv4Interface: "inet",
        IPv6Interface: "inet",
    }
    if annotation in scalar_map:
        return ResolvedColType(pg_type=scalar_map[annotation], nullable=False, py_type=annotation)

    raise TypeError(f"Unsupported Python type for PostgreSQL column: {annotation!r}")
