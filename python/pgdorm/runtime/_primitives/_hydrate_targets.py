"""Hydration engine for `.into(...)` flat/nested DTOs, tuple post-processors, and STI tables."""

import dataclasses
from collections.abc import Callable, Mapping
from datetime import timedelta
from enum import Enum
from typing import Protocol, runtime_checkable

from pgdorm.enums import PgInfinity
from pgdorm.model import Interval, Table, TableInfo, TypeTable
from pgdorm.query._internal import (
    compile_pydantic_dict_validator,
    compile_pydantic_list_validator,
)
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import check_column_oid_drift
from pgdorm.runtime._primitives._hydrate_nested import (
    compile_field_eval,
    compile_include_eval,
    compile_nested_batch_hydrator,
    require_slot_setter,
)
from pgdorm.runtime._primitives._wire_types import ColumnDesc

type _PostSpec = tuple[type[Enum] | None, object | None, bool, bool, str | None, str]


@runtime_checkable
class _HasProcessResult(Protocol):
    def process_result_value(self, value: object) -> object: ...


@runtime_checkable
class _HasNamedTupleFields(Protocol):
    _fields: tuple[str, ...]


@runtime_checkable
class _HasEnumType(Protocol):
    enum_type: type[object] | None


@runtime_checkable
class _HasSlotName(Protocol):
    _slot_name: str | None


def _coerce_interval_post(val: object, interval_kind: str | None, label: str) -> object:
    if interval_kind == "timedelta" and isinstance(val, Interval):
        if val.months != 0:
            raise ValueError(
                f"Column {label!r} has non-zero months ({val.months}) and cannot convert to "
                "datetime.timedelta; annotate field as pgd.types.Interval instead"
            )
        return timedelta(days=val.days, microseconds=val.microseconds)
    if interval_kind == "pg_interval" and isinstance(val, timedelta):
        us = (val.seconds * 1_000_000) + val.microseconds
        return Interval(months=0, days=val.days, microseconds=us)
    return val


def apply_field_post(val: object, spec: _PostSpec | None) -> object:
    """Apply a 6-tuple FieldPostSpec (enum, decorator, null/inf guards, interval) to a value."""
    if spec is None:
        return val
    enum_cls, type_dec, reject_none, reject_inf, interval_kind, label = spec
    if val is None:
        if reject_none:
            raise ValueError(f"Column {label!r} returned NULL for non-optional field")
        return None
    if isinstance(val, PgInfinity):
        if reject_inf:
            raise ValueError(
                f"Column {label!r} returned PostgreSQL {val.value!r} for non-PgInfinity field"
            )
        return val
    if interval_kind is not None:
        val = _coerce_interval_post(val, interval_kind, label)
    if type_dec is not None and isinstance(type_dec, _HasProcessResult):
        val = type_dec.process_result_value(val)
    if enum_cls is not None and not isinstance(val, enum_cls):
        return enum_cls(val)
    return val


def instantiate_row_model(model_cls: type[object], values: dict[str, object]) -> object:
    """Instantiate a dataclass, NamedTuple, or Pydantic BaseModel from field dict."""
    if dataclasses.is_dataclass(model_cls):
        return model_cls(**values)
    if isinstance(model_cls, _HasNamedTupleFields):
        return model_cls(*(values[f] for f in model_cls._fields))
    validator = compile_pydantic_dict_validator(model_cls)
    if validator is not None:
        return validator.validate_python(values, by_alias=True, by_name=True)
    return model_cls(**values)


def _set_table_col_slot(
    actual_cls: type[object], obj: object, cname: str, val: object, col_obj: object
) -> None:
    enum_cls = col_obj.enum_type if isinstance(col_obj, _HasEnumType) else None
    if val is not None and enum_cls is not None and not isinstance(val, enum_cls):
        val = enum_cls(val)
    slot_name = (
        col_obj._slot_name if isinstance(col_obj, _HasSlotName) else None
    ) or f"_col_{cname}"
    require_slot_setter(actual_cls, slot_name)(obj, val)


