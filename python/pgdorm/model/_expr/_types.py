"""Python type-annotation -> PostgreSQL type resolution and scalar type inference."""

import types
from collections.abc import Mapping
from dataclasses import dataclass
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
from typing import Annotated, ForwardRef, NewType, TypeAliasType, Union, get_args, get_origin
from uuid import UUID

from pgdorm._compat import frozendict
from pgdorm.enums import PgInfinity
from pgdorm.model._expr._errors import SchemaLintError
from pgdorm.model._expr._geom import _BOX_CODEC, _POINT_CODEC, Box, Point, geom_array_decorator
from pgdorm.model._expr._pg_markers import (
    Collate,
    CustomType,
    Extension,
    Interval,
    MaxLen,
    Numeric,
    Range,
    _PgMarker,
)
from pgdorm.model._expr._pg_values import PgType, is_forbidden_json_pg_type
from pgdorm.model._expr._setting import TypeDecorator, _ArrayDecorator
from pgdorm.model._expr._table_meta import try_table_meta

_SCALAR_TYPE_MAP: dict[object, str] = {
    bool: "bool",
    int: "int8",
    float: "float8",
    str: "text",
    bytes: "bytea",
    Decimal: "numeric",
    UUID: "uuid",
    date: "date",
    datetime: "timestamptz",
    time: "time",
    timedelta: "interval",
    Interval: "interval",
    IPv4Address: "inet",
    IPv6Address: "inet",
    IPv4Interface: "inet",
    IPv6Interface: "inet",
    IPv4Network: "cidr",
    IPv6Network: "cidr",
}

_RUNTIME_SCALAR_MAP: tuple[tuple[type[object] | tuple[type[object], ...], str], ...] = (
    (bool, "bool"),
    (IntEnum, "int4"),
    (int, "int8"),
    (float, "float8"),
    (Decimal, "numeric"),
    (str, "text"),
    (bytes, "bytea"),
    (UUID, "uuid"),
    (datetime, "timestamptz"),
    (date, "date"),
    (time, "time"),
    ((timedelta, Interval), "interval"),
    ((IPv4Address, IPv6Address, IPv4Interface, IPv6Interface), "inet"),
    ((IPv4Network, IPv6Network), "cidr"),
    (Point, "custom:point"),
    (Box, "custom:box"),
)

_RANGE_ELEM_TO_PG: dict[str, str] = {
    "int4": "int4range",
    "int8": "int8range",
    "numeric": "numrange",
    "timestamp": "tsrange",
    "timestamptz": "tstzrange",
    "date": "daterange",
}
_RANGE_PG_TO_ELEM: dict[str, str] = {v: k for k, v in _RANGE_ELEM_TO_PG.items()}
_MULTIRANGE_PG_TO_ELEM: dict[str, str] = {
    f"{v.removesuffix('range')}multirange": k for k, v in _RANGE_ELEM_TO_PG.items()
}
_ANY_RANGE_PG_TO_ELEM: dict[str, str] = {**_RANGE_PG_TO_ELEM, **_MULTIRANGE_PG_TO_ELEM}
_TEMPORAL_INFINITY_TYPES = frozenset({"date", "timestamp", "timestamptz"})
_UNTYPED_JSON_ORIGINS = (dict, Mapping, frozendict)


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class ResolvedType:
    """Resolved PostgreSQL column metadata extracted from a Python type annotation."""

    pg_type: str
    py_type: object
    nullable: bool = False
    allows_infinity: bool = False
    max_length: int | None = None
    array_dims: int = 0
    enum_type: type[Enum] | None = None
    type_decorator: TypeDecorator[object, object] | None = None
    collation: str | None = None
    extension: Extension | None = None


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, match_args=False)
class _MetaKnobs:
    marker: _PgMarker | None = None
    max_len: MaxLen | None = None
    numeric: Numeric | None = None
    custom: CustomType | None = None
    collate: Collate | None = None
    decorator: TypeDecorator[object, object] | None = None


def is_range_pg_type(pg_type: str) -> bool:
    return pg_type.removeprefix("custom:") in _ANY_RANGE_PG_TO_ELEM


def range_element_pg_type(pg_type: str) -> str | None:
    return _ANY_RANGE_PG_TO_ELEM.get(pg_type.removeprefix("custom:"))


