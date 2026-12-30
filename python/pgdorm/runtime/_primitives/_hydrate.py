"""Row hydration facade over `_row_program` and client-side UTF-8 JSON serialization."""

import dataclasses
import ipaddress
import json
import sys
import types
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from typing import Protocol, TypeIs, cast
from uuid import UUID

from pgdorm.model import Box, ColBase, Point, Range, TableInfo, build_type_adapter
from pgdorm.query._internal import (
    FlatIntoTarget,
    NestedIntoTarget,
    TuplePostTarget,
    is_pydantic_row_model,
)
from pgdorm.runtime._primitives._codecs_oids import OID_BYTEA, OID_BYTEA_ARRAY
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import find_slot_getter
from pgdorm.runtime._primitives._row_program import column_post, hydrate, row_maker
from pgdorm.runtime._primitives._wire_types import ColumnDesc, RowFactoryBuilder

_BYTEA_OIDS = frozenset({OID_BYTEA, OID_BYTEA_ARRAY})
_STR_JSON_TYPES = (
    Decimal,
    UUID,
    ipaddress.IPv4Address,
    ipaddress.IPv6Address,
    ipaddress.IPv4Interface,
    ipaddress.IPv6Interface,
    ipaddress.IPv4Network,
    ipaddress.IPv6Network,
    Point,
    Box,
)


class _JsonSerializerProto(Protocol):
    def to_json(self, value: object, *, fallback: Callable[[object], object]) -> bytes: ...


@lru_cache(maxsize=1)
def _any_json_serializer() -> _JsonSerializerProto:
    from pydantic_core import SchemaSerializer, core_schema  # noqa: PLC0415

    return SchemaSerializer(core_schema.any_schema())


@lru_cache(maxsize=512)
def _table_json_getters(
    cls: type[object],
) -> tuple[tuple[str, Callable[[object], object], bool], ...]:
    meta = TableInfo.try_of(cls)
    if meta is None or not meta.columns:
        return ()
    return tuple(
        (name, getter, col.secret)
        for name, col in meta.columns.items()
        if (getter := find_slot_getter(cls, col._slot_name)) is not None
    )


def _normalize_dt_utc(val: object) -> object:
    if isinstance(val, datetime) and val.tzinfo is not None and val.tzinfo is not UTC:
        return val.astimezone(UTC)
    return val


def _table_to_json_dict(
    obj: object, getters: tuple[tuple[str, Callable[[object], object], bool], ...]
) -> dict[str, object]:
    out: dict[str, object] = {}
    for name, getter, is_secret in getters:
        try:
            val = getter(obj)
        except AttributeError:
            continue
        out[name] = "<redacted>" if (is_secret and val is not None) else _normalize_dt_utc(val)
    return out


def _format_range_json(val: Range[object]) -> dict[str, object]:
    return {
        "lower": _normalize_dt_utc(val.lower),
        "upper": _normalize_dt_utc(val.upper),
        "lower_inc": val.lower_inc,
        "upper_inc": val.upper_inc,
        "empty": val.empty,
    }


def _format_timedelta_iso8601(val: timedelta) -> str:
    raw = _any_json_serializer().to_json(val, fallback=_json_encode_default)
    return str(json.loads(raw))


def _structured_to_json(obj: object) -> object | None:
    if isinstance(obj, Range):
        return _format_range_json(obj)
    if getters := _table_json_getters(type(obj)):
        return _table_to_json_dict(obj, getters)
    if "pydantic" in sys.modules:
        from pydantic import BaseModel  # noqa: PLC0415

        if isinstance(obj, BaseModel):
            return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    return None


def _format_temporal_json(obj: datetime | date | time | timedelta) -> str:
    if isinstance(obj, datetime):
        dt = obj.astimezone(UTC) if obj.tzinfo is not None else obj
        return dt.isoformat().replace("+00:00", "Z") if dt.tzinfo is not None else dt.isoformat()
    if isinstance(obj, timedelta):
        return _format_timedelta_iso8601(obj)
    return obj.isoformat()


def _json_encode_default(obj: object) -> object:
    if isinstance(obj, _STR_JSON_TYPES):
        return str(obj)
    if isinstance(obj, (datetime, date, time, timedelta)):
        return _format_temporal_json(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, bytes):
        return "\\x" + obj.hex()
    if (structured := _structured_to_json(obj)) is not None:
        return structured
    raise TypeError(f"Cannot serialize {type(obj).__name__} to JSON")


def _row_to_json_obj(row: object, col_names: tuple[str, ...]) -> object:
    if isinstance(row, dict):
        return row
    if (structured := _structured_to_json(row)) is not None:
        return structured
    if isinstance(row, tuple) and len(row) == len(col_names):
        return dict(zip(col_names, row, strict=True))
    return row


def _extract_dto_model_cls(target: object) -> type[object] | None:
    cls: object = (
        target.model_cls
        if isinstance(target, FlatIntoTarget)
        else (target.plan.model_cls if isinstance(target, NestedIntoTarget) else target)
    )
    if isinstance(cls, type) and (is_pydantic_row_model(cls) or dataclasses.is_dataclass(cls)):
        return cls
    return None


