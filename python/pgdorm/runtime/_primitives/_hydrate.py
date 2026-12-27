"""Fast __slots__/dataclass/Pydantic/tuple row hydration and client JSON serialization."""

import dataclasses
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Protocol, runtime_checkable

from pgdorm.model import ColBase, Table, TableInfo
from pgdorm.query._internal import (
    FlatIntoTarget,
    NestedIntoTarget,
    TuplePostTarget,
    compile_pydantic_list_validator,
)
from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name
from pgdorm.runtime._primitives._hydrate_json import (
    serialize_decoded_rows_to_json,
    serialize_rows_to_json,
)
from pgdorm.runtime._primitives._hydrate_nested import find_slot_setter, require_slot_setter
from pgdorm.runtime._primitives._hydrate_targets import (
    decode_sti_table_rows,
    hydrate_flat_into,
    hydrate_nested_into,
    hydrate_tuple_post,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc, RowFactoryBuilder


@runtime_checkable
class _HasSlotName(Protocol):
    _slot_name: str | None


@runtime_checkable
class _HasAttrName(Protocol):
    attr_name: str


@runtime_checkable
class _HasPgType(Protocol):
    pg_type: object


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


_COMPATIBLE_OID_GROUPS: tuple[frozenset[int], ...] = (
    frozenset({18, 19, 25, 1042, 1043}),
    frozenset({20, 21, 23, 24, 26, 28, 29, 2202, 2203, 2204, 2205, 2206, 5069, 6437}),
    frozenset({700, 701}),
    frozenset({114, 3802}),
    frozenset({1114, 1184}),
    frozenset({650, 869}),
    frozenset({1560, 1562}),
    frozenset({22, 30, 1005, 1007, 1011, 1016, 1028, 6442}),
    frozenset({1009, 1014, 1015}),
)


def _oids_compatible(expected_oid: int, live_oid: int) -> bool:
    if expected_oid == 0 or live_oid in (0, expected_oid):
        return True
    if live_oid >= 16384 or expected_oid >= 16384:
        return True
    return any(expected_oid in grp and live_oid in grp for grp in _COMPATIBLE_OID_GROUPS)


def _check_column_oid_drift(table_cls: type[object], col_desc: ColumnDesc, col_obj: object) -> None:
    if col_obj is None:
        return
    if isinstance(col_obj, _HasTypeDecorator) and col_obj.type_decorator is not None:
        return
    pg_type = col_obj.pg_type if isinstance(col_obj, _HasPgType) else None
    if not isinstance(pg_type, str) or not pg_type:
        return
    expected_oid = oid_for_pg_type_name(pg_type)
    if not _oids_compatible(expected_oid, col_desc.type_oid):
        raise ValueError(
            f'Schema drift hydrating column "{col_desc.name}" on {table_cls.__name__}: '
            f"expected {pg_type} (OID {expected_oid}), got OID {col_desc.type_oid}"
        )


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
        _check_column_oid_drift(table_cls, col_desc, col_obj)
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


def _make_ctor_post(
    table_cls: type[object],
    slot_ops: tuple[_SlotOp, ...],
    meta_inits: tuple[_MetaInit, ...],
) -> Callable[[Sequence[object]], object]:
    _new = object.__new__

    def _ctor_post(vals: Sequence[object]) -> object:
        obj = _new(table_cls)
        for init_fn, init_val in meta_inits:
            init_fn(obj, init_val)
        for (setter, post), val in zip(slot_ops, vals, strict=True):
            setter(obj, None if val is None else (post(val) if post is not None else val))
        return obj

    return _ctor_post


def _make_ctor_plain(
    table_cls: type[object],
    setters: tuple[Callable[[object, object], None], ...],
    meta_inits: tuple[_MetaInit, ...],
) -> Callable[[Sequence[object]], object]:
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
    if any(post is not None for _, post in slot_ops):
        return _make_ctor_post(table_cls, slot_ops, meta_inits)
    return _make_ctor_plain(table_cls, tuple(s for s, _ in slot_ops), meta_inits)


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
    tuple_rows: list[tuple[object, ...]] = rows  # ty: ignore[invalid-assignment] # typing-boundary: non-RowFactory cursor rows are decoded tuples
    return hydrate_decoded_rows(tuple_rows, columns, target=target, col_decorators=col_decorators)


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
