"""Hydration engine for `.into(...)` flat/nested DTOs, tuple post-processors, and STI tables."""

import dataclasses
from collections.abc import Callable
from datetime import timedelta
from enum import Enum

from pgdorm.enums import PgInfinity
from pgdorm.model import Interval, Table, TypeTable
from pgdorm.query._internal import compile_pydantic_dict_validator
from pgdorm.runtime._primitives._codecs_oids import oid_for_pg_type_name
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import coerce_jsonb_table_value
from pgdorm.runtime._primitives._wire_types import ColumnDesc

type _PostSpec = tuple[type[Enum] | None, object | None, bool, bool, str | None, str]


def _coerce_interval_post(val: object, interval_kind: str | None, label: str) -> object:
    if interval_kind == "timedelta" and isinstance(val, Interval):
        if val.months != 0:
            raise ValueError(
                f"Column {label!r} has non-zero months ({val.months}) and cannot convert to "
                "datetime.timedelta; annotate field as pg.Interval instead"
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
    val = _coerce_interval_post(val, interval_kind, label)
    proc = getattr(type_dec, "process_result_value", None) if type_dec is not None else None
    if callable(proc):
        val = proc(val)
    if enum_cls is not None and not isinstance(val, enum_cls):
        return enum_cls(val)
    return val


def instantiate_row_model(model_cls: type[object], values: dict[str, object]) -> object:
    """Instantiate a dataclass, NamedTuple, or Pydantic BaseModel from field dict."""
    if dataclasses.is_dataclass(model_cls):
        return model_cls(**values)
    fields = getattr(model_cls, "_fields", None)
    if fields is not None:
        return model_cls(*(values[f] for f in fields))
    validator = compile_pydantic_dict_validator(model_cls)
    if validator is not None:
        return validator.validate_python(values)
    return model_cls(**values)


def _set_table_col_slot(
    actual_cls: type[object], obj: object, cname: str, val: object, col_obj: object
) -> None:
    enum_cls = getattr(col_obj, "enum_type", None)
    if val is not None and enum_cls is not None and not isinstance(val, enum_cls):
        val = enum_cls(val)
    slot_name = getattr(col_obj, "_slot_name", None) or f"_col_{cname}"
    desc = getattr(actual_cls, slot_name, None)
    if desc is not None:
        desc.__set__(obj, val)


def instantiate_table_from_dict(table_cls: type[object], values: dict[str, object]) -> object:
    """Hydrate a Table, STI variant, or TypeTable instance from a column-value dict."""
    if isinstance(table_cls, type) and issubclass(table_cls, TypeTable):
        pk_cols: tuple[str, ...] = getattr(table_cls, "__pg_pk_order__", ())
        pk_val = (
            values[pk_cols[0]] if pk_cols and pk_cols[0] in values else next(iter(values.values()))
        )
        return table_cls(pk_val)
    actual_cls = resolve_sti_class(table_cls, values)
    obj = object.__new__(actual_cls)
    pg_cols: dict[str, object] = getattr(actual_cls, "__pg_columns__", {})
    col_bits: dict[str, int] = getattr(actual_cls, "__pg_col_bits__", {})
    supplied = 0
    for cname, val in values.items():
        if cname == "xmin":
            desc = getattr(actual_cls, "_pg_xmin", None)
            if desc is not None:
                desc.__set__(obj, val)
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
    s_desc = getattr(cls, "_pg_supplied_mask", None)
    if s_desc is not None:
        s_desc.__set__(obj, supplied)
    o_desc = getattr(cls, "_pg_omitted_mask", None)
    if o_desc is not None:
        o_desc.__set__(obj, omitted)
    if not has_xmin:
        x_desc = getattr(cls, "_pg_xmin", None)
        if x_desc is not None:
            x_desc.__set__(obj, None)


def _match_variant(
    variants: dict[object, type[object]], disc_val: object, enum_cls: type[object] | None
) -> type[object] | None:
    if disc_val in variants:
        return variants[disc_val]
    if enum_cls is not None and disc_val is not None:
        return variants.get(enum_cls(disc_val))
    return None


def resolve_sti_class(table_cls: type[object], values: dict[str, object]) -> type[object]:
    """Resolve concrete STI variant subclass when hydrating a polymorphic Table root."""
    variants: dict[object, type[object]] = getattr(table_cls, "__pg_variants__", {})
    if not variants:
        return table_cls
    pg_cols: dict[str, object] = getattr(table_cls, "__pg_columns__", {})
    for cname, col_obj in pg_cols.items():
        if not getattr(col_obj, "is_discriminator", False) or cname not in values:
            continue
        matched = _match_variant(variants, values[cname], getattr(col_obj, "enum_type", None))
        if matched is not None:
            return matched
    return table_cls


def hydrate_flat_into(
    plan: tuple[type[object], dict[str, _PostSpec | None]],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...],
) -> list[object]:
    model_cls, post_map = plan
    col_names = tuple(c.name for c in columns)
    posts = tuple(post_map.get(cn) for cn in col_names)
    out: list[object] = []
    for r in rows:
        vals = {cn: apply_field_post(v, ps) for cn, v, ps in zip(col_names, r, posts, strict=True)}
        out.append(instantiate_row_model(model_cls, vals))
    return out


