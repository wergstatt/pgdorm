"""Typed table alias proxy (`Table.alias('name')`), unwrap helper, and system `xmin`/`xmax`."""

from typing import Any, Protocol, cast

from pgdorm.model._expr import ResolvedColType, TableRef, _FieldSpec
from pgdorm.model._fields._columns import Col, ColBase

SYSTEM_XID_COLS: frozenset[str] = frozenset({"xmin", "xmax"})


class _AliasableTable(Protocol):
    __name__: str
    __pg_table__: str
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


def _system_xid_col(table: TableRef, name: str) -> Col[int]:
    raw: object = table
    if isinstance(raw, TableAlias):
        owner: TableRef = raw.__pg_alias_target__  # ty: ignore[invalid-assignment]
        table_alias: str | None = raw.__pg_alias__
    else:
        owner, table_alias = table, None
    return Col(
        name=name,
        resolved=ResolvedColType(pg_type="xid", nullable=False, py_type=int),
        owner=owner,
        spec=_FieldSpec(server_managed=True),
        table_alias=table_alias,
    )


def xmin(table: TableRef) -> Col[int]:
    """Return a typed descriptor for PostgreSQL's system `xmin` column (E9)."""
    return _system_xid_col(table, "xmin")


def xmax(table: TableRef) -> Col[int]:
    """Return a typed descriptor for PostgreSQL's system `xmax` column."""
    return _system_xid_col(table, "xmax")
