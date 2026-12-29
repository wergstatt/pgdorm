"""Compile-time cached tuple-plan hydrators with pre-bound slot setters and batch Pydantic."""

import dataclasses
from collections.abc import Callable
from enum import Enum
from functools import lru_cache
from operator import itemgetter
from typing import Protocol, runtime_checkable

from pgdorm.model import Table, TableInfo, TypeTable
from pgdorm.query._internal import (
    compile_pydantic_dict_validator,
    compile_pydantic_list_validator,
    is_pydantic_row_model,
)
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import (
    coerce_jsonb_table_value,
    find_slot_setter,
    require_slot_setter,
)

type _Row = tuple[object, ...]
type _PostSpec = tuple[type[Enum] | None, object | None, bool, bool, str | None, str]
type _PostFn = Callable[[object, _PostSpec | None], object]
type _EvalFn = Callable[[_Row], object]
type _BatchEvalFn = Callable[[list[_Row]], list[object]]
type _SetterFn = Callable[[object, object], None]
type _ItemCtor = Callable[[_Row], object]
type _UnpackFn = Callable[
    [tuple[object, ...]],
    tuple[type[object], str, bool, tuple[int, ...], tuple[tuple[str, object], ...]],
]


@runtime_checkable
class _HasNamedTupleFields(Protocol):
    _fields: tuple[str, ...]


@runtime_checkable
class _IncludeSlotProto(Protocol):
    col_indices: tuple[int, ...]
    as_tuple: bool
    col_names: tuple[str, ...]
    elem_cls: type[object]
    post_specs: tuple[_PostSpec | None, ...]
    is_jsonb_rows: bool


def _build_slotted_dc_ctor(
    model_cls: type[object], field_names: tuple[str, ...]
) -> _ItemCtor | None:
    if (
        not dataclasses.is_dataclass(model_cls)
        or hasattr(model_cls, "__post_init__")
        or hasattr(model_cls, "__pydantic_core_schema__")
        or not hasattr(model_cls, "__slots__")
    ):
        return None
    dc_fields = tuple(f.name for f in dataclasses.fields(model_cls) if f.init)
    if len(dc_fields) != len(field_names) or set(dc_fields) != set(field_names):
        return None
    setters: list[_SetterFn] = []
    for fn in field_names:
        setter = find_slot_setter(model_cls, fn)
        if setter is None:
            return None
        setters.append(setter)
    _new = model_cls.__new__
    setters_t = tuple(setters)

    def _ctor(vals: _Row) -> object:
        obj = _new(model_cls)
        for setter, v in zip(setters_t, vals, strict=True):
            setter(obj, v)
        return obj

    return _ctor


def _collect_table_slot_ops(
    actual_cls: type[object], field_names: tuple[str, ...]
) -> tuple[tuple[tuple[int, _SetterFn, type[object] | None], ...], int, bool]:
    meta = TableInfo.try_of(actual_cls)
    pg_cols = meta.columns if meta is not None else {}
    col_bits = meta.col_bits if meta is not None else {}
    supplied = 0
    has_xmin = False
    slot_ops: list[tuple[int, _SetterFn, type[object] | None]] = []
    for idx, cname in enumerate(field_names):
        if cname == "xmin":
            has_xmin = True
            if issubclass(actual_cls, Table):
                slot_ops.append((idx, require_slot_setter(actual_cls, "_pg_xmin"), None))
            continue
        col_obj = pg_cols.get(cname)
        if col_obj is None:
            continue
        supplied |= col_bits.get(cname, 0)
        slot_name = col_obj._slot_name or f"_col_{cname}"
        setter = find_slot_setter(actual_cls, slot_name)
        if setter is not None:
            slot_ops.append((idx, setter, col_obj.enum_type))
    return tuple(slot_ops), supplied, has_xmin


