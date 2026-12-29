"""Shared dataclass-driven JSON dumping and lazy Pydantic `TypeAdapter` snapshot loading."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields
from enum import StrEnum
from functools import cache
from operator import attrgetter
from typing import Self

from pydantic import BeforeValidator, TypeAdapter, ValidationError

from pgdorm.migrate._catalog._errors import MigrationError
from pgdorm.migrate.enums import IndexMethod, IndexOrder
from pgdorm.model import JsonValue

_BUILTIN_INDEX_METHODS: dict[str, IndexMethod] = {m.value: m for m in IndexMethod}

_ORDER_PARSE_MAP: dict[str, IndexOrder] = {
    "": IndexOrder.ASC,
    "ASC": IndexOrder.ASC,
    "DESC": IndexOrder.DESC,
    "ASC NULLS FIRST": IndexOrder.ASC_NULLS_FIRST,
    "DESC NULLS LAST": IndexOrder.DESC_NULLS_LAST,
}


@dataclass(frozen=True, kw_only=True, slots=True)
class _SnapshotBase:
    """Shared `to_dict()` / `from_dict()` implementation for frozen snapshot dataclasses."""

    def to_dict(self) -> dict[str, JsonValue]:
        return dump_snapshot(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> Self:
        return load_snapshot(cls, data)


@cache
def _field_specs(
    cls: type[_SnapshotBase],
) -> tuple[tuple[str, Callable[[object], object], bool, object], ...]:
    return tuple(
        (f.name, attrgetter(f.name), bool(f.metadata.get("omit_default")), f.default)
        for f in fields(cls)
    )


@cache
def _adapter_for[T](cls: type[T]) -> TypeAdapter[T]:
    return TypeAdapter(cls)


def to_json_value(val: object) -> JsonValue:
    """Convert snapshot values to plain JSON-serializable Python types."""
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, StrEnum):
        return str(val.value)
    if isinstance(val, str):
        return val
    if isinstance(val, (tuple, list)):
        return [to_json_value(item) for item in val]
    if isinstance(val, Mapping):
        return {str(k): to_json_value(v) for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))}
    if isinstance(val, _SnapshotBase):
        return val.to_dict()
    raise TypeError(f"Unsupported value in migration JSON data: {type(val).__name__}")


def dump_snapshot(obj: _SnapshotBase) -> dict[str, JsonValue]:
    """Dump a snapshot dataclass to a JSON-ready dict, omitting metadata-marked default fields."""
    entries: list[tuple[str, JsonValue]] = []
    for name, getter, omit_default, default in _field_specs(type(obj)):
        val = getter(obj)
        if omit_default and val == default:
            continue
        entries.append((name, to_json_value(val)))
    return dict(entries)


def _format_validation_error(cls_name: str, exc: ValidationError) -> str:
    first = exc.errors()[0]
    loc = ".".join(str(part) for part in first.get("loc", ()))
    path = f"{cls_name}.{loc}" if loc else cls_name
    return f"Invalid {path}: {first.get('msg', '')}"


def load_snapshot[T](cls: type[T], data: Mapping[str, JsonValue]) -> T:
    """Validate and deserialize a snapshot dataclass via a lazily cached Pydantic `TypeAdapter`."""
    payload: object = dict(data) if isinstance(data, Mapping) and type(data) is not dict else data
    try:
        return _adapter_for(cls).validate_python(payload)
    except ValidationError as exc:
        raise MigrationError(_format_validation_error(cls.__name__, exc)) from exc


def coerce_index_using(raw: object) -> IndexMethod | str:
    """Normalize an index access method, raising `TypeError` on invalid direct inputs."""
    if isinstance(raw, IndexMethod):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise TypeError("using must be an IndexMethod or non-empty str")
    low = raw.strip().lower()
    return _BUILTIN_INDEX_METHODS.get(low, low)


def validate_index_using(raw: object) -> IndexMethod | str:
    """Pydantic `BeforeValidator` wrapper around `coerce_index_using`."""
    try:
        return coerce_index_using(raw)
    except TypeError as exc:
        raise ValueError(str(exc)) from exc


def validate_index_order(raw: object) -> IndexOrder:
    """Parse an `IndexOrder` value (case-insensitive, allowing empty string for `ASC`)."""
    if isinstance(raw, IndexOrder):
        return raw
    if isinstance(raw, str):
        norm = " ".join(raw.strip().upper().split())
        if norm in _ORDER_PARSE_MAP:
            return _ORDER_PARSE_MAP[norm]
    raise ValueError(f"Invalid IndexOrder value: {raw!r}")


def enum_validator[E: StrEnum](enum_cls: type[E], *, upper: bool = False) -> BeforeValidator:
    """Build a case-folding `BeforeValidator` for a `StrEnum` snapshot field."""

    def _coerce(raw: object) -> E:
        if isinstance(raw, enum_cls):
            return raw
        if isinstance(raw, str):
            norm = raw.strip().upper() if upper else raw.strip().lower()
            return enum_cls(norm)
        raise ValueError(f"Expected {enum_cls.__name__} or str, got {type(raw).__name__}")

    return BeforeValidator(_coerce)


def validate_policy_entry(raw: object) -> object:
    """Accept legacy plain-string policy names alongside full policy mappings."""
    if isinstance(raw, str):
        return {"name": raw}
    if isinstance(raw, (_SnapshotBase, Mapping)):
        return raw
    raise ValueError("Expected mapping or string in 'policies'")
