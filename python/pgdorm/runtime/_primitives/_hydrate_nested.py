"""Compile-time cached tuple-plan hydrators with pre-bound slot setters and trusted BaseModel."""

import dataclasses
from collections.abc import Callable
from enum import Enum
from functools import lru_cache

from pgdorm.model import Table, TypeTable
from pgdorm.query._internal import compile_pydantic_dict_validator
from pgdorm.runtime._primitives._hydrate_jsonb_coerce import coerce_jsonb_table_value

type _Row = tuple[object, ...]
type _PostSpec = tuple[type[Enum] | None, object | None, bool, bool, str | None, str]
type _PostFn = Callable[[object, _PostSpec | None], object]
type _EvalFn = Callable[[_Row], object]
type _SetterFn = Callable[[object, object], None]
type _ItemCtor = Callable[[_Row], object]
type _UnpackFn = Callable[
    [tuple[object, ...]],
    tuple[type[object], str, bool, tuple[int, ...], tuple[tuple[str, object], ...]],
]


def _pydantic_key_map(
    model_cls: type[object], field_names: tuple[str, ...]
) -> tuple[str, ...] | None:
    model_fields = getattr(model_cls, "model_fields", {})
    key_to_py: dict[str, str] = {}
    for py_name, info in model_fields.items():
        if getattr(info, "metadata", ()):
            return None
        alias = getattr(info, "alias", None)
        col_key = alias if isinstance(alias, str) and alias else py_name
        key_to_py[col_key] = py_name
    if len(field_names) != len(key_to_py) or any(fn not in key_to_py for fn in field_names):
        return None
    return tuple(key_to_py[fn] for fn in field_names)


def _is_trusted_pydantic_model(
    model_cls: type[object], field_names: tuple[str, ...]
) -> tuple[str, ...] | None:
    """Return ordered Python field names if `model_cls` is safe for trusted `BaseModel.__new__`."""
    if not hasattr(model_cls, "model_fields"):
        return None
    try:
        from pydantic import BaseModel, RootModel  # noqa: PLC0415
    except ImportError:  # pragma: no cover
        return None
    is_plain_bm = (
        issubclass(model_cls, BaseModel)
        and not issubclass(model_cls, RootModel)
        and model_cls.__init__ is BaseModel.__init__
        and model_cls.model_post_init is BaseModel.model_post_init
    )
    if not is_plain_bm:
        return None
    decs = getattr(model_cls, "__pydantic_decorators__", None)
    has_validators = decs is not None and bool(
        decs.field_validators or decs.model_validators or decs.root_validators
    )
    if has_validators or getattr(model_cls, "__private_attributes__", None):
        return None
    return _pydantic_key_map(model_cls, field_names)


def _build_trusted_pydantic_ctor(model_cls: type[object], py_names: tuple[str, ...]) -> _ItemCtor:
    _new = object.__new__
    obj_setattr = object.__setattr__
    d_fields = getattr(model_cls, "__pydantic_fields_set__", None)
    d_extra = getattr(model_cls, "__pydantic_extra__", None)
    d_priv = getattr(model_cls, "__pydantic_private__", None)
    assert d_fields is not None
    assert d_extra is not None
    assert d_priv is not None
    set_fields: _SetterFn = d_fields.__set__
    set_extra: _SetterFn = d_extra.__set__
    set_priv: _SetterFn = d_priv.__set__
    fields_base = frozenset(py_names)

    def _ctor(vals: _Row) -> object:
        obj = _new(model_cls)
        obj_setattr(obj, "__dict__", dict(zip(py_names, vals, strict=True)))
        set_fields(obj, set(fields_base))
        set_extra(obj, None)
        set_priv(obj, None)
        return obj

    return _ctor


def _build_slotted_dc_ctor(
    model_cls: type[object], field_names: tuple[str, ...]
) -> _ItemCtor | None:
    if (
        not dataclasses.is_dataclass(model_cls)
        or hasattr(model_cls, "__post_init__")
        or not hasattr(model_cls, "__slots__")
    ):
        return None
    dc_fields = tuple(f.name for f in dataclasses.fields(model_cls) if f.init)
    if len(dc_fields) != len(field_names) or set(dc_fields) != set(field_names):
        return None
    setters: list[_SetterFn] = []
    for fn in field_names:
        desc = getattr(model_cls, fn, None)
        if not hasattr(desc, "__set__"):
            return None
        setters.append(desc.__set__)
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
    pg_cols: dict[str, object] = getattr(actual_cls, "__pg_columns__", {})
    col_bits: dict[str, int] = getattr(actual_cls, "__pg_col_bits__", {})
    supplied = 0
    has_xmin = False
    slot_ops: list[tuple[int, _SetterFn, type[object] | None]] = []
    for idx, cname in enumerate(field_names):
        if cname == "xmin":
            has_xmin = True
            if (x_desc := getattr(actual_cls, "_pg_xmin", None)) is not None:
                slot_ops.append((idx, x_desc.__set__, None))
            continue
        col_obj = pg_cols.get(cname)
        if col_obj is None:
            continue
        supplied |= col_bits.get(cname, 0)
        slot_name = getattr(col_obj, "_slot_name", None) or f"_col_{cname}"
        if (desc := getattr(actual_cls, slot_name, None)) is not None:
            slot_ops.append((idx, desc.__set__, getattr(col_obj, "enum_type", None)))
    return tuple(slot_ops), supplied, has_xmin


