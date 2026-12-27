"""Pydantic v2 core-schema builders for `Table`, `Create[T]`, and `Patch[T]`."""

import re
from collections.abc import Callable, Mapping
from typing import Protocol

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema as cs

from pgdorm.model._expr import UNSET, Box, Interval, Point, Range
from pgdorm.model._fields import ColBase
from pgdorm.model._rules import table_info
from pgdorm.model._schema._dto_cache import create_fields_for, patch_meta_for


class _HasToDict(Protocol):
    def to_dict(self) -> dict[str, object]: ...


_NUMERIC_PG_RE = re.compile(r"^numeric\((\d+)(?:,(\d+))?\)$")
_SPECIAL_SER_PG_PREFIXES = ("point", "box", "interval")
_OMITTED_MASK_ATTR = "_pg_omitted_mask"


def _col_needs_slot_ser(col: ColBase) -> bool:
    pg_base = col.pg_type.rstrip("[]").removeprefix("custom:")
    return (
        pg_base in _SPECIAL_SER_PG_PREFIXES
        or pg_base.endswith("range")
        or col.py_type in (Range, Point, Box, Interval)
    )


def _base_col_schema(col: ColBase, handler: GetCoreSchemaHandler) -> cs.CoreSchema:
    if not col.pg_type.endswith("[]"):
        if col.max_length is not None:
            return cs.str_schema(max_length=col.max_length)
        if m := _NUMERIC_PG_RE.match(col.pg_type):
            prec = int(m.group(1))
            scale = int(m.group(2)) if m.group(2) is not None else None
            return cs.decimal_schema(max_digits=prec, decimal_places=scale)
    return handler.generate_schema(col.py_type)


def _col_core_schema(col: ColBase, handler: GetCoreSchemaHandler) -> cs.CoreSchema:
    inner = _base_col_schema(col, handler)
    return cs.nullable_schema(inner) if col.nullable else inner


def _typed_dict_field(col: ColBase, schema: cs.CoreSchema, *, required: bool) -> cs.TypedDictField:
    if col.comment is None:
        return cs.typed_dict_field(schema, required=required)
    return cs.typed_dict_field(
        schema,
        required=required,
        metadata={"pydantic_js_updates": {"description": col.comment}},
    )


def _typed_dict_schema(
    fields: dict[str, cs.TypedDictField],
    *,
    ref: str,
    title: str,
    comment: str | None,
) -> cs.TypedDictSchema:
    js_updates: dict[str, object] = (
        {"title": title} if comment is None else {"title": title, "description": comment}
    )
    return cs.typed_dict_schema(
        fields,
        extra_behavior="forbid",
        ref=ref,
        metadata={"pydantic_js_updates": js_updates},
    )


def _serialize_slot_val(val: object) -> object:
    if isinstance(val, Range):
        return {
            "lower": val.lower,
            "upper": val.upper,
            "lower_inc": val.lower_inc,
            "upper_inc": val.upper_inc,
            "empty": val.empty,
        }
    if isinstance(val, (Point, Box, Interval)):
        return str(val)
    if isinstance(val, list):
        return [_serialize_slot_val(item) for item in val]
    return val


def _redact_dump_dict(cols: Mapping[str, ColBase], data: dict[str, object]) -> dict[str, object]:
    return {
        k: (
            "<redacted>"
            if (cols.get(k) is not None and cols[k].secret and v is not None)
            else _serialize_slot_val(v)
        )
        for k, v in data.items()
    }


def _instantiate_validated_table(cls: type[object], data: dict[str, object]) -> object:
    meta = table_info(cls)
    if meta.inheritance is not None and meta.variants and meta.sti_root is None:
        disc_val = data.get(meta.inheritance.discriminator_col)
        if disc_val in meta.variants:
            vcls = meta.variants[disc_val]
            vcols = table_info(vcls).columns
            return vcls(**{k: v for k, v in data.items() if k in vcols})
    return cls(**data)


def _split_generated_inputs(
    cols: Mapping[str, ColBase],
    val: dict[str, object],
    *,
    is_json: bool,
) -> tuple[dict[str, object], dict[str, object]]:
    gen_vals: dict[str, object] = {}
    clean_in: dict[str, object] = {}
    for k, v in val.items():
        c = cols.get(k)
        if c is not None and c.generated is not None:
            if not is_json:
                raise ValueError(f"Cannot manually assign generated column '{k}'")
            gen_vals[k] = v
        else:
            clean_in[k] = v
    return clean_in, gen_vals


def _make_table_validator(
    cls: type[object],
) -> Callable[[dict[str, object], cs.ValidationInfo], object]:
    cols = table_info(cls).columns

    def _validate(val: dict[str, object], info: cs.ValidationInfo) -> object:
        is_json = info.mode == "json"
        clean_in, gen_vals = _split_generated_inputs(cols, val, is_json=is_json)
        inst = _instantiate_validated_table(cls, clean_in)
        for k, v in gen_vals.items():
            object.__setattr__(inst, cols[k]._slot_name, v)
        return inst

    return _validate


def _transform_cell(val: object, *, is_secret: bool, needs_special: bool) -> object:
    if val is None:
        return None
    if is_secret:
        return "<redacted>"
    return _serialize_slot_val(val) if needs_special else val