def _collect_table_meta_inits(
    actual_cls: type[object], supplied: int, has_xmin: bool
) -> tuple[tuple[_SetterFn, object], ...]:
    if not issubclass(actual_cls, Table):
        return ()
    meta = TableInfo.try_of(actual_cls)
    all_mask = sum(meta.col_bits.values()) if meta is not None else 0
    meta_inits: list[tuple[_SetterFn, object]] = [
        (require_slot_setter(actual_cls, "_pg_supplied_mask"), supplied),
        (require_slot_setter(actual_cls, "_pg_omitted_mask"), all_mask ^ supplied),
    ]
    if not has_xmin:
        meta_inits.append((require_slot_setter(actual_cls, "_pg_xmin"), None))
    return tuple(meta_inits)


def _build_single_table_ctor(actual_cls: type[object], field_names: tuple[str, ...]) -> _ItemCtor:
    ops_t, supplied, has_xmin = _collect_table_slot_ops(actual_cls, field_names)
    meta_t = _collect_table_meta_inits(actual_cls, supplied, has_xmin)
    _new = object.__new__

    def _ctor(vals: _Row) -> object:
        obj = _new(actual_cls)
        for init_fn, init_val in meta_t:
            init_fn(obj, init_val)
        for idx, setter, enum_cls in ops_t:
            v = vals[idx]
            if v is not None and enum_cls is not None and not isinstance(v, enum_cls):
                v = enum_cls(v)
            setter(obj, v)
        return obj

    return _ctor


def _find_sti_discriminator(
    table_cls: type[object], field_names: tuple[str, ...]
) -> tuple[int, type[object] | None] | None:
    meta = TableInfo.try_of(table_cls)
    pg_cols = meta.columns if meta is not None else {}
    for idx, cname in enumerate(field_names):
        col_obj = pg_cols.get(cname)
        if col_obj is not None and col_obj.is_discriminator:
            return idx, col_obj.enum_type
    return None


def _build_table_ctor(table_cls: type[object], field_names: tuple[str, ...]) -> _ItemCtor:
    meta = TableInfo.try_of(table_cls)
    if issubclass(table_cls, TypeTable):
        pk_cols = meta.pk_order if meta is not None else ()
        pk_idx = field_names.index(pk_cols[0]) if pk_cols and pk_cols[0] in field_names else 0
        return lambda vals: table_cls(vals[pk_idx])
    variants = meta.variants if meta is not None else {}
    if not variants:
        return _build_single_table_ctor(table_cls, field_names)
    disc_info = _find_sti_discriminator(table_cls, field_names)
    base_ctor = _build_single_table_ctor(table_cls, field_names)
    if disc_info is None:
        return base_ctor
    d_idx, disc_enum = disc_info
    var_ctors: dict[object, _ItemCtor] = {
        k: _build_single_table_ctor(vcls, field_names) for k, vcls in variants.items()
    }

    def _sti_ctor(vals: _Row) -> object:
        dv = vals[d_idx]
        ctor = var_ctors.get(dv)
        if ctor is None and disc_enum is not None and dv is not None:
            ctor = var_ctors.get(disc_enum(dv))
        return (ctor or base_ctor)(vals)

    return _sti_ctor


def _build_non_table_ctor(
    model_cls: type[object], field_names: tuple[str, ...], *, as_pydantic_dict: bool = False
) -> _ItemCtor:
    if (slotted := _build_slotted_dc_ctor(model_cls, field_names)) is not None:
        return slotted
    if dataclasses.is_dataclass(model_cls):
        return lambda vals: model_cls(**dict(zip(field_names, vals, strict=True)))
    if isinstance(model_cls, _HasNamedTupleFields):
        order = tuple(field_names.index(f) for f in model_cls._fields)
        return lambda vals: model_cls(*(vals[i] for i in order))
    if as_pydantic_dict and is_pydantic_row_model(model_cls):
        return lambda vals: dict(zip(field_names, vals, strict=True))
    validator = compile_pydantic_dict_validator(model_cls)
    if validator is not None:
        validate = validator.validate_python
        return lambda vals: validate(
            dict(zip(field_names, vals, strict=True)), by_alias=True, by_name=True
        )
    return lambda vals: model_cls(**dict(zip(field_names, vals, strict=True)))


