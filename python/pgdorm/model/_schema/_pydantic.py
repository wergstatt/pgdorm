"""Strictly deferred Pydantic v2 core-schema builders for `Table`, `Create[T]`, and `Patch[T]`."""

import re
from collections.abc import Callable, Mapping
from typing import Protocol

from pgdorm.model._expr import UNSET, Box, Interval, Point, Range
from pgdorm.model._fields import ColBase
from pgdorm.model._schema._dto_cache import create_fields_for, patch_meta_for

type _CoreSchema = dict[str, object]
_NUMERIC_PG_RE = re.compile(r"^numeric\((\d+)(?:,(\d+))?\)$")


class _CoreSchemaHandler(Protocol):
    def generate_schema(self, source_type: object) -> _CoreSchema: ...


class _JsonSchemaHandler(Protocol):
    def __call__(self, core_schema: object) -> object: ...
    def resolve_ref_schema(self, json_schema: object) -> object: ...


def _base_col_schema(
    col: ColBase,
    handler: _CoreSchemaHandler,
    str_schema: Callable[..., object],
    decimal_schema: Callable[..., object],
) -> object:
    if not col.pg_type.endswith("[]"):
        if col.max_length is not None:
            return str_schema(max_length=col.max_length)
        if m := _NUMERIC_PG_RE.match(col.pg_type):
            prec = int(m.group(1))
            scale = int(m.group(2)) if m.group(2) is not None else None
            return decimal_schema(max_digits=prec, decimal_places=scale)
    py_t: object = list[object] if col.pg_type.endswith("[]") else col.py_type
    return handler.generate_schema(py_t)


def _col_core_schema(
    col: ColBase,
    handler: _CoreSchemaHandler,
    nullable_schema: Callable[..., object],
    str_schema: Callable[..., object],
    decimal_schema: Callable[..., object],
) -> _CoreSchema:
    inner = _base_col_schema(col, handler, str_schema, decimal_schema)
    if col.nullable:
        inner = nullable_schema(inner)
    if isinstance(inner, Mapping) and col.comment is not None:
        raw_meta = inner.get("metadata")
        meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
        meta.update(description=col.comment)
        return {**inner, "metadata": meta}
    return dict(inner) if isinstance(inner, Mapping) else {}


def _apply_js_descriptions(
    js: dict[str, object],
    comment: str | None,
    fields_comments: dict[str, str],
) -> None:
    if comment:
        js.update(description=comment)
    props = js.get("properties")
    if not isinstance(props, dict):
        return
    for fname, desc in fields_comments.items():
        prop = props.get(fname)
        if isinstance(prop, dict):
            prop.update(description=desc)


def _wrap_json_schema_meta(
    schema: _CoreSchema,
    title: str,
    comment: str | None,
    fields_comments: dict[str, str],
) -> _CoreSchema:
    raw_meta = schema.get("metadata")
    meta: dict[str, object] = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
    updates: dict[str, object] = {"title": title}
    if comment:
        updates.update(description=comment)
    meta.update(pydantic_js_updates=updates)
    if comment or fields_comments:

        def _update(core_schema: object, json_handler: _JsonSchemaHandler) -> object:
            js = json_handler.resolve_ref_schema(json_handler(core_schema))
            if isinstance(js, dict):
                _apply_js_descriptions(js, comment, fields_comments)
            return js

        existing_fns = meta.get("pydantic_js_functions")
        fn_list = list(existing_fns) if isinstance(existing_fns, (list, tuple)) else []
        fn_list.append(_update)
        meta.update(pydantic_js_functions=fn_list)
    return {**schema, "metadata": meta}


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


def _redact_dump_dict(cols: dict[str, ColBase], data: dict[str, object]) -> dict[str, object]:
    return {
        k: (
            "<redacted>"
            if (cols.get(k) is not None and cols[k].secret and v is not None)
            else _serialize_slot_val(v)
        )
        for k, v in data.items()
    }


def _instantiate_validated_table(cls: type[object], data: dict[str, object]) -> object:
    inh = getattr(cls, "__pg_inheritance__", None)
    variants = getattr(cls, "__pg_variants__", None)
    if (
        inh is not None
        and isinstance(variants, Mapping)
        and getattr(cls, "__pg_sti_root__", None) is None
    ):
        disc_val = data.get(inh.discriminator_col)
        if disc_val in variants:
            vcls = variants[disc_val]
            vcols = set(getattr(vcls, "__pg_columns__", ()))
            return vcls(**{k: v for k, v in data.items() if k in vcols})
    return cls(**data)


def _split_generated_inputs(
    cols: dict[str, ColBase],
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


def _make_table_validator(cls: type[object]) -> Callable[[object, object], object]:
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})

    def _validate(val: object, info: object) -> object:
        if isinstance(val, cls):
            return val
        if not isinstance(val, dict):
            raise TypeError(f"Expected {cls.__name__} or dict, got {type(val).__name__}")
        is_json = getattr(info, "mode", "python") == "json"
        clean_in, gen_vals = _split_generated_inputs(cols, val, is_json=is_json)
        inst = _instantiate_validated_table(cls, clean_in)
        for k, v in gen_vals.items():
            object.__setattr__(inst, cols[k]._slot_name, v)
        return inst

    return _validate