@lru_cache(maxsize=512)
def _get_dto_json_serializer(model_cls: type[object], *, single: bool) -> Callable[[object], bytes]:
    if is_pydantic_row_model(model_cls):
        schema: object = model_cls if single else types.GenericAlias(list, (model_cls,))
        dump = build_type_adapter(schema).dump_json
        return lambda obj: dump(obj, fallback=_json_encode_default)
    ser_list = build_type_adapter(types.GenericAlias(list, (model_cls,))).dump_json
    if not single:
        return lambda obj: ser_list(obj, fallback=_json_encode_default)
    return lambda obj: ser_list([obj], fallback=_json_encode_default)[1:-1]


def _as_tuple_rows(rows: list[object]) -> list[tuple[object, ...]]:
    # typing-boundary: non-RowFactory cursor rows are decoded tuples
    return cast("list[tuple[object, ...]]", rows)


def _is_plain_table_target(target: object) -> bool:
    if not isinstance(target, type):
        return False
    meta = TableInfo.try_of(target)
    return meta is not None and not meta.is_type_table and not meta.variants


def _table_json_cell_fn(col_obj: ColBase[object] | None) -> Callable[[object], object] | None:
    if col_obj is None:
        return None
    return (lambda _v: "<redacted>") if col_obj.secret else column_post(col_obj)


def _decoded_table_rows_to_dicts(
    table_cls: type[object], rows: list[tuple[object, ...]], columns: tuple[ColumnDesc, ...]
) -> list[dict[str, object]]:
    meta = TableInfo.try_of(table_cls)
    pg_cols: Mapping[str, ColBase[object]] = meta.columns if meta is not None else {}
    hide_xmin = meta is not None and meta.optimistic_lock and "xmin" not in pg_cols
    keep = tuple(i for i, c in enumerate(columns) if not (hide_xmin and c.name == "xmin"))
    names = tuple(columns[i].name for i in keep)
    transforms = tuple(_table_json_cell_fn(pg_cols.get(cn)) for cn in names)
    if not any(transforms) and len(keep) == len(columns):
        return [dict(zip(names, r, strict=True)) for r in rows]
    return [
        {
            cn: (fn(r[i]) if (fn is not None and r[i] is not None) else r[i])
            for i, cn, fn in zip(keep, names, transforms, strict=True)
        }
        for r in rows
    ]


def _encode_payload(payload: object, *, has_bytea: bool = False) -> bytes:
    if not has_bytea:
        return _any_json_serializer().to_json(payload, fallback=_json_encode_default)
    return json.dumps(
        payload, default=_json_encode_default, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _is_table_cls(target: object) -> TypeIs[type[object]]:
    return isinstance(target, type) and TableInfo.try_of(target) is not None


@lru_cache(maxsize=512)
def _cached_table_row_factory_builder(target: type[object]) -> RowFactoryBuilder:
    return lambda cols: row_maker(target, cols)


def table_row_factory_for_target(target: object) -> RowFactoryBuilder | None:
    """Return a `psycopg` RowFactory builder for `Table`, STI, and `TypeTable` targets."""
    return _cached_table_row_factory_builder(target) if _is_table_cls(target) else None


def hydrate_decoded_rows(
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
) -> list[object]:
    """Hydrate psycopg-decoded tuple rows into Table, STI, DTO, NamedTuple, or tuple targets."""
    if not rows:
        return []
    if isinstance(target, (FlatIntoTarget, TuplePostTarget, NestedIntoTarget, type)):
        return hydrate(target, rows, columns)
    return [target(r) for r in rows] if callable(target) else list(rows)


def hydrate_rows(
    rows: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
) -> list[object]:
    """Hydrate decoded rows (returning early when already hydrated by psycopg RowFactory)."""
    if not rows:
        return []
    if _is_table_cls(target) and isinstance(rows[0], target):
        return rows
    return hydrate_decoded_rows(_as_tuple_rows(rows), columns, target=target)


def rows_to_json_bytes(
    rows: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    single: bool = False,
    shape_hash: int = 0,
) -> bytes:
    """Serialize query rows into compact UTF-8 JSON bytes on the client."""
    _ = shape_hash
    has_bytea = any(c.type_oid in _BYTEA_OIDS for c in columns)
    if single and not rows:
        return b"null"
    if target is None and rows and isinstance(rows[0], dict):
        return _encode_payload(rows[0] if single else rows, has_bytea=has_bytea)
    if _is_plain_table_target(target) and rows and isinstance(rows[0], tuple):
        assert isinstance(target, type)
        dicts = _decoded_table_rows_to_dicts(target, _as_tuple_rows(rows), columns)
        return _encode_payload(dicts[0] if single else dicts, has_bytea=has_bytea)
    hydrated = hydrate_rows(rows, columns, target=target)
    if not has_bytea and (dto_cls := _extract_dto_model_cls(target)) is not None:
        ser = _get_dto_json_serializer(dto_cls, single=single)
        return ser(hydrated[0] if single else hydrated)
    col_names = tuple(c.name for c in columns)
    items = [_row_to_json_obj(r, col_names) for r in hydrated]
    return _encode_payload(items[0] if single else items, has_bytea=has_bytea)
