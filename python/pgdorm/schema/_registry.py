from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Self

from pgdorm.schema._table import Table, to_svg_erd
from pgdorm.schema._types import SchemaLintError, StiVariantInfo, TableIrSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class FrozenRegistry:
    """Immutable schema snapshot produced by `Registry.freeze()` (M4)."""

    tables: tuple[type[Table], ...]
    ir_specs: tuple[TableIrSpec, ...]
    _by_key: Mapping[tuple[str | None, str], type[Table]]

    def get(self, name: str, *, schema: str | None = None) -> type[Table]:
        key = (schema, name)
        if key not in self._by_key:
            raise KeyError(f"Table {name!r} (schema={schema!r}) is not in this FrozenRegistry")
        return self._by_key[key]

    def to_svg_erd(self) -> str:
        return to_svg_erd(*(t for t in self.tables if not t.__pg_read_only__))


class Registry:
    """Explicit table registry whose `.freeze()` locks schema IR against late subtype mutation."""

    __slots__ = ("_frozen", "_tables")

    def __init__(self, *tables: type[Table]) -> None:
        self._tables: list[type[Table]] = []
        self._frozen = False
        if tables:
            self.register(*tables)

    def register(self, *tables: type[Table]) -> Self:
        if self._frozen:
            raise SchemaLintError("Cannot register tables on an already-frozen Registry")
        for tbl in tables:
            raw: object = tbl  # typing-boundary: runtime guard for untyped callers
            if not (isinstance(raw, type) and issubclass(raw, Table)) or raw.__pg_abstract__:
                raise SchemaLintError(
                    f"Registry only accepts concrete pg.Table subclasses, got {tbl!r}"
                )
            physical = (
                tbl.__pg_inheritance__.root
                if isinstance(tbl.__pg_inheritance__, StiVariantInfo)
                else tbl
            )
            if physical not in self._tables:
                self._tables.append(physical)
        return self

    def freeze(self) -> FrozenRegistry:
        """Freeze all registered tables (and their STI/CTI roots) into an immutable schema IR."""
        by_key: dict[tuple[str | None, str], type[Table]] = {}
        ir_specs: list[TableIrSpec] = []
        for tbl in self._tables:
            key = (tbl.__pg_schema__, tbl.__pg_table__)
            if key in by_key:
                raise SchemaLintError(
                    f"Duplicate physical table {tbl.__pg_table__!r} (schema={tbl.__pg_schema__!r}) "
                    f"in Registry: {by_key[key].__name__} and {tbl.__name__}"
                )
            by_key[key] = tbl
            for base in tbl.__mro__:
                if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                    base.__pg_frozen__ = True
            if not tbl.__pg_read_only__:
                ir_specs.append(tbl._to_ir_spec())
        self._frozen = True
        return FrozenRegistry(
            tables=tuple(self._tables),
            ir_specs=tuple(ir_specs),
            _by_key=MappingProxyType(by_key),
        )