def _make_table_serializer(cls: type[object]) -> Callable[[object], dict[str, object]]:
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    col_order: tuple[str, ...] = getattr(cls, "__pg_column_order__", ())

    def _serialize(inst: object) -> dict[str, object]:
        raw = {cname: getattr(inst, cols[cname]._slot_name, None) for cname in col_order}
        return _redact_dump_dict(cols, raw)

    return _serialize


def _is_table_field_required(col: ColBase) -> bool:
    return (
        not col.nullable
        and col.default is UNSET
        and col.default_factory is None
        and not col.server_managed
        and col.generated is None
        and not col.is_public_id
    )


def _build_dto_core_schema(
    dto_cls: type[object],
    target: type[object],
    handler: _CoreSchemaHandler,
    *,
    allowed: frozenset[str],
    check_required: bool,
) -> object:
    from pydantic_core import core_schema as cs  # noqa: PLC0415

    cols: dict[str, ColBase] = getattr(target, "__pg_columns__", {})
    col_order: tuple[str, ...] = getattr(target, "__pg_column_order__", ())
    comment: str | None = getattr(target, "__pg_comment__", None)
    fields: dict[str, object] = {}
    comments: dict[str, str] = {}
    for cname in col_order:
        if cname not in allowed:
            continue
        col = cols[cname]
        req = check_required and (
            not col.nullable
            and col.default is UNSET
            and col.default_factory is None
            and not col.is_public_id
        )
        inner = _col_core_schema(col, handler, cs.nullable_schema, cs.str_schema, cs.decimal_schema)
        fields[cname] = cs.typed_dict_field(inner, required=req)  # ty: ignore[invalid-argument-type]
        if col.comment is not None:
            comments[cname] = col.comment

    suffix = "Create" if check_required else "Patch"
    title = f"{target.__name__}{suffix}"
    ref = f"{target.__module__}.{target.__qualname__}{suffix}:{suffix.lower()}"
    td_raw: _CoreSchema = cs.typed_dict_schema(fields, extra_behavior="forbid", ref=ref)  # ty: ignore[invalid-argument-type,invalid-assignment]
    td_schema = _wrap_json_schema_meta(td_raw, title, comment, comments)

    def _validate(val: object) -> object:
        if isinstance(val, dto_cls):
            return val
        if not isinstance(val, dict):
            raise TypeError(f"Expected dict, got {type(val).__name__}")
        return dto_cls(target, **val)

    def _serialize(dto: object) -> dict[str, object]:
        to_dict = getattr(dto, "to_dict")  # noqa: B009
        return _redact_dump_dict(cols, to_dict())

    return cs.no_info_after_validator_function(
        _validate,
        td_schema,  # ty: ignore[invalid-argument-type]
        serialization=cs.plain_serializer_function_ser_schema(_serialize),
    )


def build_table_core_schema(cls: type[object], handler: _CoreSchemaHandler) -> object:
    from pydantic_core import core_schema as cs  # noqa: PLC0415

    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    col_order: tuple[str, ...] = getattr(cls, "__pg_column_order__", ())
    comment: str | None = getattr(cls, "__pg_comment__", None)
    fields: dict[str, object] = {}
    comments: dict[str, str] = {}
    for cname in col_order:
        col = cols[cname]
        inner = _col_core_schema(col, handler, cs.nullable_schema, cs.str_schema, cs.decimal_schema)
        fields[cname] = cs.typed_dict_field(
            inner,  # ty: ignore[invalid-argument-type]
            required=_is_table_field_required(col),
        )
        if col.comment is not None:
            comments[cname] = col.comment

    ref = f"{cls.__module__}.{cls.__qualname__}:table"
    td_raw: _CoreSchema = cs.typed_dict_schema(fields, extra_behavior="forbid", ref=ref)  # ty: ignore[invalid-argument-type,invalid-assignment]
    td_schema = _wrap_json_schema_meta(td_raw, cls.__name__, comment, comments)
    validator = cs.with_info_after_validator_function(
        _make_table_validator(cls),
        td_schema,  # ty: ignore[invalid-argument-type]
    )
    return cs.json_or_python_schema(
        json_schema=validator,
        python_schema=cs.union_schema([cs.is_instance_schema(cls), validator]),
        serialization=cs.plain_serializer_function_ser_schema(_make_table_serializer(cls)),
    )


def build_create_core_schema(
    create_cls: type[object],
    target: type[object],
    handler: _CoreSchemaHandler,
) -> object:
    return _build_dto_core_schema(
        create_cls, target, handler, allowed=create_fields_for(target), check_required=True
    )


def build_patch_core_schema(
    patch_cls: type[object],
    target: type[object],
    handler: _CoreSchemaHandler,
) -> object:
    writable, _ = patch_meta_for(target)
    return _build_dto_core_schema(
        patch_cls, target, handler, allowed=writable, check_required=False
    )


__all__ = [
    "build_create_core_schema",
    "build_patch_core_schema",
    "build_table_core_schema",
]
