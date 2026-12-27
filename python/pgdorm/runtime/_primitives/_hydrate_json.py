"""Client-side UTF-8 JSON row serialization over psycopg-decoded rows via `pydantic_core`."""

import dataclasses
import json
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from uuid import UUID

from pydantic import BaseModel, ConfigDict, TypeAdapter
from pydantic_core import SchemaSerializer, core_schema

from pgdorm.model import Box, ColBase, Point, Range, TableInfo
from pgdorm.query._internal import FlatIntoTarget, NestedIntoTarget, is_pydantic_row_model
from pgdorm.runtime._primitives._codecs_oids import OID_BYTEA, OID_BYTEA_ARRAY
from pgdorm.runtime._primitives._wire_types import ColumnDesc

_BYTEA_OIDS = frozenset({OID_BYTEA, OID_BYTEA_ARRAY})

_STR_JSON_TYPES = (
    Decimal,
    UUID,
    IPv4Address,
    IPv6Address,
    IPv4Interface,
    IPv6Interface,
    IPv4Network,
    IPv6Network,
    Point,
    Box,
)

_ANY_JSON_SERIALIZER = SchemaSerializer(
    core_schema.any_schema(),
    config=core_schema.CoreConfig(ser_json_timedelta="float"),
)


def _json_encode_default(obj: object) -> object:
    if isinstance(obj, _STR_JSON_TYPES):
        return str(obj)
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, timedelta):
        return obj.total_seconds()
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, bytes):
        return "\\x" + obj.hex()
    return _json_encode_structured(obj)


def _table_to_json_dict(obj: object, cols: Mapping[str, ColBase]) -> dict[str, object]:
    out: dict[str, object] = {}
    for name, col in cols.items():
        val = getattr(obj, name)
        if col.secret and val is not None:
            val = "<redacted>"
        out[name] = val
    return out


def _format_range_bound_json(bound: object) -> str:
    if bound is None:
        return ""
    if isinstance(bound, (datetime, date, time)):
        return bound.isoformat()
    return str(bound)


def _format_range_json(val: Range[object]) -> str:
    if val.empty:
        return "empty"
    lo = "[" if val.lower_inc else "("
    hi = "]" if val.upper_inc else ")"
    return f"{lo}{_format_range_bound_json(val.lower)},{_format_range_bound_json(val.upper)}{hi}"


def _json_encode_structured(obj: object) -> object:
    if isinstance(obj, Range):
        return _format_range_json(obj)
    meta = TableInfo.try_of(type(obj))
    if meta is not None and meta.columns:
        return _table_to_json_dict(obj, meta.columns)
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    raise TypeError(f"Cannot serialize {type(obj).__name__} to JSON")


def _row_to_json_obj(row: object, col_names: tuple[str, ...]) -> object:
    if isinstance(row, dict):
        return row
    meta = TableInfo.try_of(type(row))
    if meta is not None and meta.columns:
        return _table_to_json_dict(row, meta.columns)
    if dataclasses.is_dataclass(row) and not isinstance(row, type):
        return {f.name: getattr(row, f.name) for f in dataclasses.fields(row)}
    if isinstance(row, BaseModel):
        return row.model_dump(mode="json")
    if isinstance(row, tuple) and len(row) == len(col_names):
        return dict(zip(col_names, row, strict=True))
    return row


def _extract_dto_model_cls(target: object) -> type[object] | None:
    if isinstance(target, FlatIntoTarget):
        cls: object = target.__pg_into_plan__[0]
    elif isinstance(target, NestedIntoTarget):
        cls = target.__pg_nested_plan__[0]
    else:
        cls = target
    if isinstance(cls, type) and (is_pydantic_row_model(cls) or dataclasses.is_dataclass(cls)):
        return cls
    return None


@lru_cache(maxsize=512)
def _get_dto_json_serializer(model_cls: type[object], *, single: bool) -> Callable[[object], bytes]:
    cfg = None if is_pydantic_row_model(model_cls) else ConfigDict(ser_json_timedelta="float")
    # typing-boundary: dynamic user DTO type serialized via Pydantic TypeAdapter
    adapter: TypeAdapter[object] = TypeAdapter(
        model_cls if single else list[model_cls],  # ty: ignore[invalid-type-form]
        config=cfg,
    )
    return adapter.dump_json


