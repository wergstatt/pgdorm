from collections.abc import Callable, Mapping
from decimal import Decimal
from enum import Enum
from operator import attrgetter
from typing import Any, Protocol, cast

from pgdorm.schema._columns import ColBase
from pgdorm.schema._types import (
    UNSET,
    DiscriminatedRootInfo,
    InheritanceInfo,
    PgValue,
    TypeFormLike,
    fixed_variant,
)

# typing-boundary: optional pydantic_core.CoreSchema kept lazy (zero runtime dep, no TYPE_CHECKING)
type PydanticCoreSchema = Any


class PydanticSchemaHandler(Protocol):
    def generate_schema(self, source_type: TypeFormLike) -> PydanticCoreSchema: ...


class _PydanticMetaCls(Protocol):
    __name__: str
    __module__: str
    __qualname__: str

    @property
    def __pg_columns__(self) -> Mapping[str, ColBase]: ...
    @property
    def __pg_column_order__(self) -> tuple[str, ...]: ...


class _PydanticTableCls[T](_PydanticMetaCls, Protocol):
    @property
    def __pg_inheritance__(self) -> InheritanceInfo[type[T]]: ...
    @property
    def __pg_variants__(self) -> Mapping[Enum, type[T]]: ...


class _DtoToDictProto(Protocol):
    def to_dict(self) -> dict[str, PgValue]: ...


class _DtoToValuesProto(Protocol):
    def to_values(self) -> dict[str, PgValue]: ...


def _col_schema(col: ColBase, handler: PydanticSchemaHandler) -> PydanticCoreSchema:
    from pydantic_core import core_schema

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


def build_table_core_schema[T](
    table_cls: _PydanticTableCls[T],
    handler: PydanticSchemaHandler,
    *,
    construct: Callable[[type[T], dict[str, PgValue]], T],
) -> PydanticCoreSchema:
    """Lazy Pydantic v2 core schema for a slotted `pg.Table` (zero runtime dependency)."""
    from pydantic_core import core_schema

    inh = table_cls.__pg_inheritance__
    fv = fixed_variant(inh)
    fixed_disc_col = fv[0] if fv is not None else None
    val_fields: dict[str, core_schema.TypedDictField] = {}
    ser_fields: dict[str, core_schema.TypedDictField] = {}
    for name in table_cls.__pg_column_order__:
        c: ColBase = table_cls.__pg_columns__[name]
        c_schema = _col_schema(c, handler)
        val_fields[name] = core_schema.typed_dict_field(
            c_schema,
            required=not _has_input_default(c, is_discriminator=name == fixed_disc_col),
        )
        ser_fields[name] = core_schema.typed_dict_field(c_schema, required=True)

    title = table_cls.__name__
    ref = f"pgdorm.{table_cls.__module__}.{table_cls.__qualname__}"
    val_dict_schema = core_schema.typed_dict_schema(
        val_fields,
        extra_behavior="forbid",
        ref=f"{ref}:in",
        metadata={"pydantic_js_updates": {"title": title}},
    )
    ser_dict_schema = core_schema.typed_dict_schema(
        ser_fields,
        extra_behavior="forbid",
        ref=ref,
        metadata={"pydantic_js_updates": {"title": title}},
    )

    col_names = table_cls.__pg_column_order__
    slot_names = tuple(table_cls.__pg_columns__[n].slot_name for n in col_names)
    gen_slots = {
        n: table_cls.__pg_columns__[n].slot_name
        for n in col_names
        if table_cls.__pg_columns__[n].generated is not None
    }
    sti_root_disc = (
        inh.discriminator_col
        if isinstance(inh, DiscriminatedRootInfo) and table_cls.__pg_variants__
        else None
    )

    root_cls = cast(type[T], table_cls)

    def _from_dict(data: dict[str, PgValue]) -> T:
        if sti_root_disc is not None:
            disc_val = data.get(sti_root_disc)
            target_cls: type[T] = (
                table_cls.__pg_variants__.get(disc_val, root_cls)
                if isinstance(disc_val, Enum)
                else root_cls
            )
            init_kwargs: dict[str, PgValue] = {}
            gen_vals: dict[str, PgValue] = {}
            t_cols: Mapping[str, ColBase] = cast(_PydanticMetaCls, target_cls).__pg_columns__
            for k, v in data.items():
                c_obj = t_cols.get(k)
                if c_obj is None:
                    continue
                if c_obj.generated is not None:
                    gen_vals[c_obj.slot_name] = v
                else:
                    init_kwargs[k] = v
            inst = construct(target_cls, init_kwargs)
            for slot_name, v in gen_vals.items():
                object.__setattr__(inst, slot_name, v)
            return inst

        if not gen_slots:
            return construct(root_cls, data)
        init_kwargs = {k: v for k, v in data.items() if k not in gen_slots}
        inst = construct(root_cls, init_kwargs)
        for k, slot_name in gen_slots.items():
            if k in data:
                object.__setattr__(inst, slot_name, data[k])
        return inst

    if sti_root_disc is not None:
        slot_pairs = tuple(zip(col_names, slot_names, strict=True))

        def _to_dict(inst: T) -> dict[str, PgValue]:
            return {name: getattr(inst, slot, None) for name, slot in slot_pairs}
    elif len(col_names) == 1:
        only_name = col_names[0]
        only_getter = attrgetter(slot_names[0])

        def _to_dict(inst: T) -> dict[str, PgValue]:
            return {only_name: only_getter(inst)}
    else:
        multi_getter = attrgetter(*slot_names)

        def _to_dict(inst: T) -> dict[str, PgValue]:
            return dict(zip(col_names, multi_getter(inst), strict=False))

    from_dict_schema = core_schema.no_info_after_validator_function(_from_dict, val_dict_schema)
    return core_schema.json_or_python_schema(
        json_schema=from_dict_schema,
        python_schema=core_schema.union_schema(
            [core_schema.is_instance_schema(table_cls), from_dict_schema]
        ),
        serialization=core_schema.plain_serializer_function_ser_schema(
            _to_dict,
            return_schema=ser_dict_schema,
        ),
    )


