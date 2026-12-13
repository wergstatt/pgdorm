from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol, Self

from pgdorm.model._constraints import StiVariantInfo
from pgdorm.model._ir_specs import TableIrSpec
from pgdorm.model._rules import validate_schema_set
from pgdorm.model._table import AnyTable, Table, to_svg_erd
from pgdorm.model._type_table import TypeTable
from pgdorm.model._types import SchemaLintError


class RoutineSpec(Protocol):
    """Structural protocol for `@pg.function` / `pgm.legacy_routines` carriers in `pg.Registry`."""

    def to_ddl(self) -> object: ...


def _is_concrete_view(obj: object) -> bool:
    return (
        isinstance(obj, type)
        and issubclass(obj, Table)
        and bool(getattr(obj, "__pg_is_view__", False))
        and not obj.__pg_abstract__
    )


def _is_concrete_table(obj: object) -> bool:
    return (
        isinstance(obj, type)
        and issubclass(obj, (Table, TypeTable))
        and obj is not Table
        and obj is not TypeTable
        and not obj.__pg_abstract__
        and not bool(getattr(obj, "__pg_is_view__", False))
    )


def _is_routine(obj: object) -> bool:
    return not isinstance(obj, type) and callable(getattr(obj, "to_ddl", None))


def _routine_schemas(routine: RoutineSpec) -> set[str]:
    variants = getattr(routine, "variants", None)
    if isinstance(variants, Sequence):
        return {str(sch) for var in variants if (sch := getattr(var, "schema", None))}
    sch = getattr(routine, "schema", None)
    return {sch} if isinstance(sch, str) and sch else set()


def _collect_schemas(
    tables: Sequence[AnyTable],
    views: Sequence[type[Table]],
    routines: Sequence[RoutineSpec],
    *,
    default_schema: str,
) -> tuple[str, ...]:
    found = {
        tbl.__pg_schema__ or default_schema
        for tbl in tables
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None)
    }
    found.update(view.__pg_schema__ or default_schema for view in views)
    for routine in routines:
        found.update(_routine_schemas(routine))
    return tuple(sorted(found)) if found else (default_schema,)


@dataclass(frozen=True, kw_only=True, slots=True)
class FrozenRegistry:
    """Immutable schema snapshot produced by `Registry.freeze()`."""

    tables: tuple[AnyTable, ...]
    views: tuple[type[Table], ...] = ()
    routines: tuple[RoutineSpec, ...] = ()
    ir_specs: tuple[TableIrSpec, ...]
    _by_key: frozendict[tuple[str | None, str], AnyTable]

    def get(self, name: str, *, schema: str | None = None) -> AnyTable:
        key = (schema, name)
        if key not in self._by_key:
            raise KeyError(f"Table {name!r} (schema={schema!r}) is not in this FrozenRegistry")
        return self._by_key[key]

    def schemas(self, *, default_schema: str = "public") -> tuple[str, ...]:
        return _collect_schemas(
            self.tables, self.views, self.routines, default_schema=default_schema
        )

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
    """Unified schema manifest holding tables, views, and routines for runtime and migrations."""

    __slots__ = ("_frozen", "_routines", "_tables", "_views")

    def __init__(
        self,
        *tables: AnyTable,
        views: Sequence[type[Table]] = (),
        routines: Sequence[RoutineSpec] = (),
    ) -> None:
        self._tables: list[AnyTable] = []
        self._views: list[type[Table]] = []
        self._routines: list[RoutineSpec] = []
        self._frozen = False
        if tables or views or routines:
            self.register(*tables, views=views, routines=routines)

    @property
    def tables(self) -> tuple[AnyTable, ...]:
        return tuple(self._tables)

    @property
    def views(self) -> tuple[type[Table], ...]:
        return tuple(self._views)

    @property
    def routines(self) -> tuple[RoutineSpec, ...]:
        return tuple(self._routines)

    def schemas(self, *, default_schema: str = "public") -> tuple[str, ...]:
        return _collect_schemas(
            self._tables, self._views, self._routines, default_schema=default_schema
        )

    def _add_view(self, view: type[Table]) -> None:
        if not _is_concrete_view(view):
            raise SchemaLintError(
                f"Registry views= only accepts concrete pg.View/pg.MaterializedView subclasses, "
                f"got {view!r}"
            )
        if view not in self._views:
            self._views.append(view)

    def _add_routine(self, routine: RoutineSpec) -> None:
        if not _is_routine(routine):
            raise SchemaLintError(
                f"Registry routines= only accepts @pg.function or pgm.legacy_routines objects, "
                f"got {routine!r}"
            )
        if routine not in self._routines:
            self._routines.append(routine)

    def register(
        self,
        *tables: AnyTable,
        views: Sequence[type[Table]] = (),
        routines: Sequence[RoutineSpec] = (),
    ) -> Self:
        if self._frozen:
            raise SchemaLintError("Cannot register objects on an already-frozen Registry")
        for tbl in tables:
            raw: object = tbl  # typing-boundary: runtime guard for untyped callers
            if (
                isinstance(raw, type)
                and issubclass(raw, Table)
                and bool(getattr(raw, "__pg_is_view__", False))
                and not raw.__pg_abstract__
            ):
                self._add_view(raw)
                continue
            if not _is_concrete_table(raw):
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
        for view in views:
            self._add_view(view)
        for routine in routines:
            self._add_routine(routine)
        return self

    def freeze(self) -> FrozenRegistry:
        """Freeze all registered tables, views, and routines into an immutable schema IR."""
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
            views=tuple(self._views),
            routines=tuple(self._routines),
            ir_specs=tuple(ir_specs),
            _by_key=frozendict(by_key),
        )
