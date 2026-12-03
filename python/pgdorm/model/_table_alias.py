from typing import Any, Protocol

from pgdorm.model._columns import ColBase


class _AliasableTable(Protocol):
    __name__: str
    __pg_columns__: dict[str, ColBase]


class TableAlias:
    """Lightweight typed alias proxy returned by `Table.alias('name')`."""

    __slots__ = ("__pg_alias__", "__pg_alias_target__", "_aliased_cols")

    def __init__(self, target: _AliasableTable, alias_name: str) -> None:
        self.__pg_alias__ = alias_name
        self.__pg_alias_target__ = target
        self._aliased_cols: dict[str, ColBase] = {
            col_name: col._with_alias(alias_name) for col_name, col in target.__pg_columns__.items()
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
        return getattr(self.__pg_alias_target__, item)


def unwrap_table_alias[T: _AliasableTable](table: T | TableAlias) -> tuple[T, str | None]:
    if isinstance(table, TableAlias):
        t: T = table.__pg_alias_target__  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
        return t, table.__pg_alias__
    return table, None