def _collect_table_meta_inits(
    actual_cls: type[object], supplied: int, has_xmin: bool
) -> tuple[tuple[_SetterFn, object], ...]:
    col_bits: dict[str, int] = getattr(actual_cls, "__pg_col_bits__", {})
    all_mask = sum(col_bits.values())
    meta_inits: list[tuple[_SetterFn, object]] = []
    if (s_desc := getattr(actual_cls, "_pg_supplied_mask", None)) is not None:
        meta_inits.append((s_desc.__set__, supplied))
    if (o_desc := getattr(actual_cls, "_pg_omitted_mask", None)) is not None:
        meta_inits.append((o_desc.__set__, all_mask ^ supplied))
    if not has_xmin and (x_desc := getattr(actual_cls, "_pg_xmin", None)) is not None:
        meta_inits.append((x_desc.__set__, None))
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
    pg_cols: dict[str, object] = getattr(table_cls, "__pg_columns__", {})
    for idx, cname in enumerate(field_names):
        col_obj = pg_cols.get(cname)
        if col_obj is not None and getattr(col_obj, "is_discriminator", False):
            return idx, getattr(col_obj, "enum_type", None)
    return None


def _build_table_ctor(table_cls: type[object], field_names: tuple[str, ...]) -> _ItemCtor:
    if issubclass(table_cls, TypeTable):
        pk_cols: tuple[str, ...] = getattr(table_cls, "__pg_pk_order__", ())
        pk_idx = field_names.index(pk_cols[0]) if pk_cols and pk_cols[0] in field_names else 0
        return lambda vals: table_cls(vals[pk_idx])
    variants: dict[object, type[object]] = getattr(table_cls, "__pg_variants__", {})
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


def _build_non_table_ctor(model_cls: type[object], field_names: tuple[str, ...]) -> _ItemCtor:
    if (slotted := _build_slotted_dc_ctor(model_cls, field_names)) is not None:
        return slotted
    if dataclasses.is_dataclass(model_cls):
        return lambda vals: model_cls(**dict(zip(field_names, vals, strict=True)))
    nt_fields: tuple[str, ...] | None = getattr(model_cls, "_fields", None)
    if nt_fields is not None:
        order = tuple(field_names.index(f) for f in nt_fields)
        return lambda vals: model_cls(*(vals[i] for i in order))
    if (py_names := _is_trusted_pydantic_model(model_cls, field_names)) is not None:
        return _build_trusted_pydantic_ctor(model_cls, py_names)
    validator = compile_pydantic_dict_validator(model_cls)
    if validator is not None:
        validate = validator.validate_python
        return lambda vals: validate(dict(zip(field_names, vals, strict=True)))
    return lambda vals: model_cls(**dict(zip(field_names, vals, strict=True)))


def _build_model_ctor(model_cls: type[object], field_names: tuple[str, ...]) -> _ItemCtor:
    if model_cls is tuple:
        return lambda vals: vals
    if isinstance(model_cls, type) and issubclass(model_cls, (Table, TypeTable)):
        return _build_table_ctor(model_cls, field_names)
    return _build_non_table_ctor(model_cls, field_names)


def _compile_jsonb_include(
    col_idx: int,
    col_names: tuple[str, ...],
    post_specs: tuple[_PostSpec | None, ...],
    elem_cls: type[object],
    as_tuple: bool,
    apply_post: _PostFn,
) -> _EvalFn:
    pg_cols: dict[str, object] = getattr(elem_cls, "__pg_columns__", {})
    col_objs = tuple(pg_cols.get(cn) for cn in col_names)
    posts = tuple(post_specs[i] if i < len(post_specs) else None for i in range(len(col_names)))
    ctor = _build_model_ctor(elem_cls, col_names)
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


