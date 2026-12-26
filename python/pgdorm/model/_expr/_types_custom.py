"""Core model type aliases, protocols, errors, extensions, operators, and modifiers."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import Field, dataclass, field, replace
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
from typing import Annotated, Any, ClassVar, Never, Protocol, TypeGuard, runtime_checkable
from uuid import UUID

from pgdorm._compat import TypeForm
from pgdorm._pgdorm import (
    PgdormError,
)
from pgdorm._pgdorm import (
    validate_custom_pg_type as _rust_validate_custom_pg_type,
)
from pgdorm._pgdorm import (
    validate_pg_operator as _rust_validate_pg_operator,
)
from pgdorm.enums import PgInfinity
from pgdorm.model._expr._geom import Box, Point

type JsonScalar = bool | int | float | str | None
type JsonValue = JsonScalar | Sequence[JsonValue] | Mapping[str, JsonValue]
type JsonObject = dict[str, JsonValue]
type TypeFormLike = TypeForm[Any]  # typing-boundary: PEP 747 TypeForm accepts any annotation


class _RangeLike(Protocol):
    @property
    def lower(self) -> int | date | datetime | PgInfinity | None: ...
    @property
    def upper(self) -> int | date | datetime | PgInfinity | None: ...
    @property
    def lower_inc(self) -> bool: ...
    @property
    def upper_inc(self) -> bool: ...
    @property
    def empty(self) -> bool: ...


class _IntervalLike(Protocol):
    @property
    def months(self) -> int: ...
    @property
    def days(self) -> int: ...
    @property
    def microseconds(self) -> int: ...


@runtime_checkable
class _ModelDumpable(Protocol):
    def model_dump(self, *, mode: str = ...) -> JsonValue: ...


class _DataclassLike(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field]]


# fmt: off
type PgScalar = (
    bool | int | float | str | bytes | bytearray | UUID | date | time | datetime | timedelta
    | Decimal | IPv4Address | IPv6Address | IPv4Interface | IPv6Interface
    | IPv4Network | IPv6Network | PgInfinity | Point | Box | Enum
    | _RangeLike | _IntervalLike | _ModelDumpable | _DataclassLike | None
)
# fmt: on
type PgValue = PgScalar | Sequence[PgValue] | Mapping[str, PgValue]


class UnsetType:
    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET = UnsetType()


class TableRef(Protocol):
    @property
    def __name__(self) -> str: ...
    @property
    def __pg_table__(self) -> str: ...
    @property
    def __pg_schema__(self) -> str | None: ...


class SchemaLintError(PgdormError, ValueError):
    pass


class QueryBuildError(PgdormError, ValueError):
    pass


def _unpickle_lookup_error[E: (NoResultError, MultipleResultsError)](
    cls: type[E],
    message: str,
    tag: str | None,
    table: str | None,
    shape_hash: int | None,
) -> E:
    return cls(message, tag=tag, table=table, shape_hash=shape_hash)


class _LookupResultError(PgdormError, LookupError):
    """Base for `NoResultError` and `MultipleResultsError` carrying redacted query context."""

    def __init__(
        self,
        message: str,
        *,
        tag: str | None = None,
        table: str | None = None,
        shape_hash: int | None = None,
    ) -> None:
        super().__init__(message)
        self.tag = tag
        self.table = table
        self.shape_hash = shape_hash

    def __reduce__(self) -> tuple[object, tuple[object, ...]]:
        return (
            _unpickle_lookup_error,
            (type(self), str(self), self.tag, self.table, self.shape_hash),
        )


class NoResultError(_LookupResultError):
    """Raised by `.one()` when a query returns zero rows."""


class MultipleResultsError(_LookupResultError):
    """Raised by `.one()` or `.one_or_none()` when a query returns more than one row."""


class OptimisticLockError(PgdormError, RuntimeError):
    """Raised when an `xmin`-versioned update detects a concurrent modification (E9)."""


def is_plain_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


class BindParamProto(Protocol):
    # typing-boundary: TypeDecorator adapts arbitrary user Python types to PG wire values
    def process_bind_param(self, value: Any) -> PgValue: ...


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


type Int2 = Annotated[int, _PgTypeHint(pg_type="int2", explicit_int_width=True)]
type Int4 = Annotated[int, _PgTypeHint(pg_type="int4", explicit_int_width=True)]
type BigInt = Annotated[int, _PgTypeHint(pg_type="int8", explicit_int_width=True)]
type Oid8 = Annotated[int, _PgTypeHint(pg_type="oid8", explicit_int_width=True)]
type Xid8 = Annotated[int, _PgTypeHint(pg_type="xid8", explicit_int_width=True)]
type PgLsn = Annotated[str, _PgTypeHint(pg_type="pg_lsn")]
type Tid = Annotated[tuple[int, int], _PgTypeHint(pg_type="tid")]
type Float4 = Annotated[float, _PgTypeHint(pg_type="float4")]
type Timestamp = Annotated[datetime, _PgTypeHint(pg_type="timestamp")]
type TsVector = Annotated[str, _PgTypeHint(pg_type="tsvector")]
type TsQuery = Annotated[str, _PgTypeHint(pg_type="tsquery")]
type RegConfig = Annotated[str, _PgTypeHint(pg_type="regconfig")]
type Cidr = IPv4Network | IPv6Network
type Inet = IPv4Address | IPv6Address | IPv4Interface | IPv6Interface

_PG_MAX_IDENT_BYTES = 63
_EXT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_EXT_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_EXT_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_AM_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _validate_extension_name(name: str) -> str:
    if not isinstance(name, str):
        raise TypeError(f"Extension name must be a str, got {type(name).__name__}")
    if not _EXT_NAME_RE.fullmatch(name) or len(name.encode("utf-8")) > _PG_MAX_IDENT_BYTES:
        raise SchemaLintError(
            f"Invalid PostgreSQL extension name {name!r}; expected ASCII identifier "
            "(letters, digits, '_', '-') up to 63 bytes."
        )
    return name


def _validate_extension_schema(schema: str) -> str:
    if not isinstance(schema, str):
        raise TypeError(f"Extension schema must be a str, got {type(schema).__name__}")
    if (
        not _EXT_SCHEMA_RE.fullmatch(schema)
        or len(schema.encode("utf-8")) > _PG_MAX_IDENT_BYTES
        or schema == "_pgdorm"
        or schema.startswith("pg_")
    ):
        raise SchemaLintError(
            f"Invalid PostgreSQL extension schema {schema!r}; expected a non-reserved "
            "lowercase identifier up to 63 bytes."
        )
    return schema


def _validate_extension_version(version: str | None) -> str | None:
    if version is None:
        return None
    if not isinstance(version, str):
        raise TypeError(f"Extension version must be a str or None, got {type(version).__name__}")
    if not _EXT_VERSION_RE.fullmatch(version):
        raise SchemaLintError(f"Invalid PostgreSQL extension version {version!r}.")
    return version


@dataclass(frozen=True, kw_only=True, slots=True)
class Extension:
    """Declarative PostgreSQL extension descriptor (`CREATE EXTENSION IF NOT EXISTS ...`)."""

    name: str = field(kw_only=False)
    schema: str = "public"
    version: str | None = None

    def __post_init__(self) -> None:
        _validate_extension_name(self.name)
        _validate_extension_schema(self.schema)
        _validate_extension_version(self.version)


def _require_opt_extension(extension: Extension | None, *, owner: str) -> None:
    if extension is not None and not isinstance(extension, Extension):
        raise TypeError(
            f"{owner}(..., extension=...) expects a pg.Extension or None, "
            f"got {type(extension).__name__}"
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexAccessMethod:
    """Custom PostgreSQL index access method descriptor (e.g. `hnsw`, `ivfflat`, `bm25`)."""

    name: str = field(kw_only=False)
    extension: Extension | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"IndexAccessMethod name must be a str, got {type(self.name).__name__}")
        if (
            not _AM_NAME_RE.fullmatch(self.name)
            or len(self.name.encode("utf-8")) > _PG_MAX_IDENT_BYTES
        ):
            raise SchemaLintError(
                f"Invalid PostgreSQL index access method {self.name!r}; "
                "expected lowercase identifier matching `^[a-z_][a-z0-9_]*$` up to 63 bytes."
            )
        _require_opt_extension(self.extension, owner="IndexAccessMethod")

    def __str__(self) -> str:
        return self.name


def validate_pg_operator(symbol: str) -> str:
    """Validate PostgreSQL §4.1.3 operator syntax via `pgdorm-ir::validate_pg_operator`."""
    if not isinstance(symbol, str):
        raise TypeError(f"PostgreSQL operator symbol must be a str, got {type(symbol).__name__}")
    try:
        _rust_validate_pg_operator(symbol)
    except ValueError as exc:
        raise SchemaLintError(
            f"Invalid PostgreSQL operator symbol {symbol!r}; must obey PostgreSQL §4.1.3 "
            "operator lexical rules."
        ) from exc
    return symbol


@dataclass(frozen=True, kw_only=True, slots=True)
class InfixOpBase:
    """Non-generic base for typed PostgreSQL infix operator descriptors."""

    symbol: str = field(kw_only=False)
    extension: Extension | None = None

    def __post_init__(self) -> None:
        validate_pg_operator(self.symbol)
        _require_opt_extension(self.extension, owner="InfixOp")


@dataclass(frozen=True, kw_only=True, slots=True)
class InfixOp[R = PgValue](InfixOpBase):
    """Typed PostgreSQL infix operator descriptor (e.g. `<->`, `<=>`, `&&`) for `.op(...)`."""

    returns: type[R]

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.returns, type):
            raise TypeError(
                f"InfixOp(..., returns=...) must be a Python type, got {self.returns!r}"
            )


class SettingBase:
    """Non-generic base for `Setting[T]` so heterogeneous `local_settings` maps avoid `Any`."""

    __slots__ = ()
    name: str
    pg_type: str

    def _encode_raw(self, val: object) -> str:
        raise NotImplementedError  # pragma: no cover

    @property
    def _rust(self) -> Never:
        raise TypeError(
            f"Cannot pass pg.Setting({self.name!r}) directly into a SQL expression; "
            "Use setting.current() inside SQL expressions."
        )


def reject_setting_in_expr(value: object) -> None:
    if isinstance(value, SettingBase):
        raise TypeError(
            f"Cannot pass pg.Setting({value.name!r}) directly into a SQL expression; "
            "Use setting.current() inside SQL expressions."
        )


_FORBIDDEN_JSON_PG_TYPES = frozenset({"json", "jsonb", "jsonpath"})
_JSON_FORBIDDEN_MSG = (
    "Untyped JSON/JSONB table columns are forbidden in pgdorm; use a typed JSONB column "
    "(`Col[MyModel] = pg.jsonb()` with a Pydantic BaseModel or @dataclass), or model "
    "structured data as typed relational columns or normalized child tables."
)


def _reject_json_pg_type(raw_pg_type: str) -> None:
    cleaned = raw_pg_type.strip().removeprefix("custom:").strip()
    while cleaned.endswith("[]"):
        cleaned = cleaned[:-2].strip()
    parts = [p.strip().strip('"').strip().lower() for p in cleaned.split(".")]
    base = parts[-1] if parts else ""
    if base in _FORBIDDEN_JSON_PG_TYPES and (len(parts) == 1 or parts[0] == "pg_catalog"):
        raise SchemaLintError(_JSON_FORBIDDEN_MSG)


_IDENT_PART = r'(?:[A-Za-z_][A-Za-z0-9_$]*|"(?:""|[^"])+")'
_QUAL_IDENT_RE = re.compile(rf"^{_IDENT_PART}(?:\.{_IDENT_PART})?$")


def validate_qual_ident(kind: str, raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned or not _QUAL_IDENT_RE.fullmatch(cleaned):
        raise SchemaLintError(f"Invalid PostgreSQL {kind} identifier: {raw!r}")
    return cleaned


def validate_pg_type_name(raw: str, *, allow_custom_prefix: bool = False) -> str:
    cleaned = raw.strip()
    has_prefix = allow_custom_prefix and cleaned.startswith("custom:")
    body = cleaned.removeprefix("custom:").strip() if has_prefix else cleaned
    try:
        _rust_validate_custom_pg_type(body)
    except ValueError as exc:
        raise SchemaLintError(
            f"PostgreSQL type name must be a non-empty valid type identifier, got {raw!r}"
        ) from exc
    return f"custom:{body}" if has_prefix else body


@dataclass(frozen=True, kw_only=True, slots=True)
class ResolvedColType:
    pg_type: str
    nullable: bool
    py_type: TypeFormLike | None = None
    enum_type: type[Enum] | None = None
    explicit_int_width: bool = False
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    collation: str | None = None
    type_decorator: BindParamProto | None = None
    extension: Extension | None = None
    array_dims: int = 0
    allows_infinity: bool = False
    is_pg_interval: bool = False
