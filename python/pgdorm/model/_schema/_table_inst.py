"""Table instance slot initialization, `copy.replace`, equality, repr, and mask helpers."""

from collections.abc import Mapping
from typing import Protocol

from pgdorm._compat import frozendict
from pgdorm.model._expr import (
    UNSET,
    ExprBase,
    ParamRefBase,
    PgValue,
    UnsetType,
    _DataclassJsonbAdapter,
    _JsonbTypeAdapter,
)
from pgdorm.model._fields import (
    ColBase,
    InheritanceInfo,
    fixed_variant,
)


class _MaskTableCls(Protocol):
    __name__: str
    __pg_col_bits__: frozendict[str, int]
    __pg_writable_mask__: int

    @property
    def __pg_columns__(self) -> Mapping[str, ColBase]: ...
    @property
    def __pg_column_order__(self) -> tuple[str, ...]: ...


class _TableInstProto(Protocol):
    _pg_omitted_mask: int
    _pg_supplied_mask: int
    _pg_xmin: int | None


def format_table_repr(
    inst: object, columns: Mapping[str, ColBase], column_order: tuple[str, ...]
) -> str:
    fields = ", ".join(
        f"{n}='<redacted>'" if columns[n].secret else f"{n}={getattr(inst, columns[n].slot_name)!r}"
        for n in column_order
    )
    return f"{type(inst).__name__}({fields})"


def equal_table_instances(
    left: object,
    right: object,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
) -> bool:
    return all(
        getattr(left, columns[n].slot_name) == getattr(right, columns[n].slot_name)
        for n in column_order
    )


def _apply_fixed_variant[T](
    cls_name: str, inheritance: InheritanceInfo[T], kwargs: dict[str, PgValue | UnsetType]
) -> None:
    if (fv := fixed_variant(inheritance)) is None:
        return
    disc_col, expected = fv
    if disc_col in kwargs and kwargs[disc_col] != expected:
        raise ValueError(f"{cls_name}() requires {disc_col}={expected!r}, got {kwargs[disc_col]!r}")
    kwargs[disc_col] = expected


def _validate_col_value(c: ColBase, value: object) -> object:
    if (
        isinstance(c.type_decorator, (_JsonbTypeAdapter, _DataclassJsonbAdapter))
        and not isinstance(value, (ParamRefBase, ExprBase))
        and (value is not None or not c.nullable)
    ):
        return c.type_decorator.validate_value(value)
    return value


def _assign_col_value(
    inst: object,
    cls_name: str,
    c: ColBase,
    kwargs: dict[str, PgValue | UnsetType],
) -> tuple[bool, bool]:
    """Assign one column slot on `inst`; return `(omitted, supplied)`."""
    name = c.name
    if getattr(type(inst), c.slot_name) is None:
        if name in kwargs and kwargs[name] is not UNSET:
            raise TypeError(
                f"Cannot set variant-only column {name!r} on STI root {cls_name}(); "
                "instantiate the concrete variant subclass instead."
            )
        return False, False
    if name in kwargs and kwargs[name] is not UNSET:
        if c.generated is not None:
            raise ValueError(f"Cannot manually assign generated column {name!r}")
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, kwargs[name]))
        return False, True
    if c.default_factory is not None:
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, c.default_factory()))
        return False, False
    if c.default is not UNSET:
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, c.default))
        return False, False
    if c.identity or c.default_sql is not None or c.generated is not None or c.server_managed:
        object.__setattr__(inst, c.slot_name, None)
        return True, False
    raise TypeError(f"{cls_name}() missing required argument: {name!r}")


def refresh_col_masks(cls: _MaskTableCls) -> None:
    order = cls.__pg_column_order__
    columns = cls.__pg_columns__
    bits = {name: 1 << idx for idx, name in enumerate(order)}
    writable = 0
    for idx, name in enumerate(order):
        if columns[name].generated is None:
            writable |= 1 << idx
    cls.__pg_col_bits__ = frozendict(bits)
    cls.__pg_writable_mask__ = writable


def init_table_instance[T](
    inst: object,
    cls_name: str,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
    inheritance: InheritanceInfo[T],
    kwargs: dict[str, PgValue | UnsetType],
) -> None:
    unknown = [k for k in kwargs if k not in columns]
    if unknown:
        bad = ", ".join(repr(k) for k in sorted(unknown))
        raise TypeError(f"{cls_name}() got unexpected keyword argument(s): {bad}")
    _apply_fixed_variant(cls_name, inheritance, kwargs)
    omitted_mask = supplied_mask = 0
    for idx, name in enumerate(column_order):
        omitted, supplied = _assign_col_value(inst, cls_name, columns[name], kwargs)
        if omitted:
            omitted_mask |= 1 << idx
        if supplied:
            supplied_mask |= 1 << idx
    object.__setattr__(inst, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(inst, "_pg_supplied_mask", supplied_mask)
    object.__setattr__(inst, "_pg_xmin", None)


def _apply_replace_slot(
    inst: object,
    clone: object,
    c: ColBase,
    changes: Mapping[str, PgValue | UnsetType],
) -> bool:
    """Copy or replace one slot on `clone`; return True if explicitly updated from `changes`."""
    cls = type(inst)
    name = c.name
    has_change = name in changes and changes[name] is not UNSET
    if getattr(cls, c.slot_name) is None:
        if has_change:
            raise TypeError(f"Cannot set variant-only column {name!r} on STI root {cls.__name__}()")
        return False
    if has_change:
        if c.generated is not None:
            raise ValueError(f"Cannot manually assign generated column {name!r}")
        object.__setattr__(clone, c.slot_name, _validate_col_value(c, changes[name]))
        return True
    object.__setattr__(clone, c.slot_name, getattr(inst, c.slot_name))
    return False


def replace_table_instance[RowT: _TableInstProto, T](
    inst: RowT,
    cls: _MaskTableCls,
    inheritance: InheritanceInfo[T],
    changes: dict[str, PgValue | UnsetType],
) -> RowT:
    columns = cls.__pg_columns__
    column_order = cls.__pg_column_order__
    unknown = [k for k in changes if k not in columns]
    if unknown:
        bad = ", ".join(repr(k) for k in sorted(unknown))
        raise TypeError(f"copy.replace({cls.__name__}) got unexpected keyword argument(s): {bad}")
    if (fv := fixed_variant(inheritance)) is not None:
        disc_col, expected = fv
        if disc_col in changes and changes[disc_col] != expected:
            raise ValueError(
                f"{cls.__name__} requires {disc_col}={expected!r}, got {changes[disc_col]!r}"
            )
    clone = object.__new__(type(inst))
    omitted = inst._pg_omitted_mask
    supplied = inst._pg_supplied_mask
    for idx, name in enumerate(column_order):
        if _apply_replace_slot(inst, clone, columns[name], changes):
            bit = 1 << idx
            omitted &= ~bit
            supplied |= bit
    object.__setattr__(clone, "_pg_omitted_mask", omitted)
    object.__setattr__(clone, "_pg_supplied_mask", supplied)
    object.__setattr__(clone, "_pg_xmin", inst._pg_xmin)
    return clone