def _compile_columnar_include(
    col_indices: tuple[int, ...],
    col_names: tuple[str, ...],
    post_specs: tuple[_PostSpec | None, ...],
    elem_cls: type[object],
    as_tuple: bool,
    apply_post: _PostFn,
) -> _EvalFn:
    if len(col_names) != len(col_indices):
        return _make_raw_columnar_eval(col_indices, as_tuple)
    posts = tuple(post_specs[i] if i < len(post_specs) else None for i in range(len(col_names)))
    ctor = _build_model_ctor(elem_cls, col_names)
    row_fn: _ItemCtor = (
        (lambda rt: ctor(tuple(apply_post(v, ps) for v, ps in zip(rt, posts, strict=True))))
        if any(p is not None for p in posts)
        else ctor
    )

    def _eval(row: _Row) -> list[object] | tuple[object, ...]:
        arrs = _extract_col_arrays(row, col_indices)
        if not arrs or not arrs[0]:
            return () if as_tuple else []
        items = [row_fn(rt) for rt in zip(*arrs, strict=True)]
        return tuple(items) if as_tuple else items

    return _eval


def compile_include_eval(inc: object, apply_post: _PostFn) -> _EvalFn:
    """Compile a pre-bound evaluator for a single `NestedIncludeSlot`."""
    col_indices: tuple[int, ...] = getattr(inc, "col_indices", ())
    as_tuple = bool(getattr(inc, "as_tuple", False))
    if not col_indices:
        return (lambda _row: ()) if as_tuple else (lambda _row: [])
    col_names: tuple[str, ...] = getattr(inc, "col_names", ())
    elem_cls: type[object] = getattr(inc, "elem_cls", object)
    post_specs: tuple[_PostSpec | None, ...] = getattr(inc, "post_specs", ())
    if bool(getattr(inc, "is_jsonb_rows", False)):
        return _compile_jsonb_include(
            col_indices[0], col_names, post_specs, elem_cls, as_tuple, apply_post
        )
    if len(col_indices) > 1 or (col_names and elem_cls is not object):
        return _compile_columnar_include(
            col_indices, col_names, post_specs, elem_cls, as_tuple, apply_post
        )
    c0 = col_indices[0]
    p0 = post_specs[0] if post_specs else None

    def _eval_scalar(row: _Row) -> list[object] | tuple[object, ...]:
        raw = row[c0]
        items = [apply_post(v, p0) for v in raw] if isinstance(raw, list) else []
        return tuple(items) if as_tuple else items

    return _eval_scalar


def compile_field_eval(spec: object, unpack_fn: _UnpackFn, apply_post: _PostFn) -> _EvalFn:
    """Compile a pre-bound evaluator for a single nested plan field specification."""
    if isinstance(spec, int):
        idx = spec
        return lambda row: row[idx]
    if isinstance(spec, tuple) and spec:
        if spec[0] == "include":
            return compile_include_eval(spec[1], apply_post)
        if isinstance(spec[0], int):
            idx = spec[0]
            post: _PostSpec = spec[1:]
            return lambda row: apply_post(row[idx], post)
        return _compile_node(spec, unpack_fn, apply_post)
    return lambda _row: None


def _make_presence_guard(model_cls: type[object], optional: bool) -> Callable[[], object]:
    if optional:
        return lambda: None
    err_lbl = "TypeTable" if issubclass(model_cls, TypeTable) else "table"
    err_msg = f"Non-optional nested {err_lbl} field {model_cls.__name__} received all-NULL columns"

    def _raise_null() -> object:
        raise ValueError(err_msg)

    return _raise_null


def _compile_node(node: tuple[object, ...], unpack_fn: _UnpackFn, apply_post: _PostFn) -> _EvalFn:
    model_cls, kind, optional, presence_indices, fields = unpack_fn(node)
    field_names = tuple(fn for fn, _ in fields)
    field_evals = tuple(compile_field_eval(spec, unpack_fn, apply_post) for _, spec in fields)
    ctor = (
        _build_table_ctor(model_cls, field_names)
        if kind == "table"
        else _build_model_ctor(model_cls, field_names)
    )
    check_all_none_vals = optional and kind != "table" and bool(field_evals)
    on_all_null = (
        _make_presence_guard(model_cls, optional)
        if presence_indices and (optional or kind == "table")
        else None
    )

    def _eval(row: _Row) -> object:
        if on_all_null is not None and all(row[i] is None for i in presence_indices):
            return on_all_null()
        vals = tuple(ev(row) for ev in field_evals)
        if check_all_none_vals and all(v is None for v in vals):
            return None
        return ctor(vals)

    return _eval


@lru_cache(maxsize=512)
def _cached_compile_nested(
    nested_plan: tuple[object, ...], unpack_fn: _UnpackFn, apply_post: _PostFn
) -> _EvalFn:
    return _compile_node(nested_plan, unpack_fn, apply_post)


def compile_nested_hydrator(
    nested_plan: tuple[object, ...], unpack_fn: _UnpackFn, apply_post: _PostFn
) -> _EvalFn:
    """Return a cached compiled hydrator closure for `nested_plan`."""
    try:
        return _cached_compile_nested(nested_plan, unpack_fn, apply_post)
    except TypeError:
        return _compile_node(nested_plan, unpack_fn, apply_post)
