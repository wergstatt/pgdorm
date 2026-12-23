from collections.abc import Callable, Mapping
from decimal import Decimal
from enum import Enum
from operator import attrgetter
from typing import Protocol

lazy from pydantic_core import core_schema

from pgdorm.model._expr import UNSET, PgValue, TypeFormLike
from pgdorm.model._fields._columns import ColBase
from pgdorm.model._fields._constraints import DiscriminatedRootInfo, InheritanceInfo, fixed_variant

type PydanticCoreSchema = core_schema.CoreSchema


class PydanticSchemaHandler(Protocol):
    def generate_schema(self, source_type: TypeFormLike | None) -> PydanticCoreSchema: ...


class _PydanticMetaCls(Protocol):
    __name__: str
    __module__: str
    __qualname__: str

    @property
    def __pg_columns__(self) -> Mapping[str, ColBase]: ...
    @property
    def __pg_column_order__(self) -> tuple[str, ...]: ...
    @property
    def __pg_comment__(self) -> str | None: ...


class _PydanticTableCls[ClsT: _PydanticMetaCls](_PydanticMetaCls, Protocol):
    @property
    def __pg_inheritance__(self) -> InheritanceInfo[ClsT]: ...
    @property
    def __pg_variants__(self) -> Mapping[Enum, ClsT]: ...


class _DtoToDictProto(Protocol):
    def to_dict(self) -> dict[str, PgValue]: ...


def _col_schema(col: ColBase, handler: PydanticSchemaHandler) -> PydanticCoreSchema:
    inner: core_schema.CoreSchema
    if col.py_type is str and col.max_length is not None:
        inner = core_schema.str_schema(max_length=col.max_length)
    elif col.py_type is Decimal and col.numeric_precision is not None:
        inner = core_schema.decimal_schema(
            max_digits=col.numeric_precision,
            decimal_places=col.numeric_scale,
        )
    else:
        inner = handler.generate_schema(col.py_type)
    return core_schema.nullable_schema(inner) if col.nullable else inner


def _has_input_default(col: ColBase, *, is_discriminator: bool) -> bool:
    return (
        col.default is not UNSET
        or col.default_factory is not None
        or col.identity
        or col.default_sql is not None
        or col.generated is not None
        or col.server_managed
        or is_discriminator
    )


def _typed_dict_field(
    col: ColBase, schema: PydanticCoreSchema, *, required: bool
) -> core_schema.TypedDictField:
    if col.comment is None:
        return core_schema.typed_dict_field(schema, required=required)
    return core_schema.typed_dict_field(
        schema,
        required=required,
        metadata={"pydantic_js_updates": {"description": col.comment}},
    )


def _typed_dict(
    fields: dict[str, core_schema.TypedDictField],
    ref: str,
    title: str,
    *,
    description: str | None = None,
) -> core_schema.TypedDictSchema:
    js_updates: dict[str, object] = (
        {"title": title} if description is None else {"title": title, "description": description}
    )
    return core_schema.typed_dict_schema(
        fields,
        extra_behavior="forbid",
        ref=ref,
        metadata={"pydantic_js_updates": js_updates},
    )


def _wrap_model_schema[M](
    instance_cls: object,
    val_schema: core_schema.TypedDictSchema,
    ser_schema: core_schema.TypedDictSchema,
    from_dict: Callable[[dict[str, PgValue]], M],
    to_dict: Callable[[M], dict[str, PgValue]],
    *,
    from_json_dict: Callable[[dict[str, PgValue]], M] | None = None,
) -> PydanticCoreSchema:
    py_from_dict = core_schema.no_info_after_validator_function(from_dict, val_schema)
    json_from_dict = (
        py_from_dict
        if from_json_dict is None
        else core_schema.no_info_after_validator_function(from_json_dict, val_schema)
    )
    return core_schema.json_or_python_schema(
        json_schema=json_from_dict,
        python_schema=core_schema.union_schema(
            [core_schema.is_instance_schema(instance_cls), py_from_dict]
        ),
        serialization=core_schema.plain_serializer_function_ser_schema(
            to_dict, return_schema=ser_schema
        ),
    )


def _split_generated_cols(
    t_cols: Mapping[str, ColBase], data: dict[str, PgValue]
) -> tuple[dict[str, PgValue], list[tuple[str, PgValue]]]:
    init_kwargs: dict[str, PgValue] = {}
    gen_vals: list[tuple[str, PgValue]] = []
    for k, v in data.items():
        c_obj = t_cols[k]
        if c_obj.generated is not None:
            gen_vals.append((c_obj.slot_name, v))
        else:
            init_kwargs[k] = v
    return init_kwargs, gen_vals


