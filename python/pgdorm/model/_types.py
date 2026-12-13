import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, is_dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, IntEnum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from types import UnionType
from typing import (
    Annotated,
    Any,
    Protocol,
    TypeAliasType,
    TypeForm,
    Union,
    get_args,
    get_origin,
    runtime_checkable,
)
from uuid import UUID

from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits, PgInfinity, _require_enum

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


@runtime_checkable
class _ModelDumpable(Protocol):
    def model_dump(self, *, mode: str = ...) -> JsonValue: ...


class _DataclassFieldProto(Protocol):
    @property
    def name(self) -> str: ...


class _DataclassLike(Protocol):
    @property
    def __dataclass_fields__(self) -> Mapping[str, _DataclassFieldProto]: ...


# fmt: off
type PgScalar = (
    bool | int | float | str | bytes | bytearray | UUID | date | time | datetime | timedelta
    | Decimal | IPv4Address | IPv6Address | IPv4Interface | IPv6Interface
    | IPv4Network | IPv6Network | PgInfinity | Enum
    | _RangeLike | _ModelDumpable | _DataclassLike | None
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


class PgdormError(Exception):
    pass


class SchemaLintError(PgdormError, ValueError):
    pass


class QueryBuildError(PgdormError, ValueError):
    pass


class NoResultError(PgdormError, LookupError):
    """Raised by `.one()` when a query returns zero rows."""


class MultipleResultsError(PgdormError, LookupError):
    """Raised by `.one()` or `.one_or_none()` when a query returns more than one row."""


class OptimisticLockError(PgdormError, RuntimeError):
    """Raised when an `xmin`-versioned update detects a concurrent modification (E9)."""


def is_plain_int(value: PgValue) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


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


type Int2 = Annotated[int, _PgTypeHint(pg_type="int2", explicit_int_width=True)]
type Int4 = Annotated[int, _PgTypeHint(pg_type="int4", explicit_int_width=True)]
type BigInt = Annotated[int, _PgTypeHint(pg_type="int8", explicit_int_width=True)]
type Float4 = Annotated[float, _PgTypeHint(pg_type="float4")]
type Timestamp = Annotated[datetime, _PgTypeHint(pg_type="timestamp")]
type TsVector = Annotated[str, _PgTypeHint(pg_type="tsvector")]
type TsQuery = Annotated[str, _PgTypeHint(pg_type="tsquery")]
type JsonPath = Annotated[str, _PgTypeHint(pg_type="jsonpath")]
type Cidr = IPv4Network | IPv6Network
type Inet = IPv4Address | IPv6Address | IPv4Interface | IPv6Interface
type Json[T] = Annotated[T, _PgTypeHint(pg_type="json")]
type Jsonb[T] = Annotated[T, _PgTypeHint(pg_type="jsonb")]


_IDENT_PART = r'(?:[A-Za-z_][A-Za-z0-9_$]*|"(?:""|[^"])+")'
_QUAL_IDENT_RE = re.compile(rf"^{_IDENT_PART}(?:\.{_IDENT_PART})?$")
_PG_TYPE_RE = re.compile(
    rf"^(?:{_IDENT_PART}(?:\.{_IDENT_PART})?"
    r"|(?:double\s+precision|character\s+varying|bit\s+varying)"
    r"|(?:time|timestamp)(?:\s*\(\s*\d+\s*\))?\s+(?:with|without)\s+time\s+zone)"
    r"(?:\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?(?:\[\])*$",
    re.IGNORECASE,
)


def validate_qual_ident(kind: str, raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned or not _QUAL_IDENT_RE.fullmatch(cleaned):
        raise SchemaLintError(f"Invalid PostgreSQL {kind} identifier: {raw!r}")
    return cleaned


def validate_pg_type_name(raw: str, *, allow_custom_prefix: bool = False) -> str:
    cleaned = raw.strip()
    has_prefix = allow_custom_prefix and cleaned.startswith("custom:")
    body = cleaned.removeprefix("custom:").strip() if has_prefix else cleaned
    if not body or not _PG_TYPE_RE.fullmatch(body):
        raise SchemaLintError(
            f"PostgreSQL type name must be a non-empty valid type identifier, got {raw!r}"
        )
    return f"custom:{body}" if has_prefix else body


@dataclass(frozen=True, kw_only=True, slots=True)
class CustomType:
    """Bind a custom/extension PostgreSQL type (PG enum, domain, citext, vector) via text format."""

    pg_type: str

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(inner, pg_type=f"custom:{validate_pg_type_name(self.pg_type)}")


class BindParamProto(Protocol):
    # typing-boundary: TypeDecorator adapts arbitrary user Python types to PG wire values
    def process_bind_param(self, value: Any) -> PgValue: ...


class JsonAdapterProto(Protocol):
    # typing-boundary: Pydantic TypeAdapter validates arbitrary JSONB target types
    def validate_python(self, value: object, /) -> object: ...


class TypeDecorator[PyT, WireT: PgValue]:
    """App-level Python <-> PostgreSQL type adapter attached via `Annotated[PyT, MyDecorator()]`."""

    impl: str = "text"

    def process_bind_param(self, value: PyT) -> WireT:
        raise NotImplementedError  # pragma: no cover

    def process_result_value(self, value: WireT) -> PyT:
        raise NotImplementedError  # pragma: no cover

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        pg_ty = validate_pg_type_name(self.impl, allow_custom_prefix=True)
        return replace(inner, pg_type=pg_ty, type_decorator=self)


@dataclass(frozen=True, kw_only=True, slots=True)
class MaxLen:
    length: int

    def __init__(self, length: int) -> None:
        object.__setattr__(self, "length", length)

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(inner, pg_type=f"varchar({self.length})", max_length=self.length)


@dataclass(frozen=True, kw_only=True, slots=True)
class Numeric:
    precision: int
    scale: int | None = None

    def __init__(self, precision: int, scale: int | None = None) -> None:
        object.__setattr__(self, "precision", precision)
        object.__setattr__(self, "scale", scale)

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        pg_ty = (
            f"numeric({self.precision},{self.scale})"
            if self.scale is not None
            else f"numeric({self.precision})"
        )
        return replace(
            inner, pg_type=pg_ty, numeric_precision=self.precision, numeric_scale=self.scale
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Range[T]:
    lower: T | None = None
    upper: T | None = None
    lower_inc: bool = True
    upper_inc: bool = False
    empty: bool = False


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
    type_decorator: BindParamProto | None = None
    json_adapter: JsonAdapterProto | None = None
    array_dims: int = 0


def _build_json_adapter(elem: TypeFormLike) -> JsonAdapterProto | None:
    if not (isinstance(elem, type) and (is_dataclass(elem) or hasattr(elem, "model_validate"))):
        return None
    try:  # pydantic is the optional `pgdorm[pydantic]` extra; only typed JSON targets need it
        from pydantic import TypeAdapter  # noqa: PLC0415
    except ImportError as exc:
        msg = f"Json/Jsonb[{elem.__name__}] validates through pydantic: uv add 'pgdorm[pydantic]'"
        raise SchemaLintError(msg) from exc
    return TypeAdapter(elem)


SCALAR_PG_TYPES: frozendict[object, str] = frozendict(
    {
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
        IPv4Network: "cidr",
        IPv6Network: "cidr",
    }
)


_RANGE_PG_TYPES: frozendict[str, str] = frozendict(
    {
        "int4": "int4range",
        "int8": "int8range",
        "numeric": "numrange",
        "timestamp": "tsrange",
        "timestamptz": "tstzrange",
        "date": "daterange",
    }
)


def _unwrap_type_alias(tp: TypeFormLike) -> TypeFormLike:
    raw: object = tp
    return _unwrap_type_alias(raw.__value__) if isinstance(raw, TypeAliasType) else tp


def _resolve_annotated(annotation: TypeFormLike, *, col_origin: TypeFormLike) -> ResolvedColType:
    base, *raw_metadata = get_args(annotation)
    metadata: list[object] = []
    for meta in raw_metadata:
        unwrapped = meta.__value__ if isinstance(meta, TypeAliasType) else meta
        if get_origin(unwrapped) is Annotated:
            metadata.extend(get_args(unwrapped)[1:])
        else:
            metadata.append(unwrapped)
    resolved = (
        ResolvedColType(pg_type="text", nullable=False, py_type=base)
        if any(isinstance(m, (TypeDecorator, CustomType)) for m in metadata)
        else resolve_pg_type(base, col_origin=col_origin)
    )
    for meta in metadata:
        if isinstance(meta, _TypeModifier):
            resolved = meta.apply_pg_type(resolved)
    return resolved


def _resolve_enum(annotation: type[Enum]) -> ResolvedColType:
    members = list(annotation)
    if not members:
        raise SchemaLintError(f"Enum {annotation.__name__!r} must define at least one member")
    vals = [m.value for m in members]
    if issubclass(annotation, IntEnum) or all(is_plain_int(v) for v in vals):
        # TypeTable / lookup IntEnums map to compact 4-byte INTEGER (`int4`); plain `int`
        # entity PKs stay 8-byte BIGINT (`int8`). Override via `Annotated[MyEnum, pg.Int2|BigInt]`.
        pg_ty = "int4"
    elif all(isinstance(v, UUID) for v in vals):
        pg_ty = "uuid"
    elif any(isinstance(v, str) for v in vals):
        raise SchemaLintError(
            f"Enum {annotation.__name__!r} uses string values; pgdorm forbids string-keyed "
            "enums/discriminators — use IntEnum (int4/int2/int8) or a UUID-valued Enum "
            "backed by a pg.TypeTable."
        )
    else:
        raise TypeError(f"Unsupported Enum member value types on {annotation.__name__!r}")
    return ResolvedColType(pg_type=pg_ty, nullable=False, py_type=annotation, enum_type=annotation)


def _resolve_union(annotation: TypeFormLike, *, col_origin: TypeFormLike) -> ResolvedColType:
    raw_args = get_args(annotation)
    has_none = type(None) in raw_args
    flat: list[TypeFormLike] = []
    for raw_arg in raw_args:
        if raw_arg is type(None):
            continue
        arg = _unwrap_type_alias(raw_arg)
        if get_origin(arg) in (Union, UnionType):
            flat.extend(a for a in get_args(arg) if a is not type(None))
        else:
            flat.append(arg)
    if len(flat) == 1:
        return replace(resolve_pg_type(flat[0], col_origin=col_origin), nullable=has_none)
    pg_types = {SCALAR_PG_TYPES.get(a) for a in flat}
    if len(pg_types) == 1 and (shared := next(iter(pg_types))) is not None:
        return ResolvedColType(pg_type=shared, nullable=has_none, py_type=annotation)
    raise TypeError(f"Unsupported union type for PG column: {annotation!r}")


def resolve_pg_type(annotation: TypeFormLike, *, col_origin: TypeFormLike) -> ResolvedColType:
    annotation = _unwrap_type_alias(annotation)
    origin = get_origin(annotation)
    if origin is col_origin:
        out = resolve_pg_type(get_args(annotation)[0], col_origin=col_origin)
    elif origin in (Union, UnionType):
        out = _resolve_union(annotation, col_origin=col_origin)
    elif origin in (Jsonb, Json):
        elem = get_args(annotation)[0]
        out = ResolvedColType(
            pg_type="jsonb" if origin is Jsonb else "json",
            nullable=False,
            py_type=elem,
            json_adapter=_build_json_adapter(elem),
        )
    elif origin is Annotated:
        out = _resolve_annotated(annotation, col_origin=col_origin)
    elif origin is Range:
        elem = get_args(annotation)[0]
        if not (rty := _RANGE_PG_TYPES.get(resolve_pg_type(elem, col_origin=col_origin).pg_type)):
            raise TypeError(f"Unsupported PostgreSQL Range element type: {elem!r}")
        out = ResolvedColType(pg_type=rty, nullable=False, py_type=annotation)
    elif origin is list:
        el = resolve_pg_type(get_args(annotation)[0], col_origin=col_origin)
        out = replace(
            el, pg_type=f"{el.pg_type}[]", py_type=annotation, array_dims=el.array_dims + 1
        )
    elif isinstance(annotation, type) and issubclass(annotation, Enum):
        out = _resolve_enum(annotation)
    elif (scalar_pg := SCALAR_PG_TYPES.get(annotation)) is not None:
        out = ResolvedColType(pg_type=scalar_pg, nullable=False, py_type=annotation)
    else:
        raise TypeError(f"Unsupported Python type for PostgreSQL column: {annotation!r}")
    return out


type FrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]


def _validate_frame_bound(bound: FrameBound) -> None:
    if isinstance(bound, tuple):
        offset, direction = bound
        if not is_plain_int(offset) or offset < 0:
            raise ValueError(f"Window frame offset must be a non-negative integer, got {offset!r}")
        _require_enum(direction, FrameOffsetDir, param="direction")
        return
    _require_enum(bound, FrameBoundKind, param="bound")


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    """Typed PostgreSQL window frame specification (forbids raw SQL frame strings)."""

    units: FrameUnits = FrameUnits.ROWS
    start: FrameBound = FrameBoundKind.UNBOUNDED_PRECEDING
    end: FrameBound | None = FrameBoundKind.CURRENT_ROW

    def __post_init__(self) -> None:
        _require_enum(self.units, FrameUnits, param="units")
        _validate_frame_bound(self.start)
        if self.end is not None:
            _validate_frame_bound(self.end)


def rows_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.ROWS, start=start, end=end)


def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.RANGE, start=start, end=end)


def groups_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.GROUPS, start=start, end=end)