def unwrap_type_aliases(ann: object) -> object:
    while isinstance(ann, TypeAliasType):
        ann = ann.__value__
    return ann


def _strip_annotated(ann: object) -> tuple[object, list[object]]:
    metas: list[object] = []
    cur = unwrap_type_aliases(ann)
    while get_origin(cur) is Annotated:
        args = get_args(cur)
        metas.extend(args[1:])
        cur = unwrap_type_aliases(args[0])
    return cur, metas


def _unwrap_newtype(tp: object) -> object:
    while isinstance(tp, NewType):
        tp = tp.__supertype__
    return tp


_INET_MEMBERS = frozenset({IPv4Address, IPv6Address, IPv4Interface, IPv6Interface})
_CIDR_MEMBERS = frozenset({IPv4Network, IPv6Network})


def _inet_or_cidr_union_pg_type(tp: object) -> str | None:
    if get_origin(tp) not in (Union, types.UnionType):
        return None
    s = {a for a in get_args(tp) if a is not type(None) and a is not PgInfinity}
    if not s:
        return None
    return "inet" if s <= _INET_MEMBERS else ("cidr" if s <= _CIDR_MEMBERS else None)


def _strip_optional_and_infinity(ann: object) -> tuple[object, bool, bool]:
    origin = get_origin(ann)
    if origin is not Union and origin is not types.UnionType:
        return ann, False, False
    args = get_args(ann)
    nullable = any(a is type(None) for a in args)
    allows_inf = any(a is PgInfinity for a in args)
    rest = [a for a in args if a is not type(None) and a is not PgInfinity]
    if len(rest) == 1:
        return rest[0], nullable, allows_inf
    if _inet_or_cidr_union_pg_type(ann) is not None:
        return ann, nullable, allows_inf
    if allows_inf:
        raise TypeError(
            f"PgInfinity union requires a single temporal type (date/datetime), got {ann!r}"
        )
    raise TypeError(f"Unsupported union type in column annotation: {ann!r}")


def _flatten_meta_items(metas: list[object]) -> list[object]:
    flat: list[object] = []
    for m in metas:
        unwrapped = unwrap_type_aliases(m)
        if get_origin(unwrapped) is Annotated:
            _, inner = _strip_annotated(unwrapped)
            flat.extend(inner)
        else:
            flat.append(m)
    return flat


def _extract_meta_knobs(metas: list[object]) -> _MetaKnobs:
    marker: _PgMarker | None = None
    max_len: MaxLen | None = None
    numeric: Numeric | None = None
    custom: CustomType | None = None
    collate: Collate | None = None
    decorator: TypeDecorator[object, object] | None = None
    for m in _flatten_meta_items(metas):
        match m:
            case _PgMarker():
                marker = m
            case MaxLen():
                max_len = m
            case Numeric():
                numeric = m
            case CustomType():
                custom = m
            case Collate():
                collate = m
            case TypeDecorator():
                decorator = m
    return _MetaKnobs(
        marker=marker,
        max_len=max_len,
        numeric=numeric,
        custom=custom,
        collate=collate,
        decorator=decorator,
    )


def _resolve_enum_pg_type(enum_cls: type[Enum]) -> str:
    meta = try_table_meta(enum_cls)
    if meta is not None and meta.is_type_table:
        return "int4"
    members = list(enum_cls)
    if not members:
        raise SchemaLintError(f"Enum {enum_cls.__name__} must define at least one member.")
    sample = members[0].value
    if isinstance(sample, str):
        raise SchemaLintError(
            f"Enum {enum_cls.__name__} uses string values; use a pg.TypeTable "
            "or Annotated[MyEnum, pgd.types.CustomType('...')] instead."
        )
    if isinstance(sample, int) and not isinstance(sample, bool):
        return "int4"
    if isinstance(sample, UUID):
        return "uuid"
    raise TypeError(f"Unsupported Enum value type {type(sample).__name__} on {enum_cls.__name__}")


def _resolve_range_type(
    elem_ann: object,
    *,
    col_origin: object,
    nullable: bool,
    collation: str | None,
    raw_range: object = Range,
) -> ResolvedType:
    inner = resolve_pg_type(elem_ann, col_origin=col_origin)
    pg_range = _RANGE_ELEM_TO_PG.get(inner.pg_type)
    if pg_range is None:
        raise TypeError(f"Unsupported PostgreSQL Range element type: {elem_ann!r}")
    return ResolvedType(pg_type=pg_range, py_type=raw_range, nullable=nullable, collation=collation)