def _make_table_validator[T, ClsT: _PydanticMetaCls](
    table_cls: _PydanticTableCls[ClsT],
    root_cls: ClsT,
    sti_root_disc: str | None,
    *,
    allow_generated: bool,
    construct: Callable[[ClsT, dict[str, PgValue]], T],
) -> Callable[[dict[str, PgValue]], T]:
    if sti_root_disc is None and not allow_generated:
        return lambda data: construct(root_cls, data)

    def _from_dict(data: dict[str, PgValue]) -> T:
        disc_val = data.get(sti_root_disc) if sti_root_disc is not None else None
        target_cls = (
            table_cls.__pg_variants__.get(disc_val, root_cls)
            if isinstance(disc_val, Enum)
            else root_cls
        )
        t_cols = target_cls.__pg_columns__
        filtered = {k: v for k, v in data.items() if k in t_cols}
        if not allow_generated:
            return construct(target_cls, filtered)
        init_kwargs, gen_vals = _split_generated_cols(t_cols, filtered)
        inst = construct(target_cls, init_kwargs)
        for slot_name, v in gen_vals:
            object.__setattr__(inst, slot_name, v)
        return inst

    return _from_dict


def _make_table_serializer[T](
    cols: Mapping[str, ColBase],
    col_names: tuple[str, ...],
    *,
    is_sti_root: bool,
) -> Callable[[T], dict[str, PgValue]]:
    slot_names = tuple(cols[n].slot_name for n in col_names)
    secret_names = frozenset(n for n in col_names if cols[n].secret)
    if is_sti_root or secret_names:
        entries = tuple((n, cols[n].slot_name, n in secret_names) for n in col_names)
        return lambda inst: {
            name: "<redacted>" if is_sec and val is not None else val
            for name, slot, is_sec in entries
            for val in (getattr(inst, slot, None),)
        }
    if len(col_names) == 1:
        only_name, only_getter = col_names[0], attrgetter(slot_names[0])
        return lambda inst: {only_name: only_getter(inst)}
    multi_getter = attrgetter(*slot_names)
    return lambda inst: dict(zip(col_names, multi_getter(inst), strict=False))


def _ser_col_schema(col: ColBase, c_schema: PydanticCoreSchema) -> PydanticCoreSchema:
    if not col.secret:
        return c_schema
    return (
        core_schema.nullable_schema(core_schema.str_schema())
        if col.nullable
        else core_schema.str_schema()
    )


def build_table_core_schema[T, ClsT: _PydanticMetaCls](
    table_cls: _PydanticTableCls[ClsT],
    root_cls: ClsT,
    handler: PydanticSchemaHandler,
    *,
    construct: Callable[[ClsT, dict[str, PgValue]], T],
) -> PydanticCoreSchema:
    """Lazy Pydantic v2 core schema for a slotted `pg.Table` (zero runtime dependency)."""
    inh = table_cls.__pg_inheritance__
    fv = fixed_variant(inh)
    fixed_disc_col = fv[0] if fv is not None else None
    val_fields: dict[str, core_schema.TypedDictField] = {}
    ser_fields: dict[str, core_schema.TypedDictField] = {}
    cols = table_cls.__pg_columns__
    col_names = table_cls.__pg_column_order__
    for name in col_names:
        c = cols[name]
        c_schema = _col_schema(c, handler)
        val_fields[name] = _typed_dict_field(
            c,
            c_schema,
            required=not _has_input_default(c, is_discriminator=name == fixed_disc_col),
        )
        ser_fields[name] = _typed_dict_field(c, _ser_col_schema(c, c_schema), required=True)
    title = table_cls.__name__
    description = table_cls.__pg_comment__
    ref = f"pgdorm.{table_cls.__module__}.{table_cls.__qualname__}"
    sti_root_disc = (
        inh.discriminator_col
        if isinstance(inh, DiscriminatedRootInfo) and table_cls.__pg_variants__
        else None
    )
    has_gen = any(cols[n].generated is not None for n in col_names)
    py_validator = _make_table_validator(
        table_cls, root_cls, sti_root_disc, allow_generated=False, construct=construct
    )
    json_validator = (
        _make_table_validator(
            table_cls, root_cls, sti_root_disc, allow_generated=True, construct=construct
        )
        if has_gen
        else None
    )
    return _wrap_model_schema(
        table_cls,
        _typed_dict(val_fields, f"{ref}:in", title, description=description),
        _typed_dict(ser_fields, ref, title, description=description),
        py_validator,
        _make_table_serializer(cols, col_names, is_sti_root=sti_root_disc is not None),
        from_json_dict=json_validator,
    )