def _build_model_ctor(
    model_cls: type[object], field_names: tuple[str, ...], *, as_pydantic_dict: bool = False
) -> _ItemCtor:
    if model_cls is tuple:
        return lambda vals: vals
    if isinstance(model_cls, type) and issubclass(model_cls, (Table, TypeTable)):
        return _build_table_ctor(model_cls, field_names)
    return _build_non_table_ctor(model_cls, field_names, as_pydantic_dict=as_pydantic_dict)


def _compile_jsonb_include(
    col_idx: int,
    col_names: tuple[str, ...],
    post_specs: tuple[_PostSpec | None, ...],
    elem_cls: type[object],
    as_tuple: bool,
    apply_post: _PostFn,
    *,
    as_pydantic_dict: bool = False,
) -> _EvalFn:
    meta = TableInfo.try_of(elem_cls)
    pg_cols = meta.columns if meta is not None else {}
    col_objs = tuple(pg_cols.get(cn) for cn in col_names)
    posts = tuple(post_specs[i] if i < len(post_specs) else None for i in range(len(col_names)))
    ctor = _build_model_ctor(elem_cls, col_names, as_pydantic_dict=as_pydantic_dict)
    col_specs = tuple(zip(col_names, col_objs, posts, strict=True))

    def _hydrate_entry(entry: object) -> object:
        if isinstance(entry, dict):
            vals = tuple(
                apply_post(coerce_jsonb_table_value(entry.get(cn), co), ps)
                for cn, co, ps in col_specs
            )
            return ctor(vals)
        if isinstance(entry, list):
            n_entry = len(entry)
            vals = tuple(
                apply_post(coerce_jsonb_table_value(entry[i] if i < n_entry else None, co), ps)
                for i, (_, co, ps) in enumerate(col_specs)
            )
            return ctor(vals)
        return entry

    def _eval(row: _Row) -> list[object] | tuple[object, ...]:
        raw_val = row[col_idx]
        items = (
            [_hydrate_entry(e) for e in raw_val if e is not None]
            if isinstance(raw_val, list)
            else []
        )
        return tuple(items) if as_tuple else items

    return _eval


def _extract_col_arrays(row: _Row, col_indices: tuple[int, ...]) -> list[list[object]]:
    return [val if isinstance((val := row[ci]), list) else [] for ci in col_indices]


def _make_raw_columnar_eval(col_indices: tuple[int, ...], as_tuple: bool) -> _EvalFn:
    def _eval(row: _Row) -> list[object] | tuple[object, ...]:
        arrs = _extract_col_arrays(row, col_indices)
        items: list[object] = list(zip(*arrs, strict=True)) if arrs and arrs[0] else []
        return tuple(items) if as_tuple else items

    return _eval


def _make_batch_pyd_columnar_eval(
    col_indices: tuple[int, ...],
    col_names: tuple[str, ...],
    posts: tuple[_PostSpec | None, ...],
    *,
    has_posts: bool,
    as_tuple: bool,
    apply_post: _PostFn,
    validate_batch: Callable[..., object],
) -> _EvalFn:
    def _build_dict(rt: tuple[object, ...]) -> dict[str, object]:
        if has_posts:
            return {cn: apply_post(v, ps) for cn, v, ps in zip(col_names, rt, posts, strict=True)}
        return dict(zip(col_names, rt, strict=True))

    def _eval(row: _Row) -> list[object] | tuple[object, ...]:
        arrs = _extract_col_arrays(row, col_indices)
        if not arrs or not arrs[0]:
            return () if as_tuple else []
        dicts = [_build_dict(rt) for rt in zip(*arrs, strict=True)]
        validated = validate_batch(dicts, by_alias=True, by_name=True)
        assert isinstance(validated, list)
        return tuple(validated) if as_tuple else validated

    return _eval


