"""Composable `Registry` and `FrozenRegistry` schema containers."""

from collections.abc import Iterable, Mapping, Sequence

from pgdorm._compat import frozendict
from pgdorm.model._expr import Extension, SchemaLintError
from pgdorm.model._rules import (
    Role,
    TableIrSpec,
    _merge_extensions,
    freeze_table_meta,
    validate_schema_set,
)
from pgdorm.model._schema._describe import (
    ColumnDescription,
    ForeignKeyDescription,
    SchemaDescription,
    TableDescription,
    describe_tables,
)
from pgdorm.model._schema._meta import AnyTable, Table
from pgdorm.model._schema._type_table import TypeTable


def _normalize_extensions_arg(extensions: Iterable[Extension | str]) -> tuple[Extension, ...]:
    if isinstance(extensions, (str, bytes)):
        raise TypeError(
            "Registry(extensions=...) expects a sequence of Extension/str, not a bare str."
        )
    out: list[Extension] = []
    for item in extensions:
        if isinstance(item, Extension):
            out.append(item)
        elif isinstance(item, str):
            out.append(Extension(item))
        else:
            raise SchemaLintError(
                f"Registry extensions must be pg.Extension or str, got {type(item).__name__}"
            )
    return _merge_extensions(out)


def _merge_roles(roles: Iterable[Role]) -> tuple[Role, ...]:
    by_name: dict[str, Role] = {}
    for role in roles:
        if not isinstance(role, Role):
            raise SchemaLintError(f"Registry roles must be pg.Role instances, got {role!r}")
        prev = by_name.get(role.name)
        if prev is not None and prev != role:
            raise SchemaLintError(
                f"Conflicting pg.Role definitions for '{role.name}': {prev!r} vs {role!r}"
            )
        by_name[role.name] = role
    return tuple(by_name.values())


def _is_concrete_table_or_type(item: object) -> bool:
    return isinstance(item, type) and issubclass(item, (Table, TypeTable))


type RegistryItem = AnyTable | Registry | FrozenRegistry


def _flatten_registry_items(
    items: tuple[object, ...],
) -> tuple[list[AnyTable], list[Role], list[Extension]]:
    tables: list[AnyTable] = []
    roles: list[Role] = []
    exts: list[Extension] = []
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            tables.extend(item.tables)
            roles.extend(item.roles)
            exts.extend(item.extensions)
        elif isinstance(item, type) and issubclass(item, (Table, TypeTable)):
            if item.__pg_meta__.abstract:
                raise SchemaLintError(
                    "Registry only accepts concrete Table/TypeTable subclasses, "
                    f"got abstract {item.__name__}."
                )
            tables.append(item)
        else:
            raise TypeError(f"Registry expects Table, TypeTable, or Registry, got {item!r}")
    return tables, roles, exts


def _dedup_tables(tables: Iterable[AnyTable]) -> tuple[AnyTable, ...]:
    out: list[AnyTable] = []
    seen: set[int] = set()
    for t in tables:
        if id(t) not in seen:
            seen.add(id(t))
            out.append(t)
    return tuple(out)


class FrozenRegistry:
    """Immutable validated schema registry produced by `Registry.freeze()`."""

    __slots__ = ("_by_key", "extensions", "ir_specs", "roles", "tables")
    tables: tuple[AnyTable, ...]
    roles: tuple[Role, ...]
    extensions: tuple[Extension, ...]
    ir_specs: tuple[TableIrSpec, ...]
    _by_key: Mapping[tuple[str | None, str], AnyTable]

    def __init__(
        self,
        tables: tuple[AnyTable, ...],
        roles: tuple[Role, ...],
        extensions: tuple[Extension, ...],
        ir_specs: tuple[TableIrSpec, ...],
        by_key: Mapping[tuple[str | None, str], AnyTable],
    ) -> None:
        self.tables = tables
        self.roles = roles
        self.extensions = extensions
        self.ir_specs = ir_specs
        self._by_key = by_key

    def get(self, table_name: str, *, schema: str | None = None) -> AnyTable:
        if schema is not None:
            key = (schema, table_name)
            if key in self._by_key:
                return self._by_key[key]
            raise KeyError(f"Table {schema}.{table_name} not found in FrozenRegistry.")
        matches = [t for (_, n), t in self._by_key.items() if n == table_name]
        if not matches:
            raise KeyError(f"Table {table_name!r} not found in FrozenRegistry.")
        if len(matches) > 1:
            schemas = sorted(s or "" for (s, n) in self._by_key if n == table_name)
            raise ValueError(
                f"Ambiguous table name {table_name!r} in FrozenRegistry (schemas: {schemas}); "
                "pass explicit `schema=`."
            )
        return matches[0]

    def replace(self, *items: RegistryItem) -> Registry:
        return Registry(*self.tables, roles=self.roles, extensions=self.extensions).replace(*items)

    def __or__(self, other: RegistryItem) -> Registry:
        return Registry(*self.tables, roles=self.roles, extensions=self.extensions) | other

    def __add__(self, other: RegistryItem) -> Registry:
        return self | other

    def schemas(self, *, default_schema: str | None = None) -> tuple[str, ...]:
        seen: list[str] = []
        for t in self.tables:
            s = t.__pg_meta__.schema or default_schema
            if s and s not in seen:
                seen.append(s)
        if not seen and default_schema:
            seen.append(default_schema)
        return tuple(seen)

    def describe(self, *, exclude_secret: bool = False) -> SchemaDescription:
        return describe_tables(
            self.tables, self.roles, self.extensions, exclude_secret=exclude_secret
        )

    def to_svg_erd(self, *, focus: Sequence[AnyTable] | None = None) -> str:
        from pgdorm.model._schema._erd import to_svg_erd  # noqa: PLC0415

        return to_svg_erd(self, focus=focus)


