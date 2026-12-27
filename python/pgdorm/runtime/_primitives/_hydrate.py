"""Fast __slots__/dataclass/Pydantic/tuple row hydration and client JSON serialization."""

import dataclasses
import importlib
import struct
from collections.abc import Callable

from pgdorm.runtime._primitives._codecs_dec import (
    decode_text_value,
    get_binary_decoder,
    register_model_value_ctors,
)
from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name
from pgdorm.runtime._primitives._hydrate_json import serialize_rows_to_json
from pgdorm.runtime._primitives._hydrate_targets import (
    decode_sti_table_rows,
    hydrate_flat_into,
    hydrate_nested_into,
    hydrate_tuple_post,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc

_I32 = struct.Struct("!i")
_MODEL_CTORS_READY = False


def ensure_model_ctors_registered() -> None:
    """Lazily register model value constructors (Range/Interval/Point/Box) with binary decoders."""
    global _MODEL_CTORS_READY  # noqa: PLW0603 — one-time fast-path flag
    if _MODEL_CTORS_READY:
        return
    model_mod = importlib.import_module("pgdorm.model")
    register_model_value_ctors(
        range_ctor=model_mod.Range,
        interval_ctor=model_mod.Interval,
        point_ctor=model_mod.Point,
        box_ctor=model_mod.Box,
    )
    _MODEL_CTORS_READY = True


def _decode_raw_rows(
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
) -> list[tuple[object, ...]]:
    if not raw_rows:
        return []
    ensure_model_ctors_registered()
    decoders = tuple(
        get_binary_decoder(c.type_oid) if c.format_code == 1 else None for c in columns
    )
    oids = tuple(c.type_oid for c in columns)
    ncols = len(columns)
    unpack_i32 = _I32.unpack_from
    out: list[tuple[object, ...]] = []
    for raw in raw_rows:
        mv = memoryview(raw)
        pos = 2
        row_vals: list[object] = [None] * ncols
        for i in range(ncols):
            (flen,) = unpack_i32(mv, pos)
            pos += 4
            if flen >= 0:
                dec = decoders[i]
                row_vals[i] = (
                    dec(mv, pos, flen)
                    if dec is not None
                    else decode_text_value(mv, pos, flen, oids[i])
                )
                pos += flen
        mv.release()
        out.append(tuple(row_vals))
    return out


def _apply_col_decorators(
    rows: list[tuple[object, ...]],
    decorators: tuple[Callable[[object], object] | None, ...],
) -> list[tuple[object, ...]]:
    if not any(decorators):
        return rows
    out: list[tuple[object, ...]] = []
    for row in rows:
        out.append(
            tuple(
                dec(val) if dec is not None and val is not None else val
                for val, dec in zip(row, decorators, strict=True)
            )
        )
    return out


def _make_text_decoder(oid: int) -> Callable[[memoryview, int, int], object]:
    def _dec(mv: memoryview, off: int, ln: int) -> object:
        return decode_text_value(mv, off, ln, oid)

    return _dec


def _wrap_decoder_with_proc(
    dec: Callable[[memoryview, int, int], object],
    proc: Callable[[object], object] | None,
) -> Callable[[memoryview, int, int], object]:
    if proc is None:
        return dec
    return lambda mv, off, ln: proc(dec(mv, off, ln))


def _wrap_decoder_with_enum(
    dec: Callable[[memoryview, int, int], object],
    enum_cls: type[object] | None,
) -> Callable[[memoryview, int, int], object]:
    if enum_cls is None:
        return dec
    return lambda mv, off, ln: enum_cls(dec(mv, off, ln))


def _resolve_slot_setter(
    table_cls: type[object], col_name: str, col_obj: object
) -> Callable[[object, object], None]:
    if col_name == "xmin":
        desc = getattr(table_cls, "_pg_xmin", None)
        if desc is not None and hasattr(desc, "__set__"):
            return desc.__set__
    slot_name = getattr(col_obj, "_slot_name", None) or f"_col_{col_name}"
    desc = getattr(table_cls, slot_name, None)
    if desc is not None and hasattr(desc, "__set__"):
        return desc.__set__
    attr_name = getattr(col_obj, "attr_name", col_name)
    return getattr(table_cls, attr_name).__set__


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
    if getattr(col_obj, "type_decorator", None) is not None:
        return
    pg_type = getattr(col_obj, "pg_type", None)
    if not isinstance(pg_type, str) or not pg_type:
        return
    expected_oid = oid_for_pg_type_name(pg_type)
    if not _oids_compatible(expected_oid, col_desc.type_oid):
        raise ValueError(
            f'Schema drift hydrating column "{col_desc.name}" on {table_cls.__name__}: '
            f"expected {pg_type} (OID {expected_oid}), got OID {col_desc.type_oid}"
        )


def _build_table_slot_plan(
    table_cls: type[object], columns: tuple[ColumnDesc, ...]
) -> tuple[
    tuple[Callable[[object, object], None], ...],
    tuple[Callable[[memoryview, int, int], object], ...],
    int,
    int,
    bool,
]:
    pg_cols: dict[str, object] = getattr(table_cls, "__pg_columns__", {})
    col_bits: dict[str, int] = getattr(table_cls, "__pg_col_bits__", {})
    all_mask = sum(col_bits.values())
    supplied_mask = 0
    has_xmin = False
    setters: list[Callable[[object, object], None]] = []
    decs: list[Callable[[memoryview, int, int], object]] = []
    for col_desc in columns:
        col_obj = pg_cols.get(col_desc.name)
        _check_column_oid_drift(table_cls, col_desc, col_obj)
        if col_desc.name == "xmin":
            has_xmin = True
        supplied_mask |= col_bits.get(col_desc.name, 0)
        setters.append(_resolve_slot_setter(table_cls, col_desc.name, col_obj))
        td = getattr(col_obj, "type_decorator", None)
        proc = td.process_result_value if td is not None else None
        enum_cls = getattr(col_obj, "enum_type", None)
        base_dec = (
            get_binary_decoder(col_desc.type_oid)
            if col_desc.format_code == 1
            else _make_text_decoder(col_desc.type_oid)
        )
        dec = _wrap_decoder_with_enum(_wrap_decoder_with_proc(base_dec, proc), enum_cls)
        decs.append(dec)
    return tuple(setters), tuple(decs), supplied_mask, all_mask ^ supplied_mask, has_xmin


def _decode_row_into_obj(
    obj: object,
    raw: bytes,
    slot_setters: tuple[Callable[[object, object], None], ...],
    decoders: tuple[Callable[[memoryview, int, int], object], ...],
) -> None:
    mv = memoryview(raw)
    pos = 2
    unpack_i32 = _I32.unpack_from
    for setter, dec in zip(slot_setters, decoders, strict=True):
        (flen,) = unpack_i32(mv, pos)
        pos += 4
        if flen < 0:
            setter(obj, None)
        else:
            setter(obj, dec(mv, pos, flen))
            pos += flen
    mv.release()


def _hydrate_table_slots(
    table_cls: type[object],
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    """Fast path decoding PG DataRows straight into Table __slots__ instances."""
    ensure_model_ctors_registered()
    if not raw_rows:
        return []
    slot_setters, decoders, supplied_mask, omitted_mask, has_xmin = _build_table_slot_plan(
        table_cls, columns
    )
    set_supplied = getattr(table_cls, "_pg_supplied_mask", None)
    set_omitted = getattr(table_cls, "_pg_omitted_mask", None)
    set_xmin = getattr(table_cls, "_pg_xmin", None)
    meta_inits: list[tuple[Callable[[object, object], None], object]] = []
    if set_supplied is not None:
        meta_inits.append((set_supplied.__set__, supplied_mask))
    if set_omitted is not None:
        meta_inits.append((set_omitted.__set__, omitted_mask))
    if set_xmin is not None and not has_xmin:
        meta_inits.append((set_xmin.__set__, None))

    _new = object.__new__
    out: list[object] = []
    for raw in raw_rows:
        obj = _new(table_cls)
        for init_fn, init_val in meta_inits:
            init_fn(obj, init_val)
        _decode_row_into_obj(obj, raw, slot_setters, decoders)
        out.append(obj)
    return out


def _is_table_cls(target: object) -> bool:
    return isinstance(target, type) and hasattr(target, "__pg_columns__")


def _needs_polymorphic_or_type_table_path(target: type[object]) -> bool:
    return bool(getattr(target, "__pg_variants__", None)) or bool(
        getattr(target, "__pg_is_type_table__", False)
    )


def _hydrate_decoded_rows(
    target: object,
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    if target is None:
        return list(rows)
    into_plan = getattr(target, "__pg_into_plan__", None)
    if into_plan is not None:
        return hydrate_flat_into(into_plan, rows, columns)
    tuple_post = getattr(target, "__pg_tuple_post__", None)
    if tuple_post is not None:
        return hydrate_tuple_post(tuple_post, rows)
    nested_plan = getattr(target, "__pg_nested_plan__", None)
    if nested_plan is not None:
        return hydrate_nested_into(nested_plan, rows, columns)
    if callable(target) and not isinstance(target, type):
        return [target(r) for r in rows]
    return _hydrate_model_rows(target, rows, columns)


def _hydrate_into_target(
    target: object,
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
    *,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> list[object]:
    if _is_table_cls(target):
        assert isinstance(target, type)
        if _needs_polymorphic_or_type_table_path(target):
            return decode_sti_table_rows(
                target, _decode_raw_rows(raw_rows, columns), columns, col_decorators=col_decorators
            )
        return _hydrate_table_slots(target, raw_rows, columns)
    rows = _decode_raw_rows(raw_rows, columns)
    if col_decorators:
        rows = _apply_col_decorators(rows, col_decorators)
    return _hydrate_decoded_rows(target, rows, columns)


def _hydrate_model_rows(
    target: object,
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    if isinstance(target, type) and dataclasses.is_dataclass(target):
        col_names = tuple(c.name for c in columns)
        return [target(**dict(zip(col_names, r, strict=True))) for r in rows]
    if isinstance(target, type) and hasattr(target, "_fields"):
        return [target(*r) for r in rows]
    validate = getattr(target, "model_validate", None) if isinstance(target, type) else None
    if callable(validate):
        col_names = tuple(c.name for c in columns)
        return [validate(dict(zip(col_names, r, strict=True))) for r in rows]
    return list(rows)


def hydrate_rows(
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> list[object]:
    """Hydrate PG DataRow payloads according to query hydration target."""
    return _hydrate_into_target(target, raw_rows, columns, col_decorators=col_decorators)


def rows_to_json_bytes(
    raw_rows: list[bytes],
    columns: tuple[ColumnDesc, ...],
    *,
    target: object = None,
    single: bool = False,
) -> bytes:
    """Serialize query rows into compact UTF-8 JSON bytes on the client."""
    ensure_model_ctors_registered()
    return serialize_rows_to_json(
        raw_rows, columns, target=target, single=single, hydrate_fn=hydrate_rows
    )
