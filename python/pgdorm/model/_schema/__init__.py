"""Layer 3 of `pgdorm.model`: `Table`, `TypeTable`, DTOs, `Registry`, and SVG ERD."""

from pgdorm.model._schema._describe import (
    ColumnDescription,
    ForeignKeyDescription,
    SchemaDescription,
    TableDescription,
)
from pgdorm.model._schema._dto import Create, Patch
from pgdorm.model._schema._erd import to_svg_erd
from pgdorm.model._schema._meta import AnyTable, Table, TableAlias, TableMeta, table_row
from pgdorm.model._schema._registry import FrozenRegistry, Registry, RegistryItem
from pgdorm.model._schema._type_table import TypeTable, TypeTableAlias, TypeTableMeta

__all__ = [
    "AnyTable",
    "ColumnDescription",
    "Create",
    "ForeignKeyDescription",
    "FrozenRegistry",
    "Patch",
    "Registry",
    "RegistryItem",
    "SchemaDescription",
    "Table",
    "TableAlias",
    "TableDescription",
    "TableMeta",
    "TypeTable",
    "TypeTableAlias",
    "TypeTableMeta",
    "table_row",
    "to_svg_erd",
]