def hydrate_tuple_post(
    posts: tuple[_PostSpec | None, ...],
    rows: list[tuple[object, ...]],
) -> list[object]:
    out: list[object] = []
    for r in rows:
        out.append(tuple(apply_field_post(v, ps) for v, ps in zip(r, posts, strict=True)))
    return out


def _hydrate_include_vals(
    vals: dict[str, object],
    col_names: tuple[str, ...],
    elem_cls: type[object],
) -> object:
    if elem_cls is tuple:
        return tuple(vals[cn] for cn in col_names)
    if isinstance(elem_cls, type) and issubclass(elem_cls, (Table, TypeTable)):
        return instantiate_table_from_dict(elem_cls, vals)
    return instantiate_row_model(elem_cls, vals)


def _hydrate_jsonb_include_entry(
    entry: object,
    col_names: tuple[str, ...],
    post_specs: tuple[_PostSpec | None, ...],
    elem_cls: type[object],
) -> object:
    pg_cols: dict[str, object] = getattr(elem_cls, "__pg_columns__", {})
    if isinstance(entry, dict):
        vals = {
            cn: apply_field_post(
                coerce_jsonb_table_value(entry.get(cn), pg_cols.get(cn)),
                post_specs[i] if i < len(post_specs) else None,
            )
            for i, cn in enumerate(col_names)
        }
        return _hydrate_include_vals(vals, col_names, elem_cls)
    if isinstance(entry, list):
        vals = {
            cn: apply_field_post(
                coerce_jsonb_table_value(entry[i] if i < len(entry) else None, pg_cols.get(cn)),
                post_specs[i] if i < len(post_specs) else None,
            )
            for i, cn in enumerate(col_names)
        }
        return _hydrate_include_vals(vals, col_names, elem_cls)
    return entry


def _eval_columnar_include(
    col_indices: tuple[int, ...],
    col_names: tuple[str, ...],
    post_specs: tuple[_PostSpec | None, ...],
    elem_cls: type[object],
    row: tuple[object, ...],
) -> list[object]:
    arrays = [row[ci] if isinstance(row[ci], list) else [] for ci in col_indices]
    if not arrays or not arrays[0]:
        return []
    out: list[object] = []
    for raw_tuple in zip(*arrays, strict=True):
        if len(col_names) == len(raw_tuple):
            vals = {
                cn: apply_field_post(v, post_specs[i] if i < len(post_specs) else None)
                for i, (cn, v) in enumerate(zip(col_names, raw_tuple, strict=True))
            }
            out.append(_hydrate_include_vals(vals, col_names, elem_cls))
        else:
            out.append(raw_tuple)
    return out