def _resolve_array_type(
    elem_ann: object,
    *,
    col_origin: object,
    nullable: bool,
    collation: str | None,
    raw_list: object = list,
) -> ResolvedType:
    inner = resolve_pg_type(elem_ann, col_origin=col_origin)
    arr_dec: TypeDecorator[object, object] | None = None
    if inner.type_decorator is not None:
        arr_dec = geom_array_decorator(
            inner.type_decorator, array_dims=inner.array_dims
        ) or _ArrayDecorator(inner.type_decorator)
    return ResolvedType(
        pg_type=f"{inner.pg_type}[]",
        py_type=raw_list,
        nullable=nullable,
        max_length=inner.max_length,
        array_dims=inner.array_dims + 1,
        enum_type=inner.enum_type,
        type_decorator=arr_dec,
        collation=collation or inner.collation,
        extension=inner.extension,
    )


def _apply_modifiers(
    pg_type: str, base: object, max_len: MaxLen | None, numeric: Numeric | None
) -> tuple[str, int | None]:
    max_length: int | None = None
    if max_len is not None:
        if pg_type != "text":
            raise SchemaLintError(
                f"MaxLen({max_len.length}) only applies to str/text columns, got {base!r}"
            )
        pg_type = f"varchar({max_len.length})"
        max_length = max_len.length
    if numeric is not None:
        if pg_type != "numeric":
            raise SchemaLintError(
                f"Numeric({numeric.precision}) only applies to Decimal columns, got {base!r}"
            )
        sc = f",{numeric.scale}" if numeric.scale is not None else ""
        pg_type = f"numeric({numeric.precision}{sc})"
    return pg_type, max_length


def _resolve_decorator_impl(knobs: _MetaKnobs) -> str:
    assert knobs.decorator is not None
    impl = knobs.decorator.impl
    if is_forbidden_json_pg_type(impl):
        raise SchemaLintError(
            "JSON/JSONB table columns are forbidden in TypeDecorator; "
            "use typed `Col[MyModel] = pg.jsonb()` or normalized child tables."
        )
    ext = knobs.custom.extension if knobs.custom is not None else None
    if ext is not None and ext.schema not in (None, "public") and "." not in impl.split("(", 1)[0]:
        impl = f"{ext.schema}.{impl}"
    try:
        PgType.parse(impl)
    except (TypeError, ValueError) as exc:
        raise SchemaLintError(
            f"Invalid TypeDecorator.impl PostgreSQL type {impl!r}: {exc}"
        ) from exc
    return impl


_PYDANTIC_DT_TYPES: dict[str, str] = {
    "AwareDatetime": "timestamptz",
    "NaiveDatetime": "timestamp",
}


def _lookup_scalar_pg_type(base: object) -> str | None:
    if not isinstance(base, type):
        return None
    if base in _SCALAR_TYPE_MAP:
        return _SCALAR_TYPE_MAP[base]
    if base.__module__ == "pydantic.types":
        return _PYDANTIC_DT_TYPES.get(base.__name__)
    return None


def _reject_str_annotation(val: object) -> None:
    if isinstance(val, (str, ForwardRef)):
        raise TypeError(
            f"Stringified type annotation {val!r} is not supported; "
            "remove `from __future__ import annotations` (Python 3.14+ evaluates annotations "
            "lazily via PEP 649 without stringifying them)."
        )



def _pick_scalar_pg_type(
    base: object, ann: object, enum_cls: type[Enum] | None, knobs: _MetaKnobs
) -> str:
    _reject_str_annotation(base)
    if knobs.decorator is not None:
        return _resolve_decorator_impl(knobs)
    if knobs.custom is not None:
        return f"custom:{knobs.custom.pg_type}"
    if knobs.marker is not None:
        return knobs.marker.pg_type
    if enum_cls is not None:
        return _resolve_enum_pg_type(enum_cls)
    if (pg_t := _lookup_scalar_pg_type(base) or _inet_or_cidr_union_pg_type(base)) is not None:
        return pg_t
    raise TypeError(f"Unsupported Python type in pgdorm annotation: {ann!r}")


