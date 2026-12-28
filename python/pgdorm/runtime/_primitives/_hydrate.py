"""Fast __slots__/dataclass/Pydantic/tuple row hydration and client JSON serialization."""

import dataclasses
import json
import types
from collections.abc import Callable, Mapping, Sequence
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
from typing import Protocol, cast, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from pydantic_core import SchemaSerializer, core_schema

from pgdorm.model import Box, ColBase, Point, Range, Table, TableInfo, build_type_adapter
from pgdorm.query._internal import (
    FlatIntoTarget,
    NestedIntoTarget,
    TuplePostTarget,
    compile_pydantic_list_validator,
    is_pydantic_row_model,
)
from pgdorm.runtime._primitives._codecs_oids import OID_BYTEA, OID_BYTEA_ARRAY
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import (
    check_column_oid_drift,
    find_slot_getter,
)
from pgdorm.runtime._primitives._hydrate_nested import find_slot_setter, require_slot_setter
from pgdorm.runtime._primitives._hydrate_targets import (
    decode_sti_table_rows,
    hydrate_flat_into,
    hydrate_nested_into,
    hydrate_tuple_post,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc, RowFactoryBuilder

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


@lru_cache(maxsize=512)
def _table_json_getters(
    cls: type[object],
) -> tuple[tuple[str, Callable[[object], object], bool], ...]:
    meta = TableInfo.try_of(cls)
    if meta is None or not meta.columns:
        return ()
    out: list[tuple[str, Callable[[object], object], bool]] = []
    for name, col in meta.columns.items():
        getter = find_slot_getter(cls, col._slot_name)
        if getter is not None:
            out.append((name, getter, col.secret))
    return tuple(out)


def _table_to_json_dict(
    obj: object, getters: tuple[tuple[str, Callable[[object], object], bool], ...]
) -> dict[str, object]:
    out: dict[str, object] = {}
    for name, getter, is_secret in getters:
        try:
            val = getter(obj)
        except AttributeError:
            continue
        if is_secret and val is not None:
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
    if getters := _table_json_getters(type(obj)):
        return _table_to_json_dict(obj, getters)
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
    raise TypeError(f"Cannot serialize {type(obj).__name__} to JSON")


def _row_to_json_obj(row: object, col_names: tuple[str, ...]) -> object:
    if isinstance(row, dict):
        return row
    if getters := _table_json_getters(type(row)):
        return _table_to_json_dict(row, getters)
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
    if is_pydantic_row_model(model_cls):
        schema: object = model_cls if single else types.GenericAlias(list, (model_cls,))
        dump = build_type_adapter(schema).dump_json
        return lambda obj: dump(obj, fallback=_json_encode_default)
    list_ta = build_type_adapter(
        types.GenericAlias(list, (model_cls,)),
        config=ConfigDict(ser_json_timedelta="float"),
    )
    ser_list = list_ta.dump_json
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
        dicts = _decoded_table_rows_to_dicts(target, _as_tuple_rows(rows), columns)
        return _encode_payload(dicts[0] if single else dicts, has_bytea=has_bytea)
    hydrated = hydrate_fn(rows, columns, target=target)
    return _serialize_hydrated_items(
        hydrated, columns, target=target, single=single, has_bytea=has_bytea
    )


@runtime_checkable
class _HasSlotName(Protocol):
    _slot_name: str | None


@runtime_checkable
class _HasAttrName(Protocol):
    attr_name: str


@runtime_checkable
class _HasTypeDecorator(Protocol):
    type_decorator: object


@runtime_checkable
class _HasEnumType(Protocol):
    enum_type: type[object] | None


@runtime_checkable
class _HasProcessResult(Protocol):
    def process_result_value(self, value: object) -> object: ...


@runtime_checkable
class _HasNestedPlan(Protocol):
    __pg_nested_plan__: tuple[object, ...]


def _apply_col_decorators(
    rows: list[tuple[object, ...]],
    decorators: tuple[Callable[[object], object] | None, ...],
) -> list[tuple[object, ...]]:
    if not any(decorators):
        return rows
    return [
        tuple(
            dec(val) if dec is not None and val is not None else val
            for val, dec in zip(row, decorators, strict=True)
        )
        for row in rows
    ]


def _resolve_slot_setter(
    table_cls: type[object], col_name: str, col_obj: object
) -> Callable[[object, object], None]:
    if col_name == "xmin" and (xmin_setter := find_slot_setter(table_cls, "_pg_xmin")) is not None:
        return xmin_setter
    slot_name = (
        col_obj._slot_name if isinstance(col_obj, _HasSlotName) else None
    ) or f"_col_{col_name}"
    if (slot_setter := find_slot_setter(table_cls, slot_name)) is not None:
        return slot_setter
    attr_name = col_obj.attr_name if isinstance(col_obj, _HasAttrName) else col_name
    return require_slot_setter(table_cls, attr_name)


def _compose_value_post(
    proc: Callable[[object], object] | None,
    enum_cls: type[object] | None,
) -> Callable[[object], object] | None:
    if proc is not None and enum_cls is not None:
        return lambda v: v if isinstance(v, enum_cls) else enum_cls(proc(v))
    if proc is not None:
        return proc
    if enum_cls is not None:
        return lambda v: v if isinstance(v, enum_cls) else enum_cls(v)
    return None


type _SlotOp = tuple[Callable[[object, object], None], Callable[[object], object] | None]

type _MetaInit = tuple[Callable[[object, object], None], object]


@lru_cache(maxsize=512)
def _build_table_slot_plan(
    table_cls: type[object], columns: tuple[ColumnDesc, ...]
) -> tuple[tuple[_SlotOp, ...], tuple[_MetaInit, ...]]:
    meta = TableInfo.try_of(table_cls)
    pg_cols: dict[str, ColBase[object]] = dict(meta.columns) if meta is not None else {}
    col_bits: dict[str, int] = dict(meta.col_bits) if meta is not None else {}
    all_mask = sum(col_bits.values())
    supplied_mask = 0
    has_xmin = False
    slot_ops: list[_SlotOp] = []
    for col_desc in columns:
        col_obj = pg_cols.get(col_desc.name)
        check_column_oid_drift(table_cls, col_desc.name, col_obj, col_desc.type_oid)
        if col_desc.name == "xmin":
            has_xmin = True
        supplied_mask |= col_bits.get(col_desc.name, 0)
        setter = _resolve_slot_setter(table_cls, col_desc.name, col_obj)
        td = col_obj.type_decorator if isinstance(col_obj, _HasTypeDecorator) else None
        proc = td.process_result_value if isinstance(td, _HasProcessResult) else None
        enum_cls = col_obj.enum_type if isinstance(col_obj, _HasEnumType) else None
        slot_ops.append((setter, _compose_value_post(proc, enum_cls)))
    meta_inits: list[_MetaInit] = []
    if issubclass(table_cls, Table):
        meta_inits.append((require_slot_setter(table_cls, "_pg_supplied_mask"), supplied_mask))
        meta_inits.append(
            (require_slot_setter(table_cls, "_pg_omitted_mask"), all_mask ^ supplied_mask)
        )
        if not has_xmin:
            meta_inits.append((require_slot_setter(table_cls, "_pg_xmin"), None))
    return tuple(slot_ops), tuple(meta_inits)


def _merge_slot_decorators(
    slot_ops: tuple[_SlotOp, ...],
    col_decorators: tuple[Callable[[object], object] | None, ...],
) -> tuple[_SlotOp, ...]:
    merged: list[_SlotOp] = []
    for (setter, post), extra in zip(slot_ops, col_decorators, strict=True):
        if extra is not None and post is not None:
            merged.append((setter, lambda v, p=post, e=extra: e(p(v))))
        elif extra is not None:
            merged.append((setter, extra))
        else:
            merged.append((setter, post))
    return tuple(merged)


type _SlotSetter = Callable[[object, object], None]
type _RowCtor = Callable[[Sequence[object]], object]
type _TableCtorFactory = Callable[
    [type[object], tuple[_SlotSetter, ...], tuple[_MetaInit, ...]], _RowCtor
]


def _wrap_post_setter(setter: _SlotSetter, post: Callable[[object], object]) -> _SlotSetter:
    def _set(obj: object, val: object) -> None:
        setter(obj, None if val is None else post(val))

    return _set


def _make_table_ctor_3(
    cls: type[object], setters: tuple[_SlotSetter, ...], meta_inits: tuple[_MetaInit, ...]
) -> _RowCtor:
    _new = object.__new__
    s0, s1, s2 = setters
    (m0, mv0), (m1, mv1), (m2, mv2) = meta_inits

    def _c(vals: Sequence[object]) -> object:
        v0, v1, v2 = vals
        obj = _new(cls)
        m0(obj, mv0)
        m1(obj, mv1)
        m2(obj, mv2)
        s0(obj, v0)
        s1(obj, v1)
        s2(obj, v2)
        return obj

    return _c


def _make_table_ctor_4(
    cls: type[object], setters: tuple[_SlotSetter, ...], meta_inits: tuple[_MetaInit, ...]
) -> _RowCtor:
    _new = object.__new__
    s0, s1, s2, s3 = setters
    (m0, mv0), (m1, mv1), (m2, mv2) = meta_inits

    def _c(vals: Sequence[object]) -> object:
        v0, v1, v2, v3 = vals
        obj = _new(cls)
        m0(obj, mv0)
        m1(obj, mv1)
        m2(obj, mv2)
        s0(obj, v0)
        s1(obj, v1)
        s2(obj, v2)
        s3(obj, v3)
        return obj

    return _c


def _make_table_ctor_5(
    cls: type[object], setters: tuple[_SlotSetter, ...], meta_inits: tuple[_MetaInit, ...]
) -> _RowCtor:
    _new = object.__new__
    s0, s1, s2, s3, s4 = setters
    (m0, mv0), (m1, mv1), (m2, mv2) = meta_inits

    def _c(vals: Sequence[object]) -> object:
        v0, v1, v2, v3, v4 = vals
        obj = _new(cls)
        m0(obj, mv0)
        m1(obj, mv1)
        m2(obj, mv2)
        s0(obj, v0)
        s1(obj, v1)
        s2(obj, v2)
        s3(obj, v3)
        s4(obj, v4)
        return obj

    return _c


def _make_table_ctor_6(
    cls: type[object], setters: tuple[_SlotSetter, ...], meta_inits: tuple[_MetaInit, ...]
) -> _RowCtor:
    _new = object.__new__
    s0, s1, s2, s3, s4, s5 = setters
    (m0, mv0), (m1, mv1), (m2, mv2) = meta_inits

    def _c(vals: Sequence[object]) -> object:
        v0, v1, v2, v3, v4, v5 = vals
        obj = _new(cls)
        m0(obj, mv0)
        m1(obj, mv1)
        m2(obj, mv2)
        s0(obj, v0)
        s1(obj, v1)
        s2(obj, v2)
        s3(obj, v3)
        s4(obj, v4)
        s5(obj, v5)
        return obj

    return _c


def _make_table_ctor_7(
    cls: type[object], setters: tuple[_SlotSetter, ...], meta_inits: tuple[_MetaInit, ...]
) -> _RowCtor:
    _new = object.__new__
    s0, s1, s2, s3, s4, s5, s6 = setters
    (m0, mv0), (m1, mv1), (m2, mv2) = meta_inits

    def _c(vals: Sequence[object]) -> object:
        v0, v1, v2, v3, v4, v5, v6 = vals
        obj = _new(cls)
        m0(obj, mv0)
        m1(obj, mv1)
        m2(obj, mv2)
        s0(obj, v0)
        s1(obj, v1)
        s2(obj, v2)
        s3(obj, v3)
        s4(obj, v4)
        s5(obj, v5)
        s6(obj, v6)
        return obj

    return _c


def _make_table_ctor_8(
    cls: type[object], setters: tuple[_SlotSetter, ...], meta_inits: tuple[_MetaInit, ...]
) -> _RowCtor:
    _new = object.__new__
    s0, s1, s2, s3, s4, s5, s6, s7 = setters
    (m0, mv0), (m1, mv1), (m2, mv2) = meta_inits

    def _c(vals: Sequence[object]) -> object:
        v0, v1, v2, v3, v4, v5, v6, v7 = vals
        obj = _new(cls)
        m0(obj, mv0)
        m1(obj, mv1)
        m2(obj, mv2)
        s0(obj, v0)
        s1(obj, v1)
        s2(obj, v2)
        s3(obj, v3)
        s4(obj, v4)
        s5(obj, v5)
        s6(obj, v6)
        s7(obj, v7)
        return obj

    return _c


_UNROLLED_TABLE_CTORS: dict[int, _TableCtorFactory] = {
    3: _make_table_ctor_3,
    4: _make_table_ctor_4,
    5: _make_table_ctor_5,
    6: _make_table_ctor_6,
    7: _make_table_ctor_7,
    8: _make_table_ctor_8,
}


def _make_ctor_plain(
    table_cls: type[object],
    setters: tuple[_SlotSetter, ...],
    meta_inits: tuple[_MetaInit, ...],
) -> _RowCtor:
    if len(meta_inits) == 3 and (unrolled := _UNROLLED_TABLE_CTORS.get(len(setters))) is not None:
        return unrolled(table_cls, setters, meta_inits)
    _new = object.__new__

    def _ctor_plain(vals: Sequence[object]) -> object:
        obj = _new(table_cls)
        for init_fn, init_val in meta_inits:
            init_fn(obj, init_val)
        for setter, val in zip(setters, vals, strict=True):
            setter(obj, val)
        return obj

    return _ctor_plain


def build_table_tuple_hydrator(
    table_cls: type[object],
    columns: tuple[ColumnDesc, ...],
    *,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> Callable[[Sequence[object]], object]:
    """Validate OIDs once and return a pre-bound `__slots__` row constructor for `psycopg`."""
    slot_ops, meta_inits = _build_table_slot_plan(table_cls, columns)
    if col_decorators:
        slot_ops = _merge_slot_decorators(slot_ops, col_decorators)
    setters = tuple(
        setter if post is None else _wrap_post_setter(setter, post) for setter, post in slot_ops
    )
    return _make_ctor_plain(table_cls, setters, meta_inits)


def hydrate_table_from_tuples(
    table_cls: type[object],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> list[object]:
    """Hydrate already-decoded tuple rows directly into `Table` `__slots__` (or STI/TypeTable)."""
    if not rows:
        return []
    if _needs_polymorphic_or_type_table_path(table_cls):
        return decode_sti_table_rows(table_cls, rows, columns, col_decorators=col_decorators)
    ctor = build_table_tuple_hydrator(table_cls, columns, col_decorators=col_decorators)
    return [ctor(row) for row in rows]


def _is_table_cls(target: object) -> bool:
    return isinstance(target, type) and TableInfo.try_of(target) is not None


def _needs_polymorphic_or_type_table_path(target: type[object]) -> bool:
    meta = TableInfo.try_of(target)
    return meta is not None and (bool(meta.variants) or meta.is_type_table)


def table_row_factory_for_target(target: object) -> RowFactoryBuilder | None:
    """Return a `psycopg` RowFactory builder for plain `Table` targets, or None."""
    if _is_table_cls(target):
        assert isinstance(target, type)
        if not _needs_polymorphic_or_type_table_path(target):
            return lambda cols: build_table_tuple_hydrator(target, cols)
    return None


def _hydrate_model_rows(
    target: object,
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    if not rows:
        return []
    if isinstance(target, type) and dataclasses.is_dataclass(target):
        col_names = tuple(c.name for c in columns)
        return [target(**dict(zip(col_names, r, strict=True))) for r in rows]
    if isinstance(target, type) and hasattr(target, "_fields"):
        return [target(*r) for r in rows]
    if (
        isinstance(target, type)
        and (batch_val := compile_pydantic_list_validator(target)) is not None
    ):
        col_names = tuple(c.name for c in columns)
        dicts = [dict(zip(col_names, r, strict=True)) for r in rows]
        validated = batch_val.validate_python(dicts, by_alias=True, by_name=True)
        assert isinstance(validated, list)
        return validated
    return list(rows)


def _hydrate_non_table_target(
    target: object,
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    if isinstance(target, FlatIntoTarget):
        return hydrate_flat_into(target.__pg_into_plan__, rows, columns)
    if isinstance(target, TuplePostTarget):
        return hydrate_tuple_post(target.__pg_tuple_post__, rows)
    if isinstance(target, (NestedIntoTarget, _HasNestedPlan)):
        return hydrate_nested_into(target.__pg_nested_plan__, rows, columns)
    if callable(target) and not isinstance(target, type):
        return [target(r) for r in rows]
    return _hydrate_model_rows(target, rows, columns)


def hydrate_decoded_rows(
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> list[object]:
    """Hydrate psycopg-decoded tuple rows into Table, DTO, NamedTuple, or tuple targets."""
    if not rows:
        return []
    if _is_table_cls(target):
        assert isinstance(target, type)
        return hydrate_table_from_tuples(target, rows, columns, col_decorators=col_decorators)
    if col_decorators:
        rows = _apply_col_decorators(rows, col_decorators)
    if target is None:
        return list(rows)
    return _hydrate_non_table_target(target, rows, columns)


def hydrate_rows(
    rows: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> list[object]:
    """Hydrate decoded rows (returning early when already hydrated by psycopg RowFactory)."""
    if not rows:
        return []
    if _is_table_cls(target) and isinstance(target, type) and type(rows[0]) is target:
        return rows
    return hydrate_decoded_rows(
        _as_tuple_rows(rows), columns, target=target, col_decorators=col_decorators
    )


def decoded_rows_to_json_bytes(
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    single: bool = False,
    shape_hash: int = 0,
) -> bytes:
    """Serialize already-decoded tuple rows into compact UTF-8 JSON bytes on the client."""
    return serialize_decoded_rows_to_json(
        rows,
        columns,
        target=target,
        single=single,
        hydrate_decoded_fn=hydrate_decoded_rows,
        shape_hash=shape_hash,
    )


def rows_to_json_bytes(
    rows: list[object],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    single: bool = False,
    shape_hash: int = 0,
) -> bytes:
    """Serialize query rows into compact UTF-8 JSON bytes on the client."""
    return serialize_rows_to_json(
        rows,
        columns,
        target=target,
        single=single,
        hydrate_fn=hydrate_rows,
        shape_hash=shape_hash,
    )
