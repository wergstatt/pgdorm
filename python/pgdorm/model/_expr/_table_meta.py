"""Layer-0 base and accessor for unified frozen `TableInfo` (`__pg_meta__`) metadata."""

from dataclasses import dataclass

from pgdorm.enums import OnCommit


@dataclass(frozen=True, kw_only=True, slots=True)
class TableMetaBase:
    """Layer-0 typed view of `TableInfo` so `_expr` and `_fields` avoid circular imports."""

    is_table: bool = False
    is_type_table: bool = False
    abstract: bool = False
    schema: str | None = None
    table: str = ""
    alias: str | None = None
    table_cls: type[object] | None = None
    read_only: bool = False
    temp_mode: OnCommit | None = None
    pk_order: tuple[str, ...] = ()


def try_table_meta(obj: object) -> TableMetaBase | None:
    """Return the unified `TableInfo` attached to a Table, TypeTable, or alias, else None."""
    meta = getattr(obj, "__pg_meta__", None)  # getattr-boundary: TableInfo polymorphic probe
    return meta if isinstance(meta, TableMetaBase) else None


__all__ = [
    "TableMetaBase",
    "try_table_meta",
]