def instantiate_table_from_dict(table_cls: type[object], values: dict[str, object]) -> object:
    """Hydrate a Table, STI variant, or TypeTable instance from a column-value dict."""
    if isinstance(table_cls, type) and issubclass(table_cls, TypeTable):
        pk_cols = table_cls.__pg_meta__.pk_order
        pk_val = (
            values[pk_cols[0]] if pk_cols and pk_cols[0] in values else next(iter(values.values()))
        )
        return table_cls(pk_val)
    actual_cls = resolve_sti_class(table_cls, values)
    obj = object.__new__(actual_cls)
    meta = TableInfo.try_of(actual_cls)
    pg_cols = meta.columns if meta is not None else {}
    col_bits = meta.col_bits if meta is not None else {}
    supplied = 0
    for cname, val in values.items():
        if cname == "xmin":
            if issubclass(actual_cls, Table):
                require_slot_setter(actual_cls, "_pg_xmin")(obj, val)
            continue
        col_obj = pg_cols.get(cname)
        if col_obj is None:
            continue
        supplied |= col_bits.get(cname, 0)
        _set_table_col_slot(actual_cls, obj, cname, val, col_obj)
    _set_table_masks(actual_cls, obj, supplied, sum(col_bits.values()) ^ supplied, "xmin" in values)
    return obj


def _set_table_masks(
    cls: type[object], obj: object, supplied: int, omitted: int, has_xmin: bool
) -> None:
    if not issubclass(cls, Table):
        return
    require_slot_setter(cls, "_pg_supplied_mask")(obj, supplied)
    require_slot_setter(cls, "_pg_omitted_mask")(obj, omitted)
    if not has_xmin:
        require_slot_setter(cls, "_pg_xmin")(obj, None)


def _match_variant(
    variants: Mapping[object, type[object]], disc_val: object, enum_cls: type[object] | None
) -> type[object] | None:
    if disc_val in variants:
        return variants[disc_val]
    if enum_cls is not None and disc_val is not None:
        return variants.get(enum_cls(disc_val))
    return None


def resolve_sti_class(table_cls: type[object], values: dict[str, object]) -> type[object]:
    """Resolve concrete STI variant subclass when hydrating a polymorphic Table root."""
    meta = TableInfo.try_of(table_cls)
    if meta is None or not meta.variants:
        return table_cls
    for cname, col_obj in meta.columns.items():
        if not col_obj.is_discriminator or cname not in values:
            continue
        matched = _match_variant(meta.variants, values[cname], col_obj.enum_type)
        if matched is not None:
            return matched
    return table_cls


