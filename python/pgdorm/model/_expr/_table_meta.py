"""Layer-0 base and accessor for unified frozen `TableInfo` (`__pg_meta__`) metadata."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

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


@runtime_checkable
class _ShapeScopeProto(Protocol):
    @property
    def __pg_shape_name__(self) -> str: ...


@runtime_checkable
class _AliasScopeProto(Protocol):
    @property
    def alias_name(self) -> str: ...


@runtime_checkable
class _NamedScopeProto(Protocol):
    @property
    def name(self) -> str: ...


type ScopeSource = type | _ShapeScopeProto | _AliasScopeProto | _NamedScopeProto


def scope_entry_of(src: ScopeSource) -> tuple[str, str | None]:
    """Return `(visible_name, schema | None)` for a Table, Shape, CTE, lateral, or function."""
    if (meta := try_table_meta(src)) is not None:
        name = meta.alias or meta.table
        schema = None if meta.temp_mode is not None else meta.schema
        return (name, schema)
    if isinstance(src, _ShapeScopeProto):
        if not src.__pg_shape_name__:
            raise TypeError(f"Cannot add abstract Shape {src!r} to query table scope")
        return (src.__pg_shape_name__, None)
    if isinstance(src, _AliasScopeProto):
        return (src.alias_name, None)
    if isinstance(src, _NamedScopeProto) and isinstance(src.name, str):
        return (src.name, None)
    raise TypeError(f"Unsupported table-scope source: {src!r}")


def table_scope_for(*sources: ScopeSource) -> dict[str, str | None]:
    """Build a `{visible_name: schema | None}` scope mapping (`scope[name] = None` for Shapes)."""
    return dict(scope_entry_of(src) for src in sources)
