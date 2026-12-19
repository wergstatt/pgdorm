import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import Field, dataclass, field, is_dataclass, replace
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
    ClassVar,
    Never,
    Protocol,
    TypeAliasType,
    TypeForm,
    TypeGuard,
    Union,
    get_args,
    get_origin,
    runtime_checkable,
)
from uuid import UUID

lazy from pydantic import BaseModel, RootModel, TypeAdapter

from pgdorm._pgdorm import (
    validate_custom_pg_type as _rust_validate_custom_pg_type,
)
from pgdorm._pgdorm import (
    validate_pg_operator as _rust_validate_pg_operator,
)
from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits, PgInfinity, _require_enum
from pgdorm.model._jsonb_dc import _DataclassJsonbAdapter, _unwrap_hint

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


class _DataclassLike(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field]]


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


def is_plain_int(value: object) -> TypeGuard[int]:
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
class CustomType:
    """Bind a custom/extension PostgreSQL type (PG enum, domain, citext, vector, geometry)."""

    pg_type: str = field(kw_only=False)
    extension: Extension | None = None

    def __post_init__(self) -> None:
        _reject_json_pg_type(self.pg_type)
        _require_opt_extension(self.extension, owner="CustomType")

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        validated = validate_pg_type_name(self.pg_type)
        return replace(
            inner,
            pg_type=f"custom:{validated}",
            extension=self.extension or inner.extension,
        )


class BindParamProto(Protocol):
    # typing-boundary: TypeDecorator adapts arbitrary user Python types to PG wire values
    def process_bind_param(self, value: Any) -> PgValue: ...


class TypeDecorator[PyT, WireT: PgValue]:
    """App-level Python <-> PostgreSQL type adapter attached via `Annotated[PyT, MyDecorator()]`."""

    impl: str = "text"

    def process_bind_param(self, value: PyT) -> WireT:
        raise NotImplementedError  # pragma: no cover

    def process_result_value(self, value: WireT) -> PyT:
        raise NotImplementedError  # pragma: no cover

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        pg_ty = validate_pg_type_name(self.impl, allow_custom_prefix=True)
        _reject_json_pg_type(pg_ty)
        return replace(inner, pg_type=pg_ty, type_decorator=self)


@dataclass(frozen=True, kw_only=True, slots=True)
class MaxLen:
    length: int

    def __init__(self, length: int) -> None:
        if not is_plain_int(length) or length <= 0:
            raise SchemaLintError(f"pg.MaxLen(...) must be a positive int, got {length!r}")
        object.__setattr__(self, "length", length)

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        if inner.pg_type != "text":
            raise SchemaLintError(
                f"pg.MaxLen({self.length}) only applies to str/TEXT columns, got {inner.pg_type!r}"
            )
        return replace(inner, pg_type=f"varchar({self.length})", max_length=self.length)


@dataclass(frozen=True, kw_only=True, slots=True)
class Numeric:
    precision: int
    scale: int | None = None

    def __init__(self, precision: int, scale: int | None = None) -> None:
        if not is_plain_int(precision) or precision < 1:
            raise SchemaLintError(f"pg.Numeric(precision=...) must be >= 1, got {precision!r}")
        if scale is not None and (not is_plain_int(scale) or scale < 0 or scale > precision):
            raise SchemaLintError(
                f"pg.Numeric({precision}, scale=...) requires 0 <= scale <= {precision}, "
                f"got {scale!r}"
            )
        object.__setattr__(self, "precision", precision)
        object.__setattr__(self, "scale", scale)

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        if inner.pg_type != "numeric":
            raise SchemaLintError(
                f"pg.Numeric({self.precision}) only applies to Decimal/NUMERIC columns, "
                f"got {inner.pg_type!r}"
            )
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
    lower: T | None = field(default=None, kw_only=False)
    upper: T | None = field(default=None, kw_only=False)
    lower_inc: bool = True
    upper_inc: bool = False
    empty: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class Collate:
    """`Annotated` metadata marker attaching a PostgreSQL `COLLATE` clause to a column."""

    name: str

    def __init__(self, name: str) -> None:
        if not isinstance(name, str):
            raise TypeError(f"pg.Collate name must be a str, got {type(name).__name__}")
        if "\0" in name:
            raise SchemaLintError(f"Invalid PostgreSQL collation identifier: {name!r}")
        object.__setattr__(self, "name", validate_qual_ident("collation", name))

    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType:
        return replace(inner, collation=self.name)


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