def _compile_columnar_include(
    col_indices: tuple[int, ...],
    col_names: tuple[str, ...],
    post_specs: tuple[_PostSpec | None, ...],
    elem_cls: type[object],
    as_tuple: bool,
    apply_post: _PostFn,
    *,
    as_pydantic_dict: bool = False,
) -> _EvalFn:
    if len(col_names) != len(col_indices):
        return _make_raw_columnar_eval(col_indices, as_tuple)
    posts = tuple(post_specs[i] if i < len(post_specs) else None for i in range(len(col_names)))
    has_posts = any(p is not None for p in posts)
    batch_pyd = None if as_pydantic_dict else compile_pydantic_list_validator(elem_cls)
    if batch_pyd is not None:
        return _make_batch_pyd_columnar_eval(
            col_indices,
            col_names,
            posts,
            has_posts=has_posts,
            as_tuple=as_tuple,
            apply_post=apply_post,
            validate_batch=batch_pyd.validate_python,
        )

    ctor = _build_model_ctor(elem_cls, col_names, as_pydantic_dict=as_pydantic_dict)
    row_fn: _ItemCtor = (
        (lambda rt: ctor(tuple(apply_post(v, ps) for v, ps in zip(rt, posts, strict=True))))
        if has_posts
        else ctor
    )

    def _eval(row: _Row) -> list[object] | tuple[object, ...]:
        arrs = _extract_col_arrays(row, col_indices)
        if not arrs or not arrs[0]:
            return () if as_tuple else []
        items = [row_fn(rt) for rt in zip(*arrs, strict=True)]
        return tuple(items) if as_tuple else items

    return _eval


def compile_include_eval(
    inc: object, apply_post: _PostFn, *, as_pydantic_dict: bool = False
) -> _EvalFn:
    """Compile a pre-bound evaluator for a single `NestedIncludeSlot`."""
    assert isinstance(inc, _IncludeSlotProto)
    col_indices = inc.col_indices
    as_tuple = bool(inc.as_tuple)
    if not col_indices:
        return (lambda _row: ()) if as_tuple else (lambda _row: [])
    col_names = inc.col_names
    elem_cls = inc.elem_cls
    post_specs = inc.post_specs
    if inc.is_jsonb_rows:
        return _compile_jsonb_include(
            col_indices[0],
            col_names,
            post_specs,
            elem_cls,
            as_tuple,
            apply_post,
            as_pydantic_dict=as_pydantic_dict,
        )
    if len(col_indices) > 1 or (col_names and elem_cls is not object):
        return _compile_columnar_include(
            col_indices,
            col_names,
            post_specs,
            elem_cls,
            as_tuple,
            apply_post,
            as_pydantic_dict=as_pydantic_dict,
        )
    c0 = col_indices[0]
    p0 = post_specs[0] if post_specs else None

    def _eval_scalar(row: _Row) -> list[object] | tuple[object, ...]:
        raw = row[c0]
        items = [apply_post(v, p0) for v in raw] if isinstance(raw, list) else []
        return tuple(items) if as_tuple else items

    return _eval_scalar


def compile_field_eval(
    spec: object,
    unpack_fn: _UnpackFn,
    apply_post: _PostFn,
    *,
    as_pydantic_dict: bool = False,
) -> _EvalFn:
    """Compile a pre-bound evaluator for a single nested plan field specification."""
    if isinstance(spec, int):
        return itemgetter(spec)
    if isinstance(spec, tuple) and spec:
        if spec[0] == "include":
            return compile_include_eval(spec[1], apply_post, as_pydantic_dict=as_pydantic_dict)
        if isinstance(spec[0], int):
            idx = spec[0]
            post: _PostSpec = spec[1:]
            return lambda row: apply_post(row[idx], post)
        return _compile_node(spec, unpack_fn, apply_post, as_pydantic_dict=as_pydantic_dict)
    return lambda _row: None


def _make_presence_guard(model_cls: type[object], optional: bool) -> Callable[[], object]:
    if optional:
        return lambda: None
    err_lbl = "TypeTable" if issubclass(model_cls, TypeTable) else "table"
    err_msg = f"Non-optional nested {err_lbl} field {model_cls.__name__} received all-NULL columns"

    def _raise_null() -> object:
        raise ValueError(err_msg)

    return _raise_null