def _eval_include_slot(inc: object, row: tuple[object, ...]) -> list[object] | tuple[object, ...]:
    col_indices: tuple[int, ...] = getattr(inc, "col_indices", ())
    as_tuple = bool(getattr(inc, "as_tuple", False))
    if not col_indices:
        return () if as_tuple else []
    col_names: tuple[str, ...] = getattr(inc, "col_names", ())
    elem_cls: type[object] = getattr(inc, "elem_cls", object)
    is_jsonb = bool(getattr(inc, "is_jsonb_rows", False))
    post_specs: tuple[_PostSpec | None, ...] = getattr(inc, "post_specs", ())
    if is_jsonb:
        raw_val = row[col_indices[0]]
        items = (
            [
                _hydrate_jsonb_include_entry(entry, col_names, post_specs, elem_cls)
                for entry in raw_val
                if entry is not None
            ]
            if isinstance(raw_val, list)
            else []
        )
    elif len(col_indices) > 1 or (col_names and elem_cls is not object):
        items = _eval_columnar_include(col_indices, col_names, post_specs, elem_cls, row)
    else:
        raw_val = row[col_indices[0]]
        p0 = post_specs[0] if post_specs else None
        items = [apply_field_post(v, p0) for v in raw_val] if isinstance(raw_val, list) else []
    return tuple(items) if as_tuple else items


_NESTED_COMPAT_GROUPS: tuple[frozenset[int], ...] = (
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


def _nested_oids_ok(expected_oid: int, live_oid: int) -> bool:
    if expected_oid == 0 or live_oid in (0, expected_oid):
        return True
    if live_oid >= 16384 or expected_oid >= 16384:
        return True
    return any(expected_oid in g and live_oid in g for g in _NESTED_COMPAT_GROUPS)


def _check_nested_col_oid(
    model_cls: type[object], fname: str, col_obj: object, live_oid: int
) -> None:
    if col_obj is None or getattr(col_obj, "type_decorator", None) is not None:
        return
    pg_type = getattr(col_obj, "pg_type", None)
    if not isinstance(pg_type, str) or not pg_type:
        return
    exp = oid_for_pg_type_name(pg_type)
    if not _nested_oids_ok(exp, live_oid):
        raise ValueError(
            f'Schema drift hydrating column "{fname}" on {model_cls.__name__}: '
            f"expected {pg_type} (OID {exp}), got OID {live_oid}"
        )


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
    pg_cols: dict[str, object] = getattr(model_cls, "__pg_columns__", {})
    for fname, spec in fields:
        idx = _field_col_idx(spec)
        if idx is not None and idx < len(columns):
            _check_nested_col_oid(model_cls, fname, pg_cols.get(fname), columns[idx].type_oid)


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
    pres_t = (presence_indices,) if isinstance(presence_indices, int) else tuple(presence_indices)  # ty: ignore[invalid-argument-type]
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
    if isinstance(spec, int):
        return row[spec]
    if isinstance(spec, tuple) and spec:
        if spec[0] == "include":
            return _eval_include_slot(spec[1], row)
        if isinstance(spec[0], int):
            post: _PostSpec = spec[1:]
            return apply_field_post(row[spec[0]], post)
        return _eval_nested_node(spec, row)
    return None


def _eval_nested_node(node: tuple[object, ...], row: tuple[object, ...]) -> object:
    model_cls, kind, optional, presence_indices, fields = _unpack_nested_node(node)
    if presence_indices and all(row[i] is None for i in presence_indices):
        if optional:
            return None
        if kind == "table":
            lbl = "TypeTable" if issubclass(model_cls, TypeTable) else "table"
            raise ValueError(
                f"Non-optional nested {lbl} field {model_cls.__name__} received all-NULL columns"
            )
    vals = {fname: _eval_nested_field(spec, row) for fname, spec in fields}
    if optional and kind != "table" and vals and all(v is None for v in vals.values()):
        return None
    if kind == "table":
        return instantiate_table_from_dict(model_cls, vals)
    return instantiate_row_model(model_cls, vals)


def hydrate_nested_into(
    nested_plan: tuple[object, ...],
    rows: list[tuple[object, ...]],
    columns: tuple[ColumnDesc, ...] = (),
) -> list[object]:
    if not rows:
        return []
    if columns:
        _validate_nested_plan_oids(nested_plan, columns)
    return [_eval_nested_node(nested_plan, r) for r in rows]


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