_JSONB_TYPED_ONLY_MSG = (
    "Untyped JSONB bags (dict, JsonObject, JsonValue, list, object, Any, or scalars) remain "
    "forbidden; pg.jsonb() requires a typed Pydantic BaseModel, @dataclass, or union / "
    "discriminated union of typed models."
)


type _PydanticBundle = tuple[type[BaseModel], type[RootModel[object]], type[TypeAdapter[object]]]

_PYDANTIC_JSONB_REQUIRED_MSG = (
    "pg.jsonb() with BaseModel or union types requires pydantic: pip install 'pgdorm[pydantic]'"
)


def _load_pydantic() -> _PydanticBundle | None:
    try:
        from pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
            BaseModel as PydanticBaseModel,
        )
        from pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
            RootModel as PydanticRootModel,
        )
        from pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
            TypeAdapter as PydanticTypeAdapter,
        )
    except ModuleNotFoundError:
        return None
    return PydanticBaseModel, PydanticRootModel, PydanticTypeAdapter


class _JsonbTypeAdapter:
    """Pydantic TypeAdapter-backed bind, hydration, and construction validator for `pg.jsonb()`."""

    __slots__ = ("_adapter", "py_type")

    def __init__(self, py_type: TypeFormLike, adapter: TypeAdapter[object]) -> None:
        self.py_type = py_type
        self._adapter = adapter

    def validate_value(self, value: object) -> object:
        return self._adapter.validate_python(value)

    def process_bind_param(self, value: object) -> PgValue:
        validated = self._adapter.validate_python(value)
        # typing-boundary: Pydantic dump_python(mode='json') returns JSON-safe PgValue tree
        return self._adapter.dump_python(validated, mode="json")

    def process_result_value(self, value: object) -> object:
        if isinstance(value, (str, bytes, bytearray)):
            return self._adapter.validate_json(value)
        return self._adapter.validate_python(value)


def _is_valid_jsonb_leaf(
    tp: object,
    *,
    base_model_cls: type[BaseModel],
    root_model_cls: type[RootModel[object]],
) -> bool:
    unwrapped = _unwrap_hint(tp)
    if not isinstance(unwrapped, type):
        return False
    if issubclass(unwrapped, base_model_cls):
        return unwrapped is not base_model_cls and not issubclass(unwrapped, root_model_cls)
    return is_dataclass(unwrapped)


def _merge_union_arms(arms: Sequence[TypeFormLike]) -> TypeFormLike:
    # typing-boundary: Python 3.15 Union.__class_getitem__ builds a runtime UnionType from tuple
    return Union.__class_getitem__(tuple(arms))  # ty: ignore[missing-attribute]


def _unwrap_jsonb_annotation(
    annotation: TypeFormLike, *, col_origin: TypeFormLike
) -> tuple[TypeFormLike, TypeFormLike, bool]:
    tp = _unwrap_type_alias(annotation)
    if get_origin(tp) is col_origin:
        tp = _unwrap_type_alias(get_args(tp)[0])
    nullable = False
    if get_origin(tp) in (Union, UnionType):
        arms = [_unwrap_type_alias(a) for a in get_args(tp)]
        nullable = type(None) in arms
        non_none = [a for a in arms if a is not type(None)]
        tp = non_none[0] if len(non_none) == 1 else _merge_union_arms(non_none)
    inner = get_args(tp)[0] if get_origin(tp) is Annotated else tp
    return tp, _unwrap_type_alias(inner), nullable


def _extract_jsonb_target(
    annotation: TypeFormLike,
    *,
    col_origin: TypeFormLike,
    base_model_cls: type[BaseModel],
    root_model_cls: type[RootModel[object]],
) -> tuple[TypeFormLike, bool]:
    tp, inner, nullable = _unwrap_jsonb_annotation(annotation, col_origin=col_origin)
    if get_origin(inner) in (Union, UnionType):
        members = [a for a in get_args(inner) if a is not type(None)]
        if not members or not all(
            _is_valid_jsonb_leaf(m, base_model_cls=base_model_cls, root_model_cls=root_model_cls)
            for m in members
        ):
            raise SchemaLintError(_JSONB_TYPED_ONLY_MSG)
        return tp, nullable
    if not _is_valid_jsonb_leaf(
        inner, base_model_cls=base_model_cls, root_model_cls=root_model_cls
    ):
        raise SchemaLintError(_JSONB_TYPED_ONLY_MSG)
    return tp, nullable


