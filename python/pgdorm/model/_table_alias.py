from typing import Any, Protocol, cast

from pgdorm._pgdorm import clamp_pg_ident
from pgdorm.model._columns import ColBase


class _AliasableTable(Protocol):
    __name__: str
    __pg_table__: str
    __pg_columns__: dict[str, ColBase]


def cti_qualifier(alias: str | None, owner_table: str, own_table: str) -> str:
    """Qualifier of a column owned by `owner_table` when `own_table` is referenced as `alias`.

    A joined-table (CTI) subtype keeps its inherited columns on its ancestors' tables, which an
    aliased subtype joins as `<alias>__<ancestor>` so two aliases of one subtype never collide.
    """
    if alias is None or alias == own_table:
        return owner_table
    if owner_table == own_table:
        return alias
    return clamp_pg_ident(f"{alias}__{owner_table}")


class TableAlias:
    """Lightweight typed alias proxy returned by `Table.alias('name')`."""

    __slots__ = ("__pg_alias__", "__pg_alias_target__", "_aliased_cols")

    def __init__(self, target: _AliasableTable, alias_name: str) -> None:
        self.__pg_alias__ = alias_name
        self.__pg_alias_target__ = target
        own = target.__pg_table__
        self._aliased_cols: dict[str, ColBase] = {
            col_name: col._with_alias(cti_qualifier(alias_name, col.owner.__pg_table__, own))
            for col_name, col in target.__pg_columns__.items()
        }

    @property
    def __name__(self) -> str:
        return f"{self.__pg_alias_target__.__name__}({self.__pg_alias__})"

    @property
    def __pg_columns__(self) -> dict[str, ColBase]:
        return self._aliased_cols

    def __getattr__(self, item: str) -> Any:  # typing-boundary: dynamic proxy to aliased Table cls
        if item in self._aliased_cols:
            return self._aliased_cols[item]
        if item == "pk" and getattr(self.__pg_alias_target__, "__pg_is_type_table__", False):
            pk_name = f"{getattr(self.__pg_alias_target__, '__pg_table__', '')}_id"
            return self._aliased_cols[pk_name]
        return getattr(self.__pg_alias_target__, item)


def alias_table[T: _AliasableTable](cls: T, name: str) -> T:
    if not name or not name.strip():
        raise ValueError("Table alias must be a non-empty string")
    return cast(T, TableAlias(cls, name))  # typing-boundary: TableAlias proxies Table/TypeTable


def unwrap_table_alias[T: _AliasableTable](table: T) -> tuple[T, str | None]:
    raw: object = table
    if isinstance(raw, TableAlias):
        t: T = raw.__pg_alias_target__  # ty: ignore[invalid-assignment]
        return t, raw.__pg_alias__
    return table, None
