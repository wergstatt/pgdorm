from collections.abc import Mapping, Sequence
from dataclasses import Field, fields, is_dataclass
from typing import ClassVar, Protocol

from pgdorm.model import JsonObject, JsonValue

_SPARSE_DEFAULTS = (
    "column_orders",
    "view_dependencies",
    "deferrable",
    "initially_deferred",
    "server_managed",
    "nulls_not_distinct",
    "comment",
    "unlogged",
    "opclass",
    "exprs",
    "schema_comment",
)


class _DataclassProto(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


# typing-boundary: stdlib dataclasses.is_dataclass/fields accepts arbitrary dataclass instances
def to_json_data(obj: object) -> JsonValue:
    if is_dataclass(obj) and not isinstance(obj, type):
        return dataclass_to_json_dict(obj)
    if isinstance(obj, Mapping):
        return {str(k): to_json_data(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (tuple, list)):
        return [to_json_data(item) for item in obj]
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    raise TypeError(f"Unsupported value in migration JSON data: {type(obj).__name__}")


def dataclass_to_json_dict(obj: _DataclassProto) -> JsonObject:
    return {
        f.name: to_json_data(getattr(obj, f.name))
        for f in fields(obj)
        if not (f.name in _SPARSE_DEFAULTS and not getattr(obj, f.name))
        and not (f.name == "using" and getattr(obj, f.name) == "btree")
        and not (f.name == "enforced" and f.default is True and getattr(obj, f.name) is True)
    }


def opt_str(val: JsonValue) -> str | None:
    return None if val is None else str(val)


def str_tuple(val: JsonValue) -> tuple[str, ...]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
        return tuple(str(x) for x in val)
    raise TypeError(f"Expected sequence of strings, got {type(val).__name__}")


def as_mapping(val: JsonValue, field_name: str) -> Mapping[str, JsonValue]:
    if isinstance(val, Mapping):
        return val
    raise TypeError(f"Expected mapping for {field_name!r}, got {type(val).__name__}")


def as_mapping_seq(val: JsonValue, field_name: str) -> tuple[Mapping[str, JsonValue], ...]:
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise TypeError(f"Expected sequence for {field_name!r}, got {type(val).__name__}")
    return tuple(as_mapping(item, field_name) for item in val)


def as_str_pairs(val: JsonValue, field_name: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise TypeError(f"Expected sequence for {field_name!r}, got {type(val).__name__}")
    pairs: list[tuple[str, str]] = []
    for item in val:
        if not isinstance(item, Sequence) or isinstance(item, (str, bytes)) or len(item) != 2:
            raise TypeError(f"Expected 2-item pair in {field_name!r}, got {item!r}")
        pairs.append((str(item[0]), str(item[1])))
    return tuple(pairs)