class Registry:
    """Composable single-source schema registry of tables, type tables, roles, and extensions."""

    __slots__ = ("_extensions", "_frozen", "_roles", "_tables")
    _tables: list[AnyTable]
    _roles: list[Role]
    _extensions: list[Extension]
    _frozen: bool

    def __init__(
        self,
        *items: RegistryItem,
        roles: Sequence[Role] = (),
        extensions: Sequence[Extension | str] = (),
    ) -> None:
        tables, flat_roles, flat_exts = _flatten_registry_items(items)
        self._tables = list(_dedup_tables(tables))
        self._roles = list(_merge_roles((*flat_roles, *roles)))
        self._extensions = list(
            _merge_extensions((*flat_exts, *_normalize_extensions_arg(extensions)))
        )
        self._frozen = False

    @property
    def tables(self) -> tuple[AnyTable, ...]:
        return tuple(self._tables)

    @property
    def roles(self) -> tuple[Role, ...]:
        return tuple(self._roles)

    @property
    def extensions(self) -> tuple[Extension, ...]:
        return tuple(self._extensions)

    def register(
        self,
        *items: RegistryItem,
        roles: Sequence[Role] = (),
        extensions: Sequence[Extension | str] = (),
    ) -> Registry:
        if self._frozen:
            raise SchemaLintError("Cannot register tables onto an already-frozen pg.Registry.")
        tables, flat_roles, flat_exts = _flatten_registry_items(items)
        self._tables = list(_dedup_tables((*self._tables, *tables)))
        self._roles = list(_merge_roles((*self._roles, *flat_roles, *roles)))
        self._extensions = list(
            _merge_extensions(
                (*self._extensions, *flat_exts, *_normalize_extensions_arg(extensions))
            )
        )
        return self

    def replace(self, *items: RegistryItem) -> Registry:
        incoming, flat_roles, flat_exts = _flatten_registry_items(items)
        inc_keys = {(t.__pg_meta__.schema, t.__pg_meta__.table): t for t in incoming}
        kept = [
            t for t in self._tables if (t.__pg_meta__.schema, t.__pg_meta__.table) not in inc_keys
        ]
        return Registry(
            *kept,
            *incoming,
            roles=_merge_roles((*self._roles, *flat_roles)),
            extensions=_merge_extensions((*self._extensions, *flat_exts)),
        )

    def __or__(self, other: RegistryItem) -> Registry:
        if isinstance(other, (Registry, FrozenRegistry)) or _is_concrete_table_or_type(other):
            return Registry(self, other)
        return NotImplemented

    def __add__(self, other: RegistryItem) -> Registry:
        return self | other

    def freeze(self) -> FrozenRegistry:
        dedup_roots: list[AnyTable] = []
        seen_ids: set[int] = set()
        for t in self._tables:
            root_raw = t.__pg_meta__.sti_root
            root: AnyTable = (
                root_raw
                if isinstance(root_raw, type) and issubclass(root_raw, (Table, TypeTable))
                else t
            )
            if id(root) not in seen_ids:
                seen_ids.add(id(root))
                dedup_roots.append(root)
        validate_schema_set(dedup_roots, roles=self._roles)
        by_key: dict[tuple[str | None, str], AnyTable] = {}
        ir_specs: list[TableIrSpec] = []
        for t in dedup_roots:
            freeze_table_meta(t)
            meta = t.__pg_meta__
            by_key[(meta.schema, meta.table)] = t
            if not meta.read_only:
                ir_specs.append(t._to_ir_spec())
        self._frozen = True
        return FrozenRegistry(
            tables=tuple(dedup_roots),
            roles=tuple(self._roles),
            extensions=tuple(self._extensions),
            ir_specs=tuple(ir_specs),
            by_key=frozendict(by_key),
        )

    def schemas(self, *, default_schema: str | None = None) -> tuple[str, ...]:
        seen: list[str] = []
        for t in self.tables:
            s = t.__pg_meta__.schema or default_schema
            if s and s not in seen:
                seen.append(s)
        if not seen and default_schema:
            seen.append(default_schema)
        return tuple(seen)

    def describe(self, *, exclude_secret: bool = False) -> SchemaDescription:
        return describe_tables(
            self.tables, self.roles, self.extensions, exclude_secret=exclude_secret
        )

    def to_svg_erd(self, *, focus: Sequence[AnyTable] | None = None) -> str:
        from pgdorm.model._schema._erd import to_svg_erd  # noqa: PLC0415

        return to_svg_erd(self, focus=focus)


__all__ = [
    "ColumnDescription",
    "ForeignKeyDescription",
    "FrozenRegistry",
    "Registry",
    "SchemaDescription",
    "TableDescription",
]
