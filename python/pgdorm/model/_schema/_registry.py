from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from pgdorm._compat import frozendict
from pgdorm._pgdorm import render_svg_erd
from pgdorm.model._expr import Extension, Role, SchemaLintError
from pgdorm.model._fields import StiVariantInfo, TableIrSpec
from pgdorm.model._rules import validate_schema_set
from pgdorm.model._schema._describe import SchemaDescription, describe_registry_tables
from pgdorm.model._schema._table import AnyTable, Table
from pgdorm.model._schema._type_table import TypeTable

type RegistryItem = AnyTable | Registry | FrozenRegistry


def _is_concrete_table(obj: object) -> bool:
    return (
        isinstance(obj, type)
        and issubclass(obj, (Table, TypeTable))
        and obj is not Table
        and obj is not TypeTable
        and not obj.__pg_abstract__
    )


def _physical_table(raw: object) -> AnyTable:
    if not _is_concrete_table(raw):
        raise SchemaLintError(
            f"Registry only accepts concrete pg.Table/pg.TypeTable subclasses or Registries, "
            f"got {raw!r}"
        )
    # typing-boundary: _is_concrete_table narrows raw to a concrete Table/TypeTable subclass
    tbl: AnyTable = raw  # ty: ignore[invalid-assignment]
    if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
        return tbl.__pg_inheritance__.root
    return tbl


def _iter_tables(items: Sequence[RegistryItem]) -> list[AnyTable]:
    out: list[AnyTable] = []
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            for tbl in item.tables:
                if tbl not in out:
                    out.append(tbl)
        else:
            physical = _physical_table(item)
            if physical not in out:
                out.append(physical)
    return out


def _merge_roles(target: list[Role], incoming: Sequence[Role]) -> None:
    by_name = {r.name: r for r in target}
    for role in incoming:
        if not isinstance(role, Role):
            raise SchemaLintError(f"Registry roles must be pg.Role instances, got {role!r}")
        prev = by_name.get(role.name)
        if prev is None:
            by_name[role.name] = role
            target.append(role)
        elif prev != role:
            raise SchemaLintError(f"Conflicting pg.Role definitions for {role.name!r} in Registry.")


def _iter_roles(items: Sequence[RegistryItem], extra_roles: Sequence[Role]) -> list[Role]:
    out: list[Role] = []
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            _merge_roles(out, item.roles)
    _merge_roles(out, extra_roles)
    return out


def _merge_extensions(target: list[Extension], incoming: Sequence[Extension | str]) -> None:
    if isinstance(incoming, (str, bytes)):
        raise TypeError(
            "Registry extensions must be a sequence of pg.Extension or str, not a bare str."
        )
    by_name = {e.name: e for e in target}
    for raw in incoming:
        if isinstance(raw, Extension):
            ext = raw
        elif isinstance(raw, str):
            ext = Extension(raw)
        else:
            raise SchemaLintError(
                f"Registry extensions must be pg.Extension or str instances, got {raw!r}"
            )
        prev = by_name.get(ext.name)
        if prev is None:
            by_name[ext.name] = ext
            target.append(ext)
        elif prev != ext:
            raise SchemaLintError(
                f"Conflicting pg.Extension definitions for {ext.name!r} in Registry."
            )


def _iter_extensions(
    items: Sequence[RegistryItem], extra_extensions: Sequence[Extension | str]
) -> list[Extension]:
    out: list[Extension] = []
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            _merge_extensions(out, item.extensions)
    _merge_extensions(out, extra_extensions)
    return out


def _replace_tables(
    base: Sequence[AnyTable],
    replacements: Sequence[AnyTable],
    *,
    roles: Sequence[Role] = (),
    extensions: Sequence[Extension] = (),
) -> Registry:
    resolved = [_physical_table(t) for t in replacements]
    by_key = {(t.__pg_schema__, t.__pg_table__): t for t in resolved}
    out: list[AnyTable] = []
    seen_keys: set[tuple[str | None, str]] = set()
    for tbl in base:
        key = (tbl.__pg_schema__, tbl.__pg_table__)
        out.append(by_key.get(key, tbl))
        seen_keys.add(key)
    for tbl in resolved:
        key = (tbl.__pg_schema__, tbl.__pg_table__)
        if key not in seen_keys:
            out.append(tbl)
            seen_keys.add(key)
    return Registry(*out, roles=roles, extensions=extensions)


def _collect_schemas(
    tables: Sequence[AnyTable],
    *,
    default_schema: str,
) -> tuple[str, ...]:
    found = {
        tbl.__pg_schema__ or default_schema
        for tbl in tables
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None)
    }
    return tuple(sorted(found)) if found else (default_schema,)


def _combine_registry(left: Registry | FrozenRegistry, other: object) -> Registry:
    if isinstance(other, (Registry, FrozenRegistry)) or _is_concrete_table(other):
        # typing-boundary: isinstance/_is_concrete_table narrows other to RegistryItem
        item: RegistryItem = other  # ty: ignore[invalid-assignment]
        return Registry(left, item)
    return NotImplemented