def _is_plain_table_target(target: object) -> bool:
    if not isinstance(target, type):
        return False
    meta = TableInfo.try_of(target)
    return (
        meta is not None and not meta.is_type_table and not target.__dict__.get("__pg_variants__")
    )


def _table_json_cell_fn(col_obj: ColBase[object] | None) -> Callable[[object], object] | None:
    if col_obj is None:
        return None
    if col_obj.secret:
        return lambda _v: "<redacted>"
    td = col_obj.type_decorator
    proc = td.process_result_value if td is not None else None
    enum_cls = col_obj.enum_type
    if proc is None and enum_cls is None:
        return None

    def _transform(val: object) -> object:
        if proc is not None:
            val = proc(val)
        if enum_cls is not None and not isinstance(val, enum_cls):
            val = enum_cls(val)
        return val

    return _transform


def _decoded_table_rows_to_dicts(
    table_cls: type[object],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[dict[str, object]]:
    meta = TableInfo.try_of(table_cls)
    pg_cols: Mapping[str, ColBase[object]] = meta.columns if meta is not None else {}
    names = tuple(c.name for c in columns)
    transforms = tuple(_table_json_cell_fn(pg_cols.get(cn)) for cn in names)
    if not any(transforms):
        return [dict(zip(names, r, strict=True)) for r in rows]
    return [
        {
            cn: (fn(v) if (fn is not None and v is not None) else v)
            for cn, v, fn in zip(names, r, transforms, strict=True)
        }
        for r in rows
    ]


def _encode_payload(
    payload: object,
    *,
    has_bytea: bool = False,
) -> bytes:
    if not has_bytea:
        return _ANY_JSON_SERIALIZER.to_json(payload, fallback=_json_encode_default)
    return json.dumps(
        payload,
        default=_json_encode_default,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _serialize_hydrated_items(
    hydrated: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object,
    single: bool,
    has_bytea: bool,
) -> bytes:
    if not has_bytea and (dto_cls := _extract_dto_model_cls(target)) is not None:
        ser = _get_dto_json_serializer(dto_cls, single=single)
        return ser(hydrated[0] if single else hydrated)
    col_names = tuple(c.name for c in columns)
    items = [_row_to_json_obj(r, col_names) for r in hydrated]
    return _encode_payload(items[0] if single else items, has_bytea=has_bytea)


def serialize_decoded_rows_to_json(
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object,
    single: bool,
    hydrate_decoded_fn: Callable[..., list[object]],
    shape_hash: int = 0,
) -> bytes:
    """Serialize already-decoded tuple rows into compact UTF-8 JSON bytes on the client."""
    _ = shape_hash
    has_bytea = any(c.type_oid in _BYTEA_OIDS for c in columns)
    if single and not rows:
        return b"null"
    if _is_plain_table_target(target):
        assert isinstance(target, type)
        dicts = _decoded_table_rows_to_dicts(target, rows, columns)
        return _encode_payload(dicts[0] if single else dicts, has_bytea=has_bytea)
    hydrated = hydrate_decoded_fn(rows, columns, target=target)
    return _serialize_hydrated_items(
        hydrated, columns, target=target, single=single, has_bytea=has_bytea
    )


def serialize_rows_to_json(
    rows: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object,
    single: bool,
    hydrate_fn: Callable[..., list[object]],
    shape_hash: int = 0,
) -> bytes:
    """Serialize decoded query rows into compact UTF-8 JSON bytes on the client."""
    _ = shape_hash
    has_bytea = any(c.type_oid in _BYTEA_OIDS for c in columns)
    if single and not rows:
        return b"null"
    if target is None and rows and isinstance(rows[0], dict):
        return _encode_payload(rows[0] if single else rows, has_bytea=has_bytea)
    if _is_plain_table_target(target) and rows and isinstance(rows[0], tuple):
        assert isinstance(target, type)
        tuple_rows: list[tuple[object, ...]] = rows  # ty: ignore[invalid-assignment] # typing-boundary: non-RowFactory cursor rows are decoded tuples
        dicts = _decoded_table_rows_to_dicts(target, tuple_rows, columns)
        return _encode_payload(dicts[0] if single else dicts, has_bytea=has_bytea)
    hydrated = hydrate_fn(rows, columns, target=target)
    return _serialize_hydrated_items(
        hydrated, columns, target=target, single=single, has_bytea=has_bytea
    )
