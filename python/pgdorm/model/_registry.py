from dataclasses import dataclass
from typing import Self

from pgdorm.model._constraints import StiVariantInfo
from pgdorm.model._ir_specs import TableIrSpec
from pgdorm.model._rules import validate_schema_set
from pgdorm.model._table import AnyTable, Table, to_svg_erd
from pgdorm.model._type_table import TypeTable
from pgdorm.model._types import SchemaLintError


@dataclass(frozen=True, kw_only=True, slots=True)
class FrozenRegistry:
    """Immutable schema snapshot produced by `Registry.freeze()` (M4)."""

    tables: tuple[AnyTable, ...]
    ir_specs: tuple[TableIrSpec, ...]
    _by_key: frozendict[tuple[str | None, str], AnyTable]

    def get(self, name: str, *, schema: str | None = None) -> AnyTable:
        key = (schema, name)
        if key not in self._by_key:
            raise KeyError(f"Table {name!r} (schema={schema!r}) is not in this FrozenRegistry")
        return self._by_key[key]

    def to_svg_erd(self) -> str:
        return to_svg_erd(*(t for t in self.tables if not t.__pg_read_only__))


def _freeze_table_hierarchy(root: type[Table]) -> None:
    stack: list[type[Table]] = [
        b for b in root.__mro__ if issubclass(b, Table) and b is not Table and not b.__pg_abstract__
    ]
    while stack:
        cur = stack.pop()
        if not cur.__pg_frozen__:
            cur.__pg_frozen__ = True
            stack.extend(s for s in cur.__subclasses__() if not s.__pg_abstract__)


class Registry:
    """Explicit table registry whose `.freeze()` locks schema IR against late subtype mutation."""

    __slots__ = ("_frozen", "_tables")

    def __init__(self, *tables: AnyTable) -> None:
        self._tables: list[AnyTable] = []
        self._frozen = False
        if tables:
            self.register(*tables)

    def register(self, *tables: AnyTable) -> Self:
        if self._frozen:
            raise SchemaLintError("Cannot register tables on an already-frozen Registry")
        for tbl in tables:
            raw: object = tbl  # typing-boundary: runtime guard for untyped callers
            if (
                not (isinstance(raw, type) and issubclass(raw, (Table, TypeTable)))
                or raw is Table
                or raw is TypeTable
                or raw.__pg_abstract__
            ):
                raise SchemaLintError(
                    f"Registry only accepts concrete pg.Table/pg.TypeTable subclasses, got {tbl!r}"
                )
            physical: AnyTable = (
                tbl.__pg_inheritance__.root
                if isinstance(tbl.__pg_inheritance__, StiVariantInfo)
                else tbl
            )
            if physical not in self._tables:
                self._tables.append(physical)
        return self

    def freeze(self) -> FrozenRegistry:
        """Freeze all registered tables (and their STI/CTI roots) into an immutable schema IR."""
        validate_schema_set(self._tables)
        by_key: dict[tuple[str | None, str], AnyTable] = {}
        ir_specs: list[TableIrSpec] = []
        for tbl in self._tables:
            by_key[(tbl.__pg_schema__, tbl.__pg_table__)] = tbl
            if issubclass(tbl, Table):
                _freeze_table_hierarchy(tbl)
            if not tbl.__pg_read_only__:
                ir_specs.append(tbl._to_ir_spec())
        self._frozen = True
        return FrozenRegistry(
            tables=tuple(self._tables),
            ir_specs=tuple(ir_specs),
            _by_key=frozendict(by_key),
        )