def resolve_jsonb_type(
    annotation: TypeFormLike,
    *,
    col_origin: TypeFormLike,
    _pydantic_loader: Callable[[], _PydanticBundle | None] = _load_pydantic,
) -> ResolvedColType:
    """Resolve and validate a typed `pg.jsonb()` column annotation."""
    bundle = _pydantic_loader()
    if bundle is None:
        _, inner, nullable = _unwrap_jsonb_annotation(annotation, col_origin=col_origin)
        if isinstance(inner, type) and is_dataclass(inner):
            return ResolvedColType(
                pg_type="jsonb",
                nullable=nullable,
                py_type=inner,
                type_decorator=_DataclassJsonbAdapter(inner),
            )
        raise ImportError(_PYDANTIC_JSONB_REQUIRED_MSG)
    base_model_cls, root_model_cls, adapter_cls = bundle
    py_type, nullable = _extract_jsonb_target(
        annotation,
        col_origin=col_origin,
        base_model_cls=base_model_cls,
        root_model_cls=root_model_cls,
    )
    adapter = adapter_cls(py_type)
    return ResolvedColType(
        pg_type="jsonb",
        nullable=nullable,
        py_type=py_type,
        type_decorator=_JsonbTypeAdapter(py_type, adapter),
    )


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

RANGE_PG_TYPE_NAMES: frozenset[str] = frozenset(_RANGE_PG_TYPES.values())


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
        if any(
            isinstance(m, (TypeDecorator, CustomType))
            or (isinstance(m, _PgTypeHint) and m.pg_type == "tid")
            for m in metadata
        )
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
    elif origin in (dict, Mapping, frozendict) or annotation in (dict, Mapping, frozendict):
        raise SchemaLintError(_JSON_FORBIDDEN_MSG)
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


type _IntFrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]
type FrameBound = FrameBoundKind | tuple[int | timedelta | Decimal | float, FrameOffsetDir]


def _validate_range_frame_offset(offset: object) -> None:
    match offset:
        case timedelta():
            if offset < timedelta(0):
                raise QueryBuildError(
                    f"Window frame timedelta offset must be non-negative, got {offset!r}"
                )
        case Decimal():
            if not offset.is_finite() or offset < 0:
                raise QueryBuildError(
                    f"Window frame Decimal offset must be finite and non-negative, got {offset!r}"
                )
        case float():
            if not math.isfinite(offset) or offset < 0:
                raise QueryBuildError(
                    f"Window frame float offset must be finite and non-negative, got {offset!r}"
                )
        case _:
            raise QueryBuildError(
                "Window frame offset must be a non-negative integer, timedelta, Decimal, or float, "
                f"got {offset!r}"
            )


def _validate_frame_bound(bound: FrameBound, *, units: FrameUnits) -> None:
    if isinstance(bound, tuple):
        if len(bound) != 2:
            raise QueryBuildError(
                f"Window frame offset bound must be a 2-tuple of (offset, direction), got {bound!r}"
            )
        offset, direction = bound
        _require_enum(direction, FrameOffsetDir, param="direction")
        if is_plain_int(offset):
            if offset < 0:
                raise QueryBuildError(
                    f"Window frame offset must be a non-negative integer, got {offset!r}"
                )
            return
        _validate_range_frame_offset(offset)
        if units is not FrameUnits.RANGE:
            raise QueryBuildError(
                f"Window frame offset of type {type(offset).__name__} requires FrameUnits.RANGE, "
                f"got {units!r}"
            )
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
        _validate_frame_bound(self.start, units=self.units)
        if self.end is not None:
            _validate_frame_bound(self.end, units=self.units)


def rows_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.ROWS, start=start, end=end)


def range_between(start: FrameBound, end: FrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.RANGE, start=start, end=end)


def groups_between(start: _IntFrameBound, end: _IntFrameBound | None = None) -> WindowFrame:
    return WindowFrame(units=FrameUnits.GROUPS, start=start, end=end)