def _make_dto_serializer[DtoT: _DtoToDictProto](
    cols: Mapping[str, ColBase], field_names: tuple[str, ...]
) -> Callable[[DtoT], dict[str, PgValue]]:
    secret_names = frozenset(n for n in field_names if cols[n].secret)
    if not secret_names:
        return lambda inst: inst.to_dict()
    return lambda inst: {
        k: "<redacted>" if k in secret_names and v is not None else v
        for k, v in inst.to_dict().items()
    }


def _build_dto_core_schema[DtoT: _DtoToDictProto](
    dto_cls: type[object],
    target: _PydanticMetaCls,
    suffix: str,
    field_names: tuple[str, ...],
    val_fields: dict[str, core_schema.TypedDictField],
    ser_fields: dict[str, core_schema.TypedDictField],
    *,
    from_validated: Callable[[dict[str, PgValue]], DtoT],
) -> PydanticCoreSchema:
    ref = f"pgdorm.{target.__module__}.{target.__qualname__}{suffix}"
    title = f"{target.__name__}{suffix}"
    description = target.__pg_comment__
    if ser_fields is val_fields:
        dict_schema = _typed_dict(val_fields, ref, title, description=description)
        val_schema = ser_schema = dict_schema
    else:
        val_schema = _typed_dict(val_fields, f"{ref}:in", title, description=description)
        ser_schema = _typed_dict(ser_fields, ref, title, description=description)
    return _wrap_model_schema(
        dto_cls,
        val_schema,
        ser_schema,
        from_validated,
        _make_dto_serializer(target.__pg_columns__, field_names),
    )


def build_create_core_schema[DtoT: _DtoToDictProto](
    create_cls: type[object],
    target: _PydanticMetaCls,
    create_fields: tuple[str, ...],
    handler: PydanticSchemaHandler,
    *,
    from_validated: Callable[[dict[str, PgValue]], DtoT],
) -> PydanticCoreSchema:
    """Lazy Pydantic v2 core schema for `pg.Create[T]`."""
    cols = target.__pg_columns__
    val_fields: dict[str, core_schema.TypedDictField] = {}
    ser_fields: dict[str, core_schema.TypedDictField] = {}
    has_secret = False
    for name in create_fields:
        c = cols[name]
        c_schema = _col_schema(c, handler)
        req = not (
            c.default is not UNSET or c.default_factory is not None or c.default_sql is not None
        )
        val_fields[name] = _typed_dict_field(c, c_schema, required=req)
        ser_fields[name] = _typed_dict_field(c, _ser_col_schema(c, c_schema), required=req)
        has_secret = has_secret or c.secret
    return _build_dto_core_schema(
        create_cls,
        target,
        "Create",
        create_fields,
        val_fields,
        ser_fields if has_secret else val_fields,
        from_validated=from_validated,
    )


def build_patch_core_schema[DtoT: _DtoToDictProto](
    patch_cls: type[object],
    target: _PydanticMetaCls,
    patch_fields: tuple[str, ...],
    handler: PydanticSchemaHandler,
    *,
    from_validated: Callable[[dict[str, PgValue]], DtoT],
) -> PydanticCoreSchema:
    """Lazy Pydantic v2 core schema for 3-state `pg.Patch[T]` (`UNSET` vs `None` vs value)."""
    cols = target.__pg_columns__
    val_fields: dict[str, core_schema.TypedDictField] = {}
    ser_fields: dict[str, core_schema.TypedDictField] = {}
    has_secret = False
    for name in patch_fields:
        c = cols[name]
        c_schema = _col_schema(c, handler)
        val_fields[name] = _typed_dict_field(c, c_schema, required=False)
        ser_fields[name] = _typed_dict_field(c, _ser_col_schema(c, c_schema), required=False)
        has_secret = has_secret or c.secret
    return _build_dto_core_schema(
        patch_cls,
        target,
        "Patch",
        patch_fields,
        val_fields,
        ser_fields if has_secret else val_fields,
        from_validated=from_validated,
    )
