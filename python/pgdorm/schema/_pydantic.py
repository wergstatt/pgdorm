from decimal import Decimal
from typing import Any

from pgdorm.schema._columns import Col
from pgdorm.schema._types import _UNSET


def _col_schema(col: Col[Any], handler: Any) -> Any:
    from pydantic_core import core_schema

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


def _has_input_default(col: Col[Any], *, is_discriminator: bool) -> bool:
    return (
        col.default is not _UNSET
        or col.default_factory is not None
        or col.identity
        or col.default_sql is not None
        or col.generated is not None
        or col.server_managed
        or is_discriminator
    )


def build_table_core_schema(table_cls: Any, handler: Any) -> Any:
    """Lazy Pydantic v2 core schema for a slotted `pg.Table` (zero runtime dependency)."""
    from pydantic_core import core_schema

    disc_col: str | None = (
        table_cls.__pg_sti_root__.__pg_discriminator_col__
        if table_cls.__pg_sti_root__ is not None
        else table_cls.__pg_discriminator_col__
    )
    val_fields: dict[str, Any] = {}
    ser_fields: dict[str, Any] = {}
    for name in table_cls.__pg_column_order__:
        c: Col[Any] = table_cls.__pg_columns__[name]
        c_schema = _col_schema(c, handler)
        is_disc = name == disc_col and table_cls.__pg_variant__ is not None
        val_fields[name] = core_schema.typed_dict_field(
            c_schema,
            required=not _has_input_default(c, is_discriminator=is_disc),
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

    def _from_dict(data: dict[str, Any]) -> Any:
        target_cls = table_cls
        if table_cls.__pg_variants__ and table_cls.__pg_discriminator_col__ is not None:
            disc_val = data.get(table_cls.__pg_discriminator_col__)
            target_cls = table_cls.__pg_variants__.get(disc_val, table_cls)
        init_kwargs: dict[str, Any] = {}
        gen_vals: dict[str, Any] = {}
        for k, v in data.items():
            if k not in target_cls.__pg_columns__:
                continue
            if target_cls.__pg_columns__[k].generated is not None:
                gen_vals[k] = v
            else:
                init_kwargs[k] = v
        inst = target_cls(**init_kwargs)
        for k, v in gen_vals.items():
            object.__setattr__(inst, target_cls.__pg_columns__[k].slot_name, v)
        return inst

    def _to_dict(inst: Any) -> dict[str, Any]:
        return {
            name: getattr(inst, table_cls.__pg_columns__[name].slot_name, None)
            for name in table_cls.__pg_column_order__
        }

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


def build_create_core_schema(
    create_cls: Any,
    target: Any,
    create_fields: tuple[str, ...],
    handler: Any,
) -> Any:
    """Lazy Pydantic v2 core schema for `pg.Create[T]`."""
    from pydantic_core import core_schema

    fields: dict[str, Any] = {}
    for name in create_fields:
        c: Col[Any] = target.__pg_columns__[name]
        has_default = (
            c.default is not _UNSET or c.default_factory is not None or c.default_sql is not None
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

    def _from_dict(data: dict[str, Any]) -> Any:
        return create_cls(target, **data)

    def _to_dict(inst: Any) -> dict[str, Any]:
        return inst.to_dict()

    from_dict_schema = core_schema.no_info_after_validator_function(_from_dict, dict_schema)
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


def build_patch_core_schema(
    patch_cls: Any,
    target: Any,
    patch_fields: tuple[str, ...],
    handler: Any,
) -> Any:
    """Lazy Pydantic v2 core schema for 3-state `pg.Patch[T]` (`UNSET` vs `None` vs value)."""
    from pydantic_core import core_schema

    fields: dict[str, Any] = {}
    for name in patch_fields:
        c: Col[Any] = target.__pg_columns__[name]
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

    def _from_dict(data: dict[str, Any]) -> Any:
        return patch_cls(target, **data)

    def _to_dict(inst: Any) -> dict[str, Any]:
        return inst.to_values()

    from_dict_schema = core_schema.no_info_after_validator_function(_from_dict, dict_schema)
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