@dataclass(frozen=True, kw_only=True, slots=True)
class FrozenRegistry:
    """Immutable schema snapshot produced by `Registry.freeze()`."""

    tables: tuple[AnyTable, ...]
    ir_specs: tuple[TableIrSpec, ...]
    roles: tuple[Role, ...] = ()
    extensions: tuple[Extension, ...] = ()
    _by_key: frozendict[tuple[str | None, str], AnyTable]

    def get(self, name: str, *, schema: str | None = None) -> AnyTable:
        key = (schema, name)
        if key not in self._by_key:
            raise KeyError(f"Table {name!r} (schema={schema!r}) is not in this FrozenRegistry")
        return self._by_key[key]

    def schemas(self, *, default_schema: str = "public") -> tuple[str, ...]:
        return _collect_schemas(self.tables, default_schema=default_schema)

    def replace(self, *tables: AnyTable) -> Registry:
        return _replace_tables(self.tables, tables, roles=self.roles, extensions=self.extensions)

    def __or__(self, other: RegistryItem) -> Registry:
        return _combine_registry(self, other)

    def __add__(self, other: RegistryItem) -> Registry:
        return _combine_registry(self, other)

    def to_svg_erd(self, *, focus: Sequence[AnyTable] = ()) -> str:
        return to_svg_erd(self, focus=focus)

    def describe(self, *, exclude_secret: bool = False) -> SchemaDescription:
        """Return a deterministic, zero-DB-call semantic summary of this frozen registry."""
        return describe_registry_tables(
            self.tables,
            schemas=self.schemas(),
            roles=self.roles,
            extensions=self.extensions,
            exclude_secret=exclude_secret,
        )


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
    """Composable schema manifest holding tables, roles, and extensions."""

    __slots__ = ("_extensions", "_frozen", "_roles", "_tables")

    def __init__(
        self,
        *items: RegistryItem,
        roles: Sequence[Role] = (),
        extensions: Sequence[Extension | str] = (),
    ) -> None:
        self._tables: list[AnyTable] = []
        self._roles: list[Role] = []
        self._extensions: list[Extension] = []
        self._frozen = False
        if items or roles or extensions:
            self.register(*items, roles=roles, extensions=extensions)

    @property
    def tables(self) -> tuple[AnyTable, ...]:
        return tuple(self._tables)

    @property
    def roles(self) -> tuple[Role, ...]:
        return tuple(self._roles)

    @property
    def extensions(self) -> tuple[Extension, ...]:
        return tuple(self._extensions)

    def schemas(self, *, default_schema: str = "public") -> tuple[str, ...]:
        return _collect_schemas(self._tables, default_schema=default_schema)

    def register(
        self,
        *items: RegistryItem,
        roles: Sequence[Role] = (),
        extensions: Sequence[Extension | str] = (),
    ) -> Self:
        if self._frozen:
            raise SchemaLintError("Cannot register objects on an already-frozen Registry")
        for tbl in _iter_tables(items):
            if tbl not in self._tables:
                self._tables.append(tbl)
        _merge_roles(self._roles, _iter_roles(items, roles))
        _merge_extensions(self._extensions, _iter_extensions(items, extensions))
        return self

    def replace(self, *tables: AnyTable) -> Registry:
        """Return a new `Registry` replacing tables that match `(schema, table_name)`."""
        return _replace_tables(self._tables, tables, roles=self._roles, extensions=self._extensions)

    def __or__(self, other: RegistryItem) -> Registry:
        return _combine_registry(self, other)

    def __add__(self, other: RegistryItem) -> Registry:
        return _combine_registry(self, other)

    def to_svg_erd(self, *, focus: Sequence[AnyTable] = ()) -> str:
        return to_svg_erd(self, focus=focus)

    def describe(self, *, exclude_secret: bool = False) -> SchemaDescription:
        """Return a deterministic, zero-DB-call semantic summary of this registry."""
        return describe_registry_tables(
            self._tables,
            schemas=self.schemas(),
            roles=self._roles,
            extensions=self._extensions,
            exclude_secret=exclude_secret,
        )

    def freeze(self) -> FrozenRegistry:
        """Freeze all registered tables, roles, and extensions into an immutable schema IR."""
        validate_schema_set(self._tables, roles=self._roles)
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
            roles=tuple(self._roles),
            extensions=tuple(self._extensions),
            _by_key=frozendict(by_key),
        )


def _iter_erd_tables(targets: Sequence[RegistryItem]) -> tuple[AnyTable, ...]:
    out: list[AnyTable] = []
    for item in targets:
        if isinstance(item, (Registry, FrozenRegistry)):
            for tbl in item.tables:
                if not tbl.__pg_read_only__ and tbl not in out:
                    out.append(tbl)
        elif item not in out:
            out.append(item)
    return tuple(out)


def to_svg_erd(*targets: RegistryItem, focus: Sequence[AnyTable] = ()) -> str:
    """Render an SVG entity-relationship diagram for tables and/or registries."""
    tables = _iter_erd_tables(targets)
    roles = _iter_roles(targets, ())
    validate_schema_set(tables, roles=roles)
    return render_svg_erd([t._to_ir_spec() for t in tables], [t.__pg_table__ for t in focus])
