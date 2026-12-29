"""Pydantic v2 core-schema builders for `Table`, `Create[T]`, and `Patch[T]`."""

import operator
import types
from collections.abc import Callable, Mapping
from typing import Annotated, Protocol, Union, get_args, get_origin

from pydantic import MISSING, Field, GetCoreSchemaHandler
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined
from pydantic_core import core_schema as cs

from pgdorm.model._expr import (
    UNSET,
    Box,
    Collate,
    CustomType,
    Int2,
    Interval,
    MaxLen,
    Numeric,
    Point,
    Range,
    SchemaLintError,
    TypeDecorator,
    _SchemaHandlerProto,
    unwrap_type_aliases,
)
from pgdorm.model._fields import Col, ColBase, _SupportsBitOr
from pgdorm.model._rules import table_info
from pgdorm.model._schema._dto_cache import create_fields_for, patch_meta_for


class _DtoProto(Protocol):
    @property
    def target(self) -> type[object]: ...
    def to_dict(self) -> dict[str, object]: ...


def _union_types(arms: tuple[object, ...]) -> object:
    acc = arms[0]
    for nxt in arms[1:]:
        assert isinstance(acc, _SupportsBitOr)
        acc = acc | nxt
    return acc


_SPECIAL_SER_PG_PREFIXES = ("point", "box", "interval")
_OMITTED_MASK_ATTR = "_pg_omitted_mask"
_PG_MARKER_TYPE = type(get_args(Int2.__value__)[1])


def _validate_field_info_meta(
    cls_name: str, col_name: str, info: FieldInfo, *, is_jsonb: bool
) -> None:
    if info.default is not PydanticUndefined or info.default_factory is not None:
        raise SchemaLintError(
            f"{cls_name}.{col_name}: `Field(default=...)` / `Field(default_factory=...)` "
            "in Annotated is not supported; use `pgd.col(default=...)` or `default_factory=`."
        )
    if (
        info.alias is not None
        or info.validation_alias is not None
        or info.serialization_alias is not None
    ):
        raise SchemaLintError(
            f"{cls_name}.{col_name}: `Field(alias=...)` in Annotated is not supported on "
            "Table columns; use a dedicated Pydantic BaseModel with `.into(...)`."
        )
    if info.exclude is not None:
        raise SchemaLintError(
            f"{cls_name}.{col_name}: `Field(exclude=...)` in Annotated is not supported on "
            "Table columns; use `pgd.col(secret=True)` or a dedicated Pydantic BaseModel."
        )
    if info.frozen is not None:
        raise SchemaLintError(
            f"{cls_name}.{col_name}: `Field(frozen=...)` in Annotated is not supported on "
            "Table columns; use `pgd.col(immutable=True)`."
        )
    if info.discriminator is not None and not is_jsonb:
        raise SchemaLintError(
            f"{cls_name}.{col_name}: `Field(discriminator=...)` is only supported on "
            "`pgd.jsonb()` union columns."
        )
    if (
        info.repr is False
        or info.init is not None
        or info.init_var is not None
        or info.kw_only is not None
    ):
        raise SchemaLintError(
            f"{cls_name}.{col_name}: dataclass-level `Field(...)` options (`repr`, `init`, "
            "`init_var`, `kw_only`) are not supported in Annotated column types."
        )


def _flatten_annotated_metas(metas: tuple[object, ...]) -> list[object]:
    flat: list[object] = []
    for item in metas:
        cur = unwrap_type_aliases(item)
        if get_origin(cur) is Annotated:
            flat.extend(_flatten_annotated_metas(get_args(cur)[1:]))
        else:
            flat.append(item)
    return flat


def _filter_pydantic_metas(
    cls_name: str, col_name: str, metas: tuple[object, ...], *, is_jsonb: bool
) -> tuple[list[object], list[object]]:
    kept: list[object] = []
    pg_constraints: list[object] = []
    for item in _flatten_annotated_metas(metas):
        if isinstance(item, FieldInfo):
            _validate_field_info_meta(cls_name, col_name, item, is_jsonb=is_jsonb)
            kept.append(item)
        elif isinstance(item, MaxLen):
            pg_constraints.append(Field(max_length=item.length))
        elif isinstance(item, Numeric):
            pg_constraints.append(Field(max_digits=item.precision, decimal_places=item.scale))
        elif isinstance(item, (_PG_MARKER_TYPE, CustomType, Collate, TypeDecorator)):
            continue
        else:
            kept.append(item)
    return kept, pg_constraints


def _apply_pg_constraints(base: object, pg_constraints: list[object]) -> object:
    if not pg_constraints:
        return base
    if get_origin(base) in (Union, types.UnionType):
        arms = tuple(
            arm if arm is type(None) else operator.getitem(Annotated, (arm, *pg_constraints))
            for arm in get_args(base)
        )
        return _union_types(arms)
    return operator.getitem(Annotated, (base, *pg_constraints))


def _wrap_annotated(base: object, kept: list[object], pg_constraints: list[object]) -> object:
    with_pg = _apply_pg_constraints(base, pg_constraints)
    return operator.getitem(Annotated, (with_pg, *kept)) if kept else with_pg


def _transform_pydantic_type(cls_name: str, col_name: str, tp: object, *, is_jsonb: bool) -> object:
    cur = unwrap_type_aliases(tp)
    origin = get_origin(cur)
    if origin is Annotated:
        args = get_args(cur)
        base = _transform_pydantic_type(cls_name, col_name, args[0], is_jsonb=is_jsonb)
        kept, pg_constraints = _filter_pydantic_metas(
            cls_name, col_name, args[1:], is_jsonb=is_jsonb
        )
        return _wrap_annotated(base, kept, pg_constraints)
    if origin in (Union, types.UnionType):
        arms = tuple(
            _transform_pydantic_type(cls_name, col_name, arm, is_jsonb=is_jsonb)
            for arm in get_args(cur)
        )
        return _union_types(arms)
    if origin is list:
        elem = _transform_pydantic_type(cls_name, col_name, get_args(cur)[0], is_jsonb=is_jsonb)
        return types.GenericAlias(list, (elem,))
    return cur