def hydrate_flat_into(
    plan: tuple[type[object], dict[str, _PostSpec | None]],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    if not rows:
        return []
    model_cls, post_map = plan
    col_names = tuple(c.name for c in columns)
    posts = tuple(post_map.get(cn) for cn in col_names)
    if (batch_val := compile_pydantic_list_validator(model_cls)) is not None:
        dicts = [
            {cn: apply_field_post(v, ps) for cn, v, ps in zip(col_names, r, posts, strict=True)}
            for r in rows
        ]
        validated = batch_val.validate_python(dicts, by_alias=True, by_name=True)
        assert isinstance(validated, list)
        return validated
    out: list[object] = []
    for r in rows:
        vals = {cn: apply_field_post(v, ps) for cn, v, ps in zip(col_names, r, posts, strict=True)}
        out.append(instantiate_row_model(model_cls, vals))
    return out


def _check_row_arity(row: tuple[object, ...], expected: int) -> None:
    if len(row) != expected:
        raise ValueError(f"Row arity {len(row)} does not match {expected} post specs")


def hydrate_tuple_post(
    posts: tuple[_PostSpec | None, ...],
    rows: list[tuple[object, ...]],
) -> list[object]:
    n_posts = len(posts)
    active = tuple((i, ps) for i, ps in enumerate(posts) if ps is not None)
    if not active:
        for r in rows:
            _check_row_arity(r, n_posts)
        return list(rows)
    out: list[object] = []
    for r in rows:
        _check_row_arity(r, n_posts)
        buf = list(r)
        for i, ps in active:
            buf[i] = apply_field_post(buf[i], ps)
        out.append(tuple(buf))
    return out


def _eval_include_slot(inc: object, row: tuple[object, ...]) -> list[object] | tuple[object, ...]:
    out = compile_include_eval(inc, apply_field_post)(row)
    assert isinstance(out, (list, tuple))
    return out


def _field_col_idx(spec: object) -> int | None:
    if isinstance(spec, int):
        return spec
    if isinstance(spec, tuple) and spec and isinstance(spec[0], int):
        return spec[0]
    return None


def _check_nested_typetable_oids(
    model_cls: type[object], idxs: tuple[int, ...], columns: tuple[ColumnDesc, ...]
) -> None:
    for idx in idxs:
        if idx < len(columns) and columns[idx].type_oid not in (0, 20, 21, 23):
            raise ValueError(
                f"Schema drift hydrating TypeTable {model_cls.__name__}: "
                f"expected integer OID, got OID {columns[idx].type_oid}"
            )


def _check_nested_node_oids(
    model_cls: type[object],
    kind: str,
    presence_indices: tuple[int, ...],
    fields: tuple[tuple[str, object], ...],
    columns: tuple[ColumnDesc, ...],
) -> None:
    if not columns or kind != "table":
        return
    if issubclass(model_cls, TypeTable):
        idxs = presence_indices or tuple(s for _, s in fields if isinstance(s, int))
        _check_nested_typetable_oids(model_cls, idxs, columns)
        return
    meta = TableInfo.try_of(model_cls)
    pg_cols = meta.columns if meta is not None else {}
    for fname, spec in fields:
        idx = _field_col_idx(spec)
        if idx is not None and idx < len(columns):
            check_column_oid_drift(model_cls, fname, pg_cols.get(fname), columns[idx].type_oid)


def _unpack_nested_node(
    node: tuple[object, ...],
) -> tuple[type[object], str, bool, tuple[int, ...], tuple[tuple[str, object], ...]]:
    if len(node) == 4:
        model_cls, optional, third, fourth = node
        assert isinstance(model_cls, type)
        if isinstance(third, int) and not isinstance(third, bool):
            return model_cls, "table", bool(optional), (third,), ()
        pres = (
            fourth
            if isinstance(fourth, tuple) and all(isinstance(x, int) for x in fourth)
            else (third if isinstance(third, tuple) else ())
        )
        return model_cls, "table", bool(optional), tuple(int(x) for x in pres), ()
    model_cls, kind, optional, presence_indices, _, fields = node
    assert isinstance(model_cls, type)
    if isinstance(presence_indices, int):
        pres_t: tuple[int, ...] = (presence_indices,)
    else:
        assert isinstance(presence_indices, tuple)
        pres_t = tuple(int(x) for x in presence_indices)
    assert isinstance(fields, tuple)
    kind_s = (
        kind
        if isinstance(kind, str)
        else ("table" if issubclass(model_cls, (Table, TypeTable)) else "model")
    )
    return model_cls, kind_s, bool(optional), pres_t, fields


def _validate_nested_plan_oids(node: tuple[object, ...], columns: tuple[ColumnDesc, ...]) -> None:
    model_cls, kind, _, presence_indices, fields = _unpack_nested_node(node)
    _check_nested_node_oids(model_cls, kind, presence_indices, fields, columns)
    for _, spec in fields:
        if (
            isinstance(spec, tuple)
            and spec
            and spec[0] != "include"
            and not isinstance(spec[0], int)
        ):
            _validate_nested_plan_oids(spec, columns)


def _eval_nested_field(spec: object, row: tuple[object, ...]) -> object:
    return compile_field_eval(spec, _unpack_nested_node, apply_field_post)(row)


def hydrate_nested_into(
    nested_plan: tuple[object, ...],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...] = (),
) -> list[object]:
    if not rows:
        return []
    if columns:
        _validate_nested_plan_oids(nested_plan, columns)
    hydrator = compile_nested_batch_hydrator(nested_plan, _unpack_nested_node, apply_field_post)
    return hydrator(rows)


def decode_sti_table_rows(
    table_cls: type[object],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
    *,
    col_decorators: tuple[Callable[[object], object] | None, ...] = (),
) -> list[object]:
    col_names = tuple(c.name for c in columns)
    out: list[object] = []
    for row in rows:
        if col_decorators:
            vals = tuple(
                fn(v) if (fn is not None and v is not None) else v
                for v, fn in zip(row, col_decorators, strict=True)
            )
        else:
            vals = row
        out.append(instantiate_table_from_dict(table_cls, dict(zip(col_names, vals, strict=True))))
    return out