def build_create_core_schema[DtoT: _DtoToDictProto](
    create_cls: type[DtoT],
    target: _PydanticMetaCls,
    create_fields: tuple[str, ...],
    handler: PydanticSchemaHandler,
    *,
    from_validated: Callable[[dict[str, PgValue]], DtoT],
) -> PydanticCoreSchema:
    """Lazy Pydantic v2 core schema for `pg.Create[T]`."""
    from pydantic_core import core_schema

    fields: dict[str, core_schema.TypedDictField] = {}
    for name in create_fields:
        c: ColBase = target.__pg_columns__[name]
        has_default = (
            c.default is not UNSET or c.default_factory is not None or c.default_sql is not None
        )
        fields[name] = core_schema.typed_dict_field(
            _col_schema(c, handler),
            required=not has_default,
        )

    title = f"{target.__name__}Create"
    ref = f"pgdorm.{target.__module__}.{target.__qualname__}Create"
    dict_schema = core_schema.typed_dict_schema(
        fields,
        extra_behavior="forbid",
        ref=ref,
        metadata={"pydantic_js_updates": {"title": title}},
    )

    def _to_dict(inst: DtoT) -> dict[str, PgValue]:
        return inst.to_dict()

    from_dict_schema = core_schema.no_info_after_validator_function(from_validated, dict_schema)
    return core_schema.json_or_python_schema(
        json_schema=from_dict_schema,
        python_schema=core_schema.union_schema(
            [core_schema.is_instance_schema(create_cls), from_dict_schema]
        ),
        serialization=core_schema.plain_serializer_function_ser_schema(
            _to_dict,
            return_schema=dict_schema,
        ),
    )


def build_patch_core_schema[DtoT: _DtoToValuesProto](
    patch_cls: type[DtoT],
    target: _PydanticMetaCls,
    patch_fields: tuple[str, ...],
    handler: PydanticSchemaHandler,
    *,
    from_validated: Callable[[dict[str, PgValue]], DtoT],
) -> PydanticCoreSchema:
    """Lazy Pydantic v2 core schema for 3-state `pg.Patch[T]` (`UNSET` vs `None` vs value)."""
    from pydantic_core import core_schema

    fields: dict[str, core_schema.TypedDictField] = {}
    for name in patch_fields:
        c: ColBase = target.__pg_columns__[name]
        fields[name] = core_schema.typed_dict_field(
            _col_schema(c, handler),
            required=False,
        )

    title = f"{target.__name__}Patch"
    ref = f"pgdorm.{target.__module__}.{target.__qualname__}Patch"
    dict_schema = core_schema.typed_dict_schema(
        fields,
        extra_behavior="forbid",
        ref=ref,
        metadata={"pydantic_js_updates": {"title": title}},
    )

    def _to_dict(inst: DtoT) -> dict[str, PgValue]:
        return inst.to_values()

    from_dict_schema = core_schema.no_info_after_validator_function(from_validated, dict_schema)
    return core_schema.json_or_python_schema(
        json_schema=from_dict_schema,
        python_schema=core_schema.union_schema(
            [core_schema.is_instance_schema(patch_cls), from_dict_schema]
        ),
        serialization=core_schema.plain_serializer_function_ser_schema(
            _to_dict,
            return_schema=dict_schema,
        ),
    )