def resolve_pydantic_col_type(
    cls_name: str, col_name: str, ann: object, *, is_jsonb: bool
) -> object:
    """Build a Pydantic-ready type from a column's original Annotated annotation."""
    cur = unwrap_type_aliases(ann)
    outer_metas: tuple[object, ...] = ()
    while get_origin(cur) is Annotated:
        args = get_args(cur)
        outer_metas = (*args[1:], *outer_metas)
        cur = unwrap_type_aliases(args[0])
    if get_origin(cur) is Col:
        cur = get_args(cur)[0]
    transformed = _transform_pydantic_type(cls_name, col_name, cur, is_jsonb=is_jsonb)
    if not outer_metas:
        return transformed
    kept, pg_constraints = _filter_pydantic_metas(
        cls_name, col_name, outer_metas, is_jsonb=is_jsonb
    )
    return _wrap_annotated(transformed, kept, pg_constraints)


def _type_allows_none(tp: object) -> bool:
    cur = unwrap_type_aliases(tp)
    while get_origin(cur) is Annotated:
        cur = unwrap_type_aliases(get_args(cur)[0])
    if cur is type(None):
        return True
    if get_origin(cur) in (Union, types.UnionType):
        return any(_type_allows_none(arm) for arm in get_args(cur))
    return False


def _col_needs_slot_ser(col: ColBase) -> bool:
    pg_base = col.pg_type.rstrip("[]").removeprefix("custom:")
    return (
        pg_base in _SPECIAL_SER_PG_PREFIXES
        or pg_base.endswith("range")
        or col.py_type in (Range, Point, Box, Interval)
    )


def _col_core_schema(col: ColBase, handler: _SchemaHandlerProto) -> cs.CoreSchema:
    assert isinstance(handler, GetCoreSchemaHandler)
    target_type = col.pydantic_type if col.pydantic_type is not None else col.py_type
    inner = handler.generate_schema(target_type)
    if col.nullable and not _type_allows_none(target_type):
        return cs.nullable_schema(inner)
    return inner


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


def _strip_optional_missing(val: object, optional_fields: frozenset[str]) -> object:
    if isinstance(val, Mapping) and any(
        k in optional_fields and v is MISSING for k, v in val.items()
    ):
        return {k: v for k, v in val.items() if not (k in optional_fields and v is MISSING)}
    return val


def _build_dto_core_schema[D: _DtoProto](
    dto_cls: type[D],
    target: type[object],
    handler: _SchemaHandlerProto,
    *,
    allowed: frozenset[str],
    check_required: bool,
    construct: Callable[[dict[str, object]], D],
) -> cs.CoreSchema:
    meta = table_info(target)
    cols = meta.columns
    col_order = meta.column_order
    fixed_disc = _fixed_discriminator_col(target)
    fields: dict[str, cs.TypedDictField] = {}
    optional_list: list[str] = []
    for cname in col_order:
        if cname not in allowed:
            continue
        col = cols[cname]
        req = check_required and _is_col_input_required(col, is_fixed_disc=cname == fixed_disc)
        if not req:
            optional_list.append(cname)
        inner = _col_core_schema(col, handler)
        fields[cname] = _typed_dict_field(col, inner, required=req)

    optional_fields = frozenset(optional_list)
    suffix = "Create" if check_required else "Patch"
    title = f"{target.__name__}{suffix}"
    ref = f"{target.__module__}.{target.__qualname__}{suffix}:{suffix.lower()}"
    td_schema = _typed_dict_schema(fields, ref=ref, title=title, comment=meta.comment)

    def _validate(val: dict[str, object]) -> D:
        return construct(val)

    def _validate_python(val: object, nxt: cs.ValidatorFunctionWrapHandler) -> D:
        if isinstance(val, dto_cls):
            if val.target is target:
                return val
            raise ValueError(
                f"Expected {dto_cls.__name__}[{target.__name__}], "
                f"got {dto_cls.__name__}[{val.target.__name__}]"
            )
        cleaned = _strip_optional_missing(val, optional_fields)
        return construct(nxt(cleaned))

    def _serialize(dto: _DtoProto) -> dict[str, object]:
        return _redact_dump_dict(cols, dto.to_dict())

    return cs.json_or_python_schema(
        json_schema=cs.no_info_after_validator_function(_validate, td_schema),
        python_schema=cs.no_info_wrap_validator_function(_validate_python, td_schema),
        serialization=cs.plain_serializer_function_ser_schema(_serialize),
    )


def build_table_core_schema(cls: type[object], handler: _SchemaHandlerProto) -> cs.CoreSchema:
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


def build_create_core_schema[D: _DtoProto](
    create_cls: type[D],
    target: type[object],
    handler: _SchemaHandlerProto,
    construct: Callable[[dict[str, object]], D],
) -> cs.CoreSchema:
    return _build_dto_core_schema(
        create_cls,
        target,
        handler,
        allowed=create_fields_for(target),
        check_required=True,
        construct=construct,
    )


def build_patch_core_schema[D: _DtoProto](
    patch_cls: type[D],
    target: type[object],
    handler: _SchemaHandlerProto,
    construct: Callable[[dict[str, object]], D],
) -> cs.CoreSchema:
    writable, _ = patch_meta_for(target)
    return _build_dto_core_schema(
        patch_cls,
        target,
        handler,
        allowed=writable,
        check_required=False,
        construct=construct,
    )