def _resolve_scalar_type(
    *,
    base: object,
    ann: object,
    nullable: bool,
    allows_inf: bool,
    knobs: _MetaKnobs,
) -> ResolvedType:
    collation = knobs.collate.name if knobs.collate is not None else None
    if base is Point or base is Box:
        codec = _POINT_CODEC if base is Point else _BOX_CODEC
        pg_t = "custom:point" if base is Point else "custom:box"
        return ResolvedType(
            pg_type=pg_t, py_type=base, nullable=nullable, type_decorator=codec, collation=collation
        )
    enum_cls = base if isinstance(base, type) and issubclass(base, Enum) else None
    pg_type = _pick_scalar_pg_type(base, ann, enum_cls, knobs)
    pg_type, max_length = _apply_modifiers(pg_type, base, knobs.max_len, knobs.numeric)
    if allows_inf and pg_type not in _TEMPORAL_INFINITY_TYPES:
        raise TypeError(f"PgInfinity is only supported with date/datetime columns, got {pg_type!r}")
    ext = knobs.custom.extension if knobs.custom is not None else None
    return ResolvedType(
        pg_type=pg_type,
        py_type=base,
        nullable=nullable,
        allows_infinity=allows_inf,
        max_length=max_length,
        enum_type=enum_cls,
        type_decorator=knobs.decorator,
        collation=collation,
        extension=ext,
    )


def _resolve_container_pg_type(
    origin: object,
    base: object,
    *,
    col_origin: object,
    nullable: bool,
    allows_inf: bool,
    collation: str | None,
) -> ResolvedType | None:
    if origin is list:
        res = _resolve_array_type(
            get_args(base)[0],
            col_origin=col_origin,
            nullable=nullable,
            collation=collation,
            raw_list=base,
        )
    elif origin is Range:
        res = _resolve_range_type(
            get_args(base)[0],
            col_origin=col_origin,
            nullable=nullable,
            collation=collation,
            raw_range=base,
        )
    else:
        return None
    if allows_inf:
        raise TypeError(
            f"PgInfinity is only supported with date/datetime columns, got {res.pg_type!r}"
        )
    return res


def resolve_pg_type(ann: object, *, col_origin: object = None) -> ResolvedType:
    """Resolve a Python column or parameter annotation into a `ResolvedType`."""
    raw = unwrap_type_aliases(ann)
    outer_metas: list[object] = []
    if get_origin(raw) is Annotated:
        raw, outer_metas = _strip_annotated(raw)
    if col_origin is not None and get_origin(raw) is col_origin:
        raw = unwrap_type_aliases(get_args(raw)[0])
    inner, nullable, allows_inf = _strip_optional_and_infinity(raw)
    base, inner_metas = _strip_annotated(inner)
    base, nullable2, allows_inf2 = _strip_optional_and_infinity(base)
    base, inner_metas2 = _strip_annotated(base)
    knobs = _extract_meta_knobs([*inner_metas2, *inner_metas, *outer_metas])
    collation = knobs.collate.name if knobs.collate is not None else None
    base = _unwrap_newtype(base)
    origin = get_origin(base)
    if base in _UNTYPED_JSON_ORIGINS or origin in _UNTYPED_JSON_ORIGINS:
        raise SchemaLintError(
            "Untyped JSON/JSONB table columns are forbidden: "
            "use typed `Col[MyModel] = pg.jsonb()` or normalized child tables."
        )
    eff_nullable = nullable or nullable2
    eff_allows_inf = allows_inf or allows_inf2
    if knobs.custom is None and knobs.decorator is None:
        container = _resolve_container_pg_type(
            origin,
            base,
            col_origin=col_origin,
            nullable=eff_nullable,
            allows_inf=eff_allows_inf,
            collation=collation,
        )
        if container is not None:
            return container
    return _resolve_scalar_type(
        base=base,
        ann=ann,
        nullable=eff_nullable,
        allows_inf=eff_allows_inf,
        knobs=knobs,
    )


def infer_scalar_pg_type(value: object) -> str | None:
    """Infer a canonical PostgreSQL type string for a runtime Python literal value."""
    if value is None:
        return None
    for py_types, pg_t in _RUNTIME_SCALAR_MAP:
        if isinstance(value, py_types):
            return pg_t
    if isinstance(value, Enum):
        return infer_scalar_pg_type(value.value)
    return None
