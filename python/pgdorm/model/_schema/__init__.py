"""Layer 3 of `pgdorm.model`: `Table`, `TypeTable`, DTOs, `Registry`, and SVG ERD."""

from collections.abc import Iterable, Sequence

from pgdorm.model._rules import HasTables
from pgdorm.model._schema._describe import ColumnDescription as ColumnDescription
from pgdorm.model._schema._describe import ForeignKeyDescription as ForeignKeyDescription
from pgdorm.model._schema._describe import SchemaDescription as SchemaDescription
from pgdorm.model._schema._describe import TableDescription as TableDescription
from pgdorm.model._schema._dto import Create as Create
from pgdorm.model._schema._dto import Patch as Patch
from pgdorm.model._schema._meta import AnyTable as AnyTable
from pgdorm.model._schema._meta import Table as Table
from pgdorm.model._schema._meta import TableAlias as TableAlias
from pgdorm.model._schema._meta import TableMeta as TableMeta
from pgdorm.model._schema._meta import alias as alias
from pgdorm.model._schema._registry import FrozenRegistry as FrozenRegistry
from pgdorm.model._schema._registry import Registry as Registry
from pgdorm.model._schema._registry import RegistryItem as RegistryItem
from pgdorm.model._schema._shape import AnyShape as AnyShape
from pgdorm.model._schema._shape import Shape as Shape
from pgdorm.model._schema._shape import ShapeAlias as ShapeAlias
from pgdorm.model._schema._shape import ShapeInfo as ShapeInfo
from pgdorm.model._schema._shape import ShapeMeta as ShapeMeta
from pgdorm.model._schema._shape import is_concrete_shape as is_concrete_shape
from pgdorm.model._schema._type_table import TypeTable as TypeTable
from pgdorm.model._schema._type_table import TypeTableAlias as TypeTableAlias
from pgdorm.model._schema._type_table import TypeTableMeta as TypeTableMeta


def to_svg_erd(
    *items: AnyTable | HasTables | Iterable[AnyTable],
    focus: Sequence[AnyTable] | None = None,
) -> str:
    """Render a deterministic, dark-mode-aware pure-Python SVG Entity-Relationship Diagram."""
    from pgdorm.model._schema._erd import to_svg_erd as _to_svg_erd  # noqa: PLC0415

    return _to_svg_erd(*items, focus=focus)
