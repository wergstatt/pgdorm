"""Column type modifiers, typed JSONB resolution, and Python-to-PostgreSQL type mapping."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, is_dataclass, replace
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
    Protocol,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
    runtime_checkable,
)
from uuid import UUID

lazy from pydantic import BaseModel, RootModel, TypeAdapter

from pgdorm.model._expr._jsonb_dc import _DataclassJsonbAdapter, _unwrap_hint
from pgdorm.model._expr._types_custom import (
    _JSON_FORBIDDEN_MSG,
    Extension,
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TypeFormLike,
    _PgTypeHint,
    _reject_json_pg_type,
    _require_opt_extension,
    is_plain_int,
    validate_pg_type_name,
    validate_qual_ident,
)


@runtime_checkable
class _TypeModifier(Protocol):
    def apply_pg_type(self, inner: ResolvedColType) -> ResolvedColType: ...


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