def _build_plain_node_eval(
    plain_indices: list[int],
    presence_indices: tuple[int, ...],
    on_all_null: Callable[[], object] | None,
    check_all_none_vals: bool,
    ctor: _ItemCtor,
) -> _EvalFn:
    row_getter = itemgetter(plain_indices[0], plain_indices[1], *plain_indices[2:])

    def _eval_plain(row: _Row) -> object:
        if on_all_null is not None and all(row[i] is None for i in presence_indices):
            return on_all_null()
        vals = row_getter(row)
        if check_all_none_vals and all(v is None for v in vals):
            return None
        return ctor(vals)

    return _eval_plain


def _compile_node(
    node: tuple[object, ...],
    unpack_fn: _UnpackFn,
    apply_post: _PostFn,
    *,
    as_pydantic_dict: bool = False,
) -> _EvalFn:
    model_cls, kind, optional, presence_indices, fields = unpack_fn(node)
    field_names = tuple(fn for fn, _ in fields)
    ctor = (
        _build_table_ctor(model_cls, field_names)
        if kind == "table"
        else _build_model_ctor(model_cls, field_names, as_pydantic_dict=as_pydantic_dict)
    )
    check_all_none_vals = optional and kind != "table" and bool(fields)
    on_all_null = (
        _make_presence_guard(model_cls, optional)
        if presence_indices and (optional or kind == "table")
        else None
    )

    plain_indices = [spec for _, spec in fields if isinstance(spec, int)]
    if len(plain_indices) == len(fields) and len(plain_indices) >= 2:
        return _build_plain_node_eval(
            plain_indices, presence_indices, on_all_null, check_all_none_vals, ctor
        )

    child_as_dict = as_pydantic_dict and kind != "table" and is_pydantic_row_model(model_cls)
    field_evals = tuple(
        compile_field_eval(spec, unpack_fn, apply_post, as_pydantic_dict=child_as_dict)
        for _, spec in fields
    )

    def _eval(row: _Row) -> object:
        if on_all_null is not None and all(row[i] is None for i in presence_indices):
            return on_all_null()
        vals = tuple([ev(row) for ev in field_evals])
        if check_all_none_vals and all(v is None for v in vals):
            return None
        return ctor(vals)

    return _eval


def _compile_batch(
    nested_plan: tuple[object, ...], unpack_fn: _UnpackFn, apply_post: _PostFn
) -> _BatchEvalFn:
    model_cls, kind, optional, _, _ = unpack_fn(nested_plan)
    batch_val = (
        compile_pydantic_list_validator(model_cls) if kind != "table" and not optional else None
    )
    if batch_val is not None:
        dict_eval = _compile_node(nested_plan, unpack_fn, apply_post, as_pydantic_dict=True)
        validate_batch = batch_val.validate_python

        def _hydrate_pyd_batch(rows: list[_Row]) -> list[object]:
            validated = validate_batch([dict_eval(r) for r in rows], by_alias=True, by_name=True)
            assert isinstance(validated, list)
            return validated

        return _hydrate_pyd_batch

    row_eval = _compile_node(nested_plan, unpack_fn, apply_post)
    return lambda rows: [row_eval(r) for r in rows]


@lru_cache(maxsize=512)
def _cached_compile_nested_batch(
    nested_plan: tuple[object, ...], unpack_fn: _UnpackFn, apply_post: _PostFn
) -> _BatchEvalFn:
    return _compile_batch(nested_plan, unpack_fn, apply_post)


def compile_nested_batch_hydrator(
    nested_plan: tuple[object, ...], unpack_fn: _UnpackFn, apply_post: _PostFn
) -> _BatchEvalFn:
    """Return a cached compiled batch hydrator closure for `nested_plan`."""
    try:
        return _cached_compile_nested_batch(nested_plan, unpack_fn, apply_post)
    except TypeError:
        return _compile_batch(nested_plan, unpack_fn, apply_post)
