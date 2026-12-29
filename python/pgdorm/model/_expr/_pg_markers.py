"""PostgreSQL annotation markers, extension toolkit types, `Interval`, `Range`, and `dump_json`."""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import Annotated, NewType, TypeAliasType, get_origin
from uuid import UUID

from pgdorm._compat import TypeForm
from pgdorm.model._expr._builtins import validate_json_safe_operator
from pgdorm.model._expr._errors import SchemaLintError
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._idents import (
    validate_collation,
    validate_extension_name,
    validate_extension_version,
    validate_index_am,
    validate_pg_operator,
    validate_schema_name,
)
from pgdorm.model._expr._pg_values import Interval, Range, validate_custom_pg_type

type JsonValue = bool | int | float | str | Sequence[JsonValue] | Mapping[str, JsonValue] | None
type InetScalar = (
    IPv4Network | IPv6Network | IPv4Interface | IPv6Interface | IPv4Address | IPv6Address | str
)
type PgScalar = (
    bool
    | int
    | float
    | str
    | bytes
    | Decimal
    | UUID
    | date
    | datetime
    | time
    | timedelta
    | Interval
    | Point
    | Box
    | InetScalar
    | Enum
    | None
)
type PgValue = PgScalar | Range[object] | Sequence[object] | Mapping[str, object]


def _check_ext(extension: Extension | None, owner: str) -> Extension | None:
    if extension is not None and not isinstance(extension, Extension):
        raise TypeError(
            f"{owner} extension= expects a pg.Extension or None, got {type(extension).__name__}"
        )
    return extension


class Extension:
    """Declarative PostgreSQL extension requirement."""

    __slots__ = ("name", "schema", "version")
    name: str
    schema: str | None
    version: str | None

    def __init__(
        self,
        name: str,
        *,
        schema: str | None = None,
        version: str | None = None,
    ) -> None:
        self.name = validate_extension_name(name)
        if schema is not None:
            if not isinstance(schema, str):
                raise TypeError(f"Extension schema must be a str, got {type(schema).__name__}")
            try:
                schema = validate_schema_name(schema)
            except SchemaLintError as exc:
                raise SchemaLintError(f"Invalid PostgreSQL extension schema: {schema!r}") from exc
        self.schema = schema
        self.version = validate_extension_version(version)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Extension):
            return (self.name, self.schema, self.version) == (
                other.name,
                other.schema,
                other.version,
            )
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.name, self.schema, self.version))

    def __repr__(self) -> str:
        return f"Extension({self.name!r}, schema={self.schema!r}, version={self.version!r})"


class IndexAccessMethod:
    """Custom PostgreSQL index access method (e.g. `hnsw` from `pgvector`)."""

    __slots__ = ("extension", "name")
    name: str
    extension: Extension | None

    def __init__(self, name: str, *, extension: Extension | None = None) -> None:
        self.name = validate_index_am(name)
        self.extension = _check_ext(extension, "IndexAccessMethod")

    def __str__(self) -> str:
        return self.name

    def __eq__(self, other: object) -> bool:
        if isinstance(other, IndexAccessMethod):
            return self.name == other.name and self.extension == other.extension
        return NotImplemented

    def __hash__(self) -> int:
        return hash((self.name, self.extension))


class InfixOpBase:
    """Non-generic base class for typed PostgreSQL infix operators."""

    __slots__ = ("extension", "symbol")
    symbol: str
    extension: Extension | None


def _is_valid_type_form(val: object) -> bool:
    return isinstance(val, (type, NewType, TypeAliasType)) or get_origin(val) is not None


class InfixOp[R](InfixOpBase):
    """Typed custom PostgreSQL infix operator (e.g. `<->` vector distance)."""

    __slots__ = ("returns",)
    returns: TypeForm[R]

    def __init__(
        self,
        symbol: str,
        *,
        returns: TypeForm[R],
        extension: Extension | None = None,
    ) -> None:
        self.symbol = validate_json_safe_operator(validate_pg_operator(symbol))
        if not _is_valid_type_form(returns):
            raise TypeError(
                f"InfixOp returns= must be a Python type or type annotation, got {returns!r}"
            )
        self.returns = returns
        self.extension = _check_ext(extension, "InfixOp")


class CustomType:
    """Annotation marker binding a column or cast to a PostgreSQL extension/domain type."""

    __slots__ = ("extension", "pg_type")
    pg_type: str
    extension: Extension | None

    def __init__(self, pg_type: str, *, extension: Extension | None = None) -> None:
        cleaned = validate_custom_pg_type(pg_type)
        ext = _check_ext(extension, "CustomType")
        if (
            ext is not None
            and ext.schema not in (None, "public")
            and "." not in cleaned.split("(", 1)[0]
        ):
            cleaned = f"{ext.schema}.{cleaned}"
        self.pg_type = cleaned
        self.extension = ext


class Collate:
    """Annotation marker attaching a PostgreSQL `COLLATE` clause to a column."""

    __slots__ = ("name",)
    name: str

    def __init__(self, name: str) -> None:
        self.name = validate_collation(name)


class MaxLen:
    """Annotation marker mapping `str` to `varchar(n)`."""

    __slots__ = ("length",)
    length: int

    def __init__(self, length: int) -> None:
        if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
            raise SchemaLintError(f"MaxLen requires a positive int, got {length!r}")
        self.length = length


class Numeric:
    """Annotation marker mapping `Decimal` to `numeric(precision[, scale])`."""

    __slots__ = ("precision", "scale")
    precision: int
    scale: int | None

    def __init__(self, precision: int, scale: int | None = None) -> None:
        if isinstance(precision, bool) or not isinstance(precision, int) or precision < 1:
            raise SchemaLintError(f"Numeric precision must be an int >= 1, got {precision!r}")
        if scale is not None:
            bad_sc = (
                isinstance(scale, bool)
                or not isinstance(scale, int)
                or scale < 0
                or scale > precision
            )
            if bad_sc:
                raise SchemaLintError(
                    f"Numeric scale must satisfy 0 <= scale <= {precision}, got {scale!r}"
                )
        self.precision = precision
        self.scale = scale


class _PgMarker:
    __slots__ = ("pg_type",)
    pg_type: str

    def __init__(self, pg_type: str) -> None:
        self.pg_type = pg_type


type Int2 = Annotated[int, _PgMarker("int2")]
type Int4 = Annotated[int, _PgMarker("int4")]
type BigInt = Annotated[int, _PgMarker("int8")]
type Float4 = Annotated[float, _PgMarker("float4")]
type Timestamp = Annotated[datetime, _PgMarker("timestamp")]
type Inet = Annotated[IPv4Address | IPv6Address | IPv4Interface | IPv6Interface, _PgMarker("inet")]
type Cidr = Annotated[IPv4Network | IPv6Network, _PgMarker("cidr")]
type TsVector = Annotated[str, _PgMarker("tsvector")]
type TsQuery = Annotated[str, _PgMarker("tsquery")]


type RegConfig = Annotated[str, _PgMarker("regconfig")]
type PgLsn = Annotated[str, _PgMarker("pg_lsn")]
type Tid = Annotated[tuple[int, int], _PgMarker("tid")]
type Xid8 = Annotated[int, _PgMarker("xid8")]
type Oid8 = Annotated[int, _PgMarker("oid8")]
