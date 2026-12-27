"""Slotted `Table` instance lifecycle helpers (`__init__`, `__replace__`) and `TableAlias`."""

from collections.abc import Mapping

from pgdorm.model._expr import UNSET, Expr, TableRowNode
from pgdorm.model._fields import ColBase


class TableAlias:
    """Aliased reference to a `Table` (`Guest.alias('g2')`) for self-joins and multi-table DML."""

    __slots__ = (
        "__pg_alias__",
        "__pg_columns__",
        "__pg_schema__",
        "__pg_table__",
        "__pg_table_cls__",
    )

    def __init__(self, table_cls: type[object], alias_name: str) -> None:
        self.__pg_table_cls__ = table_cls
        self.__pg_alias__ = alias_name
        self.__pg_schema__: str | None = getattr(table_cls, "__pg_schema__", None)
        self.__pg_table__: str = str(getattr(table_cls, "__pg_table__", ""))
        cols: Mapping[str, ColBase] = getattr(table_cls, "__pg_columns__", {})
        self.__pg_columns__: dict[str, ColBase] = {
            name: c.for_alias(alias_name) for name, c in cols.items()
        }

    @property
    def alias_name(self) -> str:
        return self.__pg_alias__

    @property
    def __name__(self) -> str:
        return f"{self.__pg_table_cls__.__name__}({self.__pg_alias__})"

    def __getattr__(self, name: str) -> ColBase:
        if name in self.__pg_columns__:
            return self.__pg_columns__[name]
        raise AttributeError(f"TableAlias({self.__pg_alias__!r}) has no column {name!r}")


def _instance_col_order(cls: type[object]) -> tuple[str, ...]:
    order: tuple[str, ...] = getattr(cls, "__pg_column_order__", ())
    if (
        getattr(cls, "__pg_sti_root__", None) is None
        and getattr(cls, "__pg_inheritance__", None) is not None
    ):
        base_names: frozenset[str] = getattr(cls, "__pg_base_col_names__", frozenset())
        return tuple(c for c in order if c in base_names)
    return order


def _check_sti_root_kwargs(cls: type[object], kwargs: dict[str, object]) -> None:
    if (
        getattr(cls, "__pg_sti_root__", None) is not None
        or getattr(cls, "__pg_inheritance__", None) is None
    ):
        return
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    base_names: frozenset[str] = getattr(cls, "__pg_base_col_names__", frozenset())
    for k in kwargs:
        if k in cols and k not in base_names:
            raise TypeError(
                f"Cannot set variant-only column {k!r} directly on STI root {cls.__name__}."
            )


def _validate_init_kwargs(cls: type[object], kwargs: dict[str, object]) -> dict[str, object]:
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    _check_sti_root_kwargs(cls, kwargs)
    for k in kwargs:
        if k not in cols:
            raise TypeError(f"{cls.__name__}() got unexpected keyword argument {k!r}")
        if cols[k].generated is not None:
            raise ValueError(f"Cannot manually assign generated column {k!r}")
    variant = getattr(cls, "__pg_variant__", None)
    inh = getattr(cls, "__pg_inheritance__", None)
    if variant is not None and inh is not None:
        disc_col = inh.discriminator_col
        if disc_col in kwargs and kwargs[disc_col] != variant:
            raise ValueError(
                f"{cls.__name__} requires {disc_col}={variant!r}, got {kwargs[disc_col]!r}"
            )
        return {**kwargs, disc_col: variant}
    return kwargs


def _resolve_omitted_value(cls: type[object], col: ColBase) -> object:
    if col.default is not UNSET:
        return col.default
    if col.default_factory is not None:
        return col.default_factory()
    if col.server_managed or col.is_public_id or col.nullable or col.default_sql is not None:
        return None
    raise TypeError(f"{cls.__name__}() missing required argument {col.name!r}")


def init_table_instance(self: object, kwargs: dict[str, object]) -> None:
    cls = type(self)
    clean_kwargs = _validate_init_kwargs(cls, kwargs)
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    col_bits: dict[str, int] = getattr(cls, "__pg_col_bits__", {})
    supplied_mask = 0
    omitted_mask = 0
    for cname in _instance_col_order(cls):
        c = cols[cname]
        bit = col_bits[cname]
        if cname in clean_kwargs:
            val = c._validate_col_value(clean_kwargs[cname])
            object.__setattr__(self, c._slot_name, val)
            supplied_mask |= bit
        else:
            object.__setattr__(self, c._slot_name, _resolve_omitted_value(cls, c))
            omitted_mask |= bit
    object.__setattr__(self, "_pg_supplied_mask", supplied_mask)
    object.__setattr__(self, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(self, "_pg_xmin", None)


def _validate_replace_changes(cls: type[object], changes: dict[str, object]) -> None:
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    _check_sti_root_kwargs(cls, changes)
    inh = getattr(cls, "__pg_inheritance__", None)
    variant = getattr(cls, "__pg_variant__", None)
    for k, val in changes.items():
        if k not in cols:
            raise TypeError(f"{cls.__name__}.__replace__() got unexpected keyword {k!r}")
        if cols[k].generated is not None:
            raise ValueError(f"Cannot manually assign generated column {k!r}")
        if (
            variant is not None
            and inh is not None
            and k == inh.discriminator_col
            and val != variant
        ):
            raise ValueError(f"{cls.__name__} requires {k}={variant!r}, got {val!r}")


def replace_table_instance[T](self: T, changes: dict[str, object]) -> T:
    cls = type(self)
    _validate_replace_changes(cls, changes)
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    clone = object.__new__(cls)
    supplied = int(getattr(self, "_pg_supplied_mask", 0))
    omitted = int(getattr(self, "_pg_omitted_mask", 0))
    for cname in _instance_col_order(cls):
        c = cols[cname]
        if cname in changes:
            val = c._validate_col_value(changes[cname])
            object.__setattr__(clone, c._slot_name, val)
            supplied |= c._bit
            omitted &= ~c._bit
        else:
            object.__setattr__(clone, c._slot_name, getattr(self, c._slot_name, None))
    object.__setattr__(clone, "_pg_supplied_mask", supplied)
    object.__setattr__(clone, "_pg_omitted_mask", omitted)
    object.__setattr__(clone, "_pg_xmin", getattr(self, "_pg_xmin", None))
    return clone


def eq_table_instance(self: object, other: object) -> bool:
    if type(self) is not type(other):
        return NotImplemented
    cls = type(self)
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    return all(
        getattr(self, cols[cname]._slot_name, None) == getattr(other, cols[cname]._slot_name, None)
        for cname in _instance_col_order(cls)
    )


def repr_table_instance(self: object) -> str:
    cls = type(self)
    cols: dict[str, ColBase] = getattr(cls, "__pg_columns__", {})
    parts: list[str] = []
    for cname in _instance_col_order(cls):
        c = cols[cname]
        val = getattr(self, c._slot_name, None)
        shown = "'<redacted>'" if (c.secret and val is not None) else repr(val)
        parts.append(f"{cname}={shown}")
    return f"{cls.__name__}({', '.join(parts)})"


def table_row(target: object) -> Expr[object]:
    alias = getattr(target, "__pg_alias__", None)
    tbl_name = alias or str(getattr(target, "__pg_table__", ""))
    schema = None if alias else getattr(target, "__pg_schema__", None)
    return Expr(TableRowNode(table=tbl_name, schema=schema))


__all__ = [
    "TableAlias",
    "eq_table_instance",
    "init_table_instance",
    "replace_table_instance",
    "repr_table_instance",
    "table_row",
]
