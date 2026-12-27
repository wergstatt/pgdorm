"""Slotted `Table` instance lifecycle helpers (`__init__`, `__replace__`) and `TableAlias`."""

from dataclasses import replace
from typing import Protocol

from pgdorm.model._expr import UNSET, Expr, TableRowNode
from pgdorm.model._fields import ColBase
from pgdorm.model._rules import TableInfo, table_info, try_table_info


class _TableMaskProto(Protocol):
    @property
    def _pg_supplied_mask(self) -> int: ...

    @property
    def _pg_omitted_mask(self) -> int: ...

    @property
    def _pg_xmin(self) -> int | None: ...


class TableAlias:
    """Aliased reference to a `Table` (`Guest.alias('g2')`) for self-joins and multi-table DML."""

    __slots__ = (
        "__pg_alias__",
        "__pg_columns__",
        "__pg_meta__",
        "__pg_schema__",
        "__pg_table__",
        "__pg_table_cls__",
    )

    def __init__(self, table_cls: type[object], alias_name: str) -> None:
        base_meta = table_info(table_cls)
        self.__pg_table_cls__ = table_cls
        self.__pg_alias__ = alias_name
        self.__pg_schema__: str | None = base_meta.schema
        self.__pg_table__: str = base_meta.table
        self.__pg_columns__: dict[str, ColBase] = {
            name: c.for_alias(alias_name) for name, c in base_meta.columns.items()
        }
        self.__pg_meta__: TableInfo = replace(
            base_meta,
            alias=alias_name,
            table_cls=table_cls,
            columns=self.__pg_columns__,
        )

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


def _instance_col_order(meta: TableInfo) -> tuple[str, ...]:
    if meta.sti_root is None and meta.inheritance is not None:
        return tuple(c for c in meta.column_order if c in meta.base_col_names)
    return meta.column_order


def _check_sti_root_kwargs(cls: type[object], meta: TableInfo, kwargs: dict[str, object]) -> None:
    if meta.sti_root is not None or meta.inheritance is None:
        return
    for k in kwargs:
        if k in meta.columns and k not in meta.base_col_names:
            raise TypeError(
                f"Cannot set variant-only column {k!r} directly on STI root {cls.__name__}."
            )


def _validate_init_kwargs(
    cls: type[object], meta: TableInfo, kwargs: dict[str, object]
) -> dict[str, object]:
    _check_sti_root_kwargs(cls, meta, kwargs)
    for k in kwargs:
        if k not in meta.columns:
            raise TypeError(f"{cls.__name__}() got unexpected keyword argument {k!r}")
        if meta.columns[k].generated is not None:
            raise ValueError(f"Cannot manually assign generated column {k!r}")
    if meta.variant is not None and meta.inheritance is not None:
        disc_col = meta.inheritance.discriminator_col
        if disc_col in kwargs and kwargs[disc_col] != meta.variant:
            raise ValueError(
                f"{cls.__name__} requires {disc_col}={meta.variant!r}, got {kwargs[disc_col]!r}"
            )
        return {**kwargs, disc_col: meta.variant}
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
    meta = table_info(cls)
    clean_kwargs = _validate_init_kwargs(cls, meta, kwargs)
    cols = meta.columns
    col_bits = meta.col_bits
    supplied_mask = 0
    omitted_mask = 0
    for cname in _instance_col_order(meta):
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


def _validate_replace_changes(
    cls: type[object], meta: TableInfo, changes: dict[str, object]
) -> None:
    _check_sti_root_kwargs(cls, meta, changes)
    for k, val in changes.items():
        if k not in meta.columns:
            raise TypeError(f"{cls.__name__}.__replace__() got unexpected keyword {k!r}")
        if meta.columns[k].generated is not None:
            raise ValueError(f"Cannot manually assign generated column {k!r}")
        if (
            meta.variant is not None
            and meta.inheritance is not None
            and k == meta.inheritance.discriminator_col
            and val != meta.variant
        ):
            raise ValueError(f"{cls.__name__} requires {k}={meta.variant!r}, got {val!r}")


def replace_table_instance[T: _TableMaskProto](self: T, changes: dict[str, object]) -> T:
    cls = type(self)
    meta = table_info(cls)
    _validate_replace_changes(cls, meta, changes)
    cols = meta.columns
    clone = object.__new__(cls)
    supplied = self._pg_supplied_mask
    omitted = self._pg_omitted_mask
    for cname in _instance_col_order(meta):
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
    object.__setattr__(clone, "_pg_xmin", self._pg_xmin)
    return clone


def eq_table_instance(self: object, other: object) -> bool:
    if type(self) is not type(other):
        return NotImplemented
    meta = table_info(type(self))
    cols = meta.columns
    return all(
        getattr(self, cols[cname]._slot_name, None) == getattr(other, cols[cname]._slot_name, None)
        for cname in _instance_col_order(meta)
    )


def repr_table_instance(self: object) -> str:
    cls = type(self)
    meta = table_info(cls)
    cols = meta.columns
    parts: list[str] = []
    for cname in _instance_col_order(meta):
        c = cols[cname]
        val = getattr(self, c._slot_name, None)
        shown = "'<redacted>'" if (c.secret and val is not None) else repr(val)
        parts.append(f"{cname}={shown}")
    return f"{cls.__name__}({', '.join(parts)})"


def table_row(target: object) -> Expr[object]:
    meta = try_table_info(target)
    if meta is None:
        return Expr(TableRowNode(table="", schema=None))
    tbl_name = meta.alias or meta.table
    schema = None if meta.alias else meta.schema
    return Expr(TableRowNode(table=tbl_name, schema=schema))


__all__ = [
    "TableAlias",
    "eq_table_instance",
    "init_table_instance",
    "replace_table_instance",
    "repr_table_instance",
    "table_row",
]