def _make_table_serializer(cls: type[object]) -> Callable[[object], dict[str, object]]:
    meta = table_info(cls)
    cols = meta.columns
    col_order = meta.column_order
    slot_specs = tuple(
        (cname, cols[cname]._slot_name, cols[cname].secret, _col_needs_slot_ser(cols[cname]))
        for cname in col_order
    )
    any_transform = any(sec or sp for _, _, sec, sp in slot_specs)
    can_fast_slot = not meta.variants and all(hasattr(cls, sn) for _, sn, _, _ in slot_specs)
    if not can_fast_slot:

        def _serialize_sti(inst: object) -> dict[str, object]:
            return {
                cn: _transform_cell(getattr(inst, sn, None), is_secret=sec, needs_special=sp)
                for cn, sn, sec, sp in slot_specs
            }

        return _serialize_sti

    omitted_get = getattr(cls, _OMITTED_MASK_ATTR).__get__
    if not any_transform:
        plain_pairs = tuple((cn, getattr(cls, sn).__get__) for cn, sn, _, _ in slot_specs)

        def _serialize_plain(inst: object) -> dict[str, object]:
            if omitted_get(inst) == 0:
                return {cn: get(inst) for cn, get in plain_pairs}
            return {cn: getattr(inst, sn, None) for cn, sn, _, _ in slot_specs}

        return _serialize_plain

    fast_specs = tuple((cn, getattr(cls, sn).__get__, sec, sp) for cn, sn, sec, sp in slot_specs)

    def _serialize_transformed(inst: object) -> dict[str, object]:
        if omitted_get(inst) == 0:
            return {
                cn: _transform_cell(get(inst), is_secret=sec, needs_special=sp)
                for cn, get, sec, sp in fast_specs
            }
        return {
            cn: _transform_cell(getattr(inst, sn, None), is_secret=sec, needs_special=sp)
            for cn, sn, sec, sp in slot_specs
        }

    return _serialize_transformed


def _is_col_input_required(col: ColBase, *, is_fixed_disc: bool) -> bool:
    return (
        not col.nullable
        and col.default is UNSET
        and col.default_factory is None
        and col.default_sql is None
        and not col.server_managed
        and col.generated is None
        and not col.is_public_id
        and not is_fixed_disc
    )


def _fixed_discriminator_col(cls: type[object]) -> str | None:
    meta = table_info(cls)
    if meta.variant is not None and meta.inheritance is not None:
        return meta.inheritance.discriminator_col
    return None


def _build_dto_core_schema(
    dto_cls: type[object],
    target: type[object],
    handler: GetCoreSchemaHandler,
    *,
    allowed: frozenset[str],
    check_required: bool,
) -> cs.CoreSchema:
    meta = table_info(target)
    cols = meta.columns
    col_order = meta.column_order
    fixed_disc = _fixed_discriminator_col(target)
    fields: dict[str, cs.TypedDictField] = {}
    missing_schema = cs.missing_sentinel_schema()
    for cname in col_order:
        if cname not in allowed:
            continue
        col = cols[cname]
        req = check_required and _is_col_input_required(col, is_fixed_disc=cname == fixed_disc)
        inner = _col_core_schema(col, handler)
        field_schema = inner if req else cs.union_schema([inner, missing_schema])
        fields[cname] = _typed_dict_field(col, field_schema, required=req)

    suffix = "Create" if check_required else "Patch"
    title = f"{target.__name__}{suffix}"
    ref = f"{target.__module__}.{target.__qualname__}{suffix}:{suffix.lower()}"
    td_schema = _typed_dict_schema(fields, ref=ref, title=title, comment=meta.comment)

    def _validate(val: dict[str, object]) -> object:
        return dto_cls(target, **val)

    def _serialize(dto: _HasToDict) -> dict[str, object]:
        return _redact_dump_dict(cols, dto.to_dict())

    return cs.no_info_after_validator_function(
        _validate,
        td_schema,
        serialization=cs.plain_serializer_function_ser_schema(_serialize),
    )


def build_table_core_schema(cls: type[object], handler: GetCoreSchemaHandler) -> cs.CoreSchema:
    meta = table_info(cls)
    cols = meta.columns
    col_order = meta.column_order
    fixed_disc = _fixed_discriminator_col(cls)
    fields: dict[str, cs.TypedDictField] = {}
    for cname in col_order:
        col = cols[cname]
        inner = _col_core_schema(col, handler)
        fields[cname] = _typed_dict_field(
            col,
            inner,
            required=_is_col_input_required(col, is_fixed_disc=cname == fixed_disc),
        )

    ref = f"{cls.__module__}.{cls.__qualname__}:table"
    td_schema = _typed_dict_schema(fields, ref=ref, title=cls.__name__, comment=meta.comment)
    validator = cs.with_info_after_validator_function(_make_table_validator(cls), td_schema)
    return cs.json_or_python_schema(
        json_schema=validator,
        python_schema=cs.union_schema([cs.is_instance_schema(cls), validator]),
        serialization=cs.plain_serializer_function_ser_schema(_make_table_serializer(cls)),
    )


def build_create_core_schema(
    create_cls: type[object],
    target: type[object],
    handler: GetCoreSchemaHandler,
) -> cs.CoreSchema:
    return _build_dto_core_schema(
        create_cls, target, handler, allowed=create_fields_for(target), check_required=True
    )


def build_patch_core_schema(
    patch_cls: type[object],
    target: type[object],
    handler: GetCoreSchemaHandler,
) -> cs.CoreSchema:
    writable, _ = patch_meta_for(target)
    return _build_dto_core_schema(
        patch_cls, target, handler, allowed=writable, check_required=False
    )


__all__ = [
    "build_create_core_schema",
    "build_patch_core_schema",
    "build_table_core_schema",
]
