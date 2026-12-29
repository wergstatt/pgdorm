"""Unified frozen slotted table metadata (`TableInfo` / `__pg_meta__`) and sync helpers."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from operator import attrgetter
from typing import Protocol, runtime_checkable

from pgdorm._compat import frozendict
from pgdorm.model._expr import (
    ExprBase,
    Extension,
    TableMetaBase,
    _FieldSpec,
    try_table_meta,
)
from pgdorm.model._fields import ColBase
from pgdorm.model._rules._ir import (
    DiscriminatedRootInfo,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
)
from pgdorm.model._rules._partitions import ExternalPartition, Generated, PartitionBy
from pgdorm.model._rules._rbac import ResolvedPolicy


@dataclass(frozen=True, kw_only=True, slots=True)
class TableInfo(TableMetaBase):
    """Unified immutable metadata attached at `__pg_meta__` on Table, TypeTable, and aliases."""

    unlogged: bool = False
    storage_params: tuple[tuple[str, str], ...] = ()
    optimistic_lock: bool = False
    comment: str | None = None
    frozen: bool = False
    source_location: tuple[str, int] | None = None
    columns: Mapping[str, ColBase] = field(default_factory=frozendict)
    column_order: tuple[str, ...] = ()
    col_bits: Mapping[str, int] = field(default_factory=frozendict)
    base_col_names: frozenset[str] = frozenset()
    codes: Mapping[int, str] = field(default_factory=frozendict)
    code_fn: Callable[..., object] | None = None
    inheritance: DiscriminatedRootInfo | None = None
    sti_root: type[object] | None = None
    variant: object = None
    variants: Mapping[object, type[object]] = field(default_factory=frozendict)
    variant_own_cols: Mapping[object, tuple[str, ...]] = field(default_factory=frozendict)
    variant_required_cols: Mapping[object, tuple[str, ...]] = field(default_factory=frozendict)
    resolved_fks: tuple[ResolvedForeignKey, ...] = ()
    logical_fks: tuple[ResolvedForeignKey, ...] = ()
    resolved_uniques: tuple[ResolvedUnique, ...] = ()
    resolved_indexes: tuple[ResolvedIndex, ...] = ()
    resolved_temporal: tuple[ResolvedTemporal, ...] = ()
    resolved_excludes: tuple[ResolvedExclude, ...] = ()
    resolved_checks: tuple[ResolvedCheck, ...] = ()
    partition_by: PartitionBy | None = None
    external_partition: ExternalPartition | None = None
    extensions: tuple[Extension, ...] = ()
    generated: tuple[Generated, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    filters: tuple[Callable[[type[object]], ExprBase | None], ...] = ()
    rls_enabled: bool = False
    rls_forced: bool = False
    resolved_policies: tuple[ResolvedPolicy, ...] = ()
    field_specs: Mapping[str, _FieldSpec] = field(default_factory=frozendict)
    has_base_slots: bool = False

    @staticmethod
    def try_of(obj: object) -> TableInfo | None:
        """Return the `TableInfo` attached to a Table, TypeTable, or alias, or None."""
        meta = try_table_meta(obj)
        return meta if isinstance(meta, TableInfo) else None

    @staticmethod
    def of(obj: object) -> TableInfo:
        """Return the `TableInfo` for a Table, TypeTable, or alias, raising TypeError if absent."""
        meta = TableInfo.try_of(obj)
        if meta is None:
            raise TypeError(f"Expected a pgdorm Table, TypeTable, or alias, got {obj!r}")
        return meta


RESOLVED_CONSTRAINT_SYNC_FIELDS: tuple[str, ...] = (
    "resolved_fks",
    "logical_fks",
    "resolved_uniques",
    "resolved_indexes",
    "resolved_temporal",
    "resolved_excludes",
    "resolved_checks",
    "partition_by",
    "external_partition",
    "extensions",
)

TYPE_TABLE_BASE_SYNC_FIELDS: tuple[str, ...] = (
    "is_type_table",
    "abstract",
    "schema",
    "code_fn",
    "comment",
    "read_only",
    "temp_mode",
    "unlogged",
    "rls_enabled",
    "rls_forced",
    "resolved_policies",
    "resolved_fks",
    "logical_fks",
    "resolved_uniques",
    "resolved_indexes",
    "resolved_temporal",
    "resolved_excludes",
    "resolved_checks",
    "extensions",
    "frozen",
)


_FIELD_TO_DUNDER: dict[str, str] = {
    "is_table": "__pg_is_table__",
    "is_type_table": "__pg_is_type_table__",
    "abstract": "__pg_abstract__",
    "schema": "__pg_schema__",
    "table": "__pg_table__",
    "alias": "__pg_alias__",
    "table_cls": "__pg_table_cls__",
    "read_only": "__pg_read_only__",
    "temp_mode": "__pg_temp_mode__",
    "unlogged": "__pg_unlogged__",
    "storage_params": "__pg_storage_params__",
    "optimistic_lock": "__pg_optimistic_lock__",
    "comment": "__pg_comment__",
    "frozen": "__pg_frozen__",
    "source_location": "__pg_source_location__",
    "columns": "__pg_columns__",
    "column_order": "__pg_column_order__",
    "col_bits": "__pg_col_bits__",
    "pk_order": "__pg_pk_order__",
    "base_col_names": "__pg_base_col_names__",
    "codes": "__pg_codes__",
    "code_fn": "__pg_code_fn__",
    "inheritance": "__pg_inheritance__",
    "sti_root": "__pg_sti_root__",
    "variant": "__pg_variant__",
    "variants": "__pg_variants__",
    "variant_own_cols": "__pg_variant_own_cols__",
    "variant_required_cols": "__pg_variant_required_cols__",
    "resolved_fks": "__pg_resolved_fks__",
    "logical_fks": "__pg_logical_fks__",
    "resolved_uniques": "__pg_resolved_uniques__",
    "resolved_indexes": "__pg_resolved_indexes__",
    "resolved_temporal": "__pg_resolved_temporal__",
    "resolved_excludes": "__pg_resolved_excludes__",
    "resolved_checks": "__pg_resolved_checks__",
    "partition_by": "__pg_partition_by__",
    "external_partition": "__pg_external_partition__",
    "extensions": "__pg_extensions__",
    "generated": "__pg_generated__",
    "preserved_constraints": "__pg_preserved_constraints__",
    "filters": "__pg_filters__",
    "rls_enabled": "__pg_rls_enabled__",
    "rls_forced": "__pg_rls_forced__",
    "resolved_policies": "__pg_resolved_policies__",
    "field_specs": "__pg_field_specs__",
    "has_base_slots": "__pg_has_base_slots__",
}

_FIELD_MIRRORS: dict[str, tuple[str, Callable[[TableInfo], object]]] = {
    fname: (dunder, attrgetter(fname)) for fname, dunder in _FIELD_TO_DUNDER.items()
}
_DUNDER_TO_FIELD: dict[str, str] = {dunder: fname for fname, dunder in _FIELD_TO_DUNDER.items()}


try_table_info = TableInfo.try_of
table_info = TableInfo.of


def set_table_meta(
    cls: type[object],
    info: TableInfo,
    sync_fields: tuple[str, ...] = (),
) -> TableInfo:
    """Attach `info` at `cls.__pg_meta__` and mirror `sync_fields` to legacy `__pg_*__` dunders."""
    type.__setattr__(cls, "__pg_meta__", info)
    for fname in sync_fields:
        dunder, getter = _FIELD_MIRRORS[fname]
        val = (
            staticmethod(info.code_fn)
            if fname == "code_fn" and info.code_fn is not None
            else getter(info)
        )
        type.__setattr__(cls, dunder, val)
    return info


def sync_dunder_write(cls: type[object], name: str, value: object) -> None:
    """Mirror external writes to legacy `__pg_*__` dunders into `cls.__pg_meta__`."""
    fname = _DUNDER_TO_FIELD.get(name)
    if fname is not None and (meta := try_table_info(cls)) is not None:
        type.__setattr__(cls, "__pg_meta__", replace(meta, **{fname: value}))


def freeze_table_meta(cls: type[object]) -> None:
    """Mark a concrete Table/TypeTable class frozen in both `__pg_meta__` and `__pg_frozen__`."""
    set_table_meta(cls, replace(table_info(cls), frozen=True), ("frozen",))


@runtime_checkable
class HasTables(Protocol):
    """Structural protocol satisfied by `Registry` and `FrozenRegistry`."""

    @property
    def tables(self) -> Iterable[object]: ...


__all__ = [
    "RESOLVED_CONSTRAINT_SYNC_FIELDS",
    "TYPE_TABLE_BASE_SYNC_FIELDS",
    "HasTables",
    "TableInfo",
    "freeze_table_meta",
    "set_table_meta",
    "sync_dunder_write",
    "table_info",
    "try_table_info",
]
