"""`Table` metaclass (`@dataclass_transform`) and `@disjoint_base` slotted base class."""

from collections.abc import Callable
from typing import ClassVar, Self, dataclass_transform, overload

from pydantic import GetCoreSchemaHandler
from pydantic_core import CoreSchema

from pgdorm._compat import disjoint_base
from pgdorm.enums import OnCommit
from pgdorm.model._expr import ExprBase, Extension, SchemaLintError
from pgdorm.model._fields import (
    ColBase,
    col,
    created_at,
    discriminator,
    fk,
    generated,
    jsonb,
    logical_fk,
    partition_key,
    public_id,
    self_fk,
    updated_at,
)
from pgdorm.model._rules import (
    DiscriminatedRootInfo,
    ExternalPartition,
    Generated,
    PartitionBy,
    Policy,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedPolicy,
    ResolvedTemporal,
    ResolvedUnique,
    TableConstraint,
    TableInfo,
    TableIrSpec,
    set_table_meta,
    sync_dunder_write,
    try_table_info,
)
from pgdorm.model._schema._instance import (
    TableAlias,
    eq_table_instance,
    init_table_instance,
    replace_table_instance,
    repr_table_instance,
)
from pgdorm.model._schema._meta_build import (
    build_slot_namespace,
    build_table_ir_spec,
    extract_inherited_meta,
    finalize_abstract_table,
    finalize_concrete_table,
    finalize_sti_variant,
    parse_table_meta_opts,
    validate_base_classes,
)
from pgdorm.model._schema._table_build import (
    capture_source_location,
    validate_class_namespace_guardrails,
)
from pgdorm.model._schema._type_table import TypeTable, TypeTableAlias

type AnyTable = type[Table | TypeTable]


@dataclass_transform(
    kw_only_default=True,
    field_specifiers=(
        col,
        fk,
        self_fk,
        logical_fk,
        public_id,
        created_at,
        updated_at,
        generated,
        discriminator,
        partition_key,
        jsonb,
    ),
)
class TableMeta(type):
    """Metaclass powering `pg.Table`, abstract mixins, temp/unlogged/read-only tables, and STI."""

    __pg_meta__: TableInfo
    __pg_append_only__: bool

    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, object],
        **class_kwargs: object,
    ) -> TableMeta:
        if cls_name == "Table" and not any(
            (m := try_table_info(b)) is not None and m.is_table for b in bases
        ):
            base_cls = super().__new__(mcs, cls_name, bases, namespace)
            set_table_meta(
                base_cls,
                TableInfo(is_table=True, abstract=True, table_cls=base_cls),
                ("is_table", "abstract"),
            )
            return base_cls

        opts = parse_table_meta_opts(cls_name, class_kwargs)
        validate_class_namespace_guardrails(cls_name, namespace)
        validate_base_classes(cls_name, bases)

        inh = extract_inherited_meta(bases)
        is_sti_variant = opts.variant is not None
        if inh.concrete_parent is not None and not is_sti_variant:
            raise SchemaLintError(
                f"{cls_name}: subclassing concrete table {inh.concrete_parent.__name__} requires "
                "`variant=<TypeTable.MEMBER>` for Single-Table Inheritance."
            )

        clean_ns, own_specs, own_anns = build_slot_namespace(namespace, bases, inh.cols)
        has_base_slots = bool(clean_ns.get("__pg_has_base_slots__", False)) or any(
            (m := try_table_info(b)) is not None and m.has_base_slots for b in bases
        )
        cls_obj = super().__new__(mcs, cls_name, bases, clean_ns)
        set_table_meta(
            cls_obj,
            TableInfo(
                is_table=True,
                abstract=opts.abstract,
                read_only=opts.read_only,
                temp_mode=opts.temp,
                unlogged=opts.unlogged,
                storage_params=opts.storage_params,
                optimistic_lock=opts.optimistic_lock,
                comment=opts.comment,
                frozen=False,
                source_location=capture_source_location(cls_obj),
                table_cls=cls_obj,
                has_base_slots=has_base_slots,
            ),
            (
                "is_table",
                "abstract",
                "read_only",
                "temp_mode",
                "unlogged",
                "storage_params",
                "optimistic_lock",
                "comment",
                "frozen",
                "source_location",
            ),
        )

        if opts.abstract:
            finalize_abstract_table(cls_obj, own_anns, own_specs, inh, opts)
            return cls_obj
        if is_sti_variant:
            finalize_sti_variant(cls_obj, own_anns, own_specs, inh, opts)
            return cls_obj
        finalize_concrete_table(cls_obj, own_anns, own_specs, inh, opts)
        return cls_obj

    def __setattr__(cls, name: str, value: object) -> None:
        super().__setattr__(name, value)
        sync_dunder_write(cls, name, value)


@disjoint_base
class Table(metaclass=TableMeta):
    """Base class for all PostgreSQL managed, temp, unlogged, and read-only tables."""

    __slots__ = ()

    __pg_meta__: ClassVar[TableInfo]
    __pg_append_only__: ClassVar[bool] = False
    __pg_is_table__: ClassVar[bool] = True
    __pg_is_type_table__: ClassVar[bool] = False
    __pg_abstract__: ClassVar[bool]
    __pg_schema__: ClassVar[str | None]
    __pg_table__: ClassVar[str]
    __pg_read_only__: ClassVar[bool]
    __pg_temp_mode__: ClassVar[OnCommit | None]
    __pg_unlogged__: ClassVar[bool]
    __pg_optimistic_lock__: ClassVar[bool]
    __pg_comment__: ClassVar[str | None]
    __pg_frozen__: ClassVar[bool]
    __pg_source_location__: ClassVar[tuple[str, int] | None]
    __pg_columns__: ClassVar[dict[str, ColBase]]
    __pg_column_order__: ClassVar[tuple[str, ...]]
    __pg_col_bits__: ClassVar[dict[str, int]]
    __pg_pk_order__: ClassVar[tuple[str, ...]]
    __pg_inheritance__: ClassVar[DiscriminatedRootInfo | None]
    __pg_sti_root__: ClassVar[type[Table] | None]
    __pg_variant__: ClassVar[object]
    __pg_variants__: ClassVar[dict[object, type[Table]]]
    __pg_variant_own_cols__: ClassVar[dict[object, tuple[str, ...]]]
    __pg_variant_required_cols__: ClassVar[dict[object, tuple[str, ...]]]
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]]
    __pg_logical_fks__: ClassVar[tuple[ResolvedForeignKey, ...]]
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]]
    __pg_resolved_indexes__: ClassVar[tuple[ResolvedIndex, ...]]
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]]
    __pg_resolved_excludes__: ClassVar[tuple[ResolvedExclude, ...]]
    __pg_resolved_checks__: ClassVar[tuple[ResolvedCheck, ...]]
    __pg_partition_by__: ClassVar[PartitionBy | None]
    __pg_external_partition__: ClassVar[ExternalPartition | None]
    __pg_extensions__: ClassVar[tuple[Extension, ...]]
    __pg_generated__: ClassVar[tuple[Generated, ...]]
    __pg_preserved_constraints__: ClassVar[tuple[str, ...]]
    __pg_filters__: ClassVar[tuple[Callable[[type[Table]], ExprBase | None], ...]]
    __pg_rls_enabled__: ClassVar[bool]
    __pg_rls_forced__: ClassVar[bool]
    __pg_resolved_policies__: ClassVar[tuple[ResolvedPolicy, ...]]

    _pg_supplied_mask: ClassVar[int]
    _pg_omitted_mask: ClassVar[int]
    _pg_xmin: ClassVar[int | None]

    def __init__(self, **kwargs: object) -> None:
        init_table_instance(self, kwargs)

    @property
    def xmin(self) -> int | None:
        return self._pg_xmin

    def __replace__(self, **changes: object) -> Self:
        return replace_table_instance(self, changes)

    def __eq__(self, other: object) -> bool:
        return eq_table_instance(self, other)

    __hash__: ClassVar[None] = None

    def __repr__(self) -> str:
        return repr_table_instance(self)

    @classmethod
    def alias(cls, name: str) -> TableAlias:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Table alias must be a non-empty string.")
        return TableAlias(cls, name)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return ()

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return ()

    @classmethod
    def __default_filter__(cls) -> ExprBase | None:
        return None

    @classmethod
    def __policies__(cls) -> tuple[Policy, ...]:
        return ()

    @classmethod
    def __preserved_constraints__(cls) -> tuple[str, ...]:
        return ()

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        return build_table_ir_spec(cls)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: object, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        _ = source_type
        from pgdorm.model._schema._pydantic import build_table_core_schema  # noqa: PLC0415

        return build_table_core_schema(cls, handler)


def _update_table_masks(instance: object, bit: int) -> None:
    assert isinstance(instance, Table)
    object.__setattr__(instance, "_pg_supplied_mask", instance._pg_supplied_mask | bit)
    object.__setattr__(instance, "_pg_omitted_mask", instance._pg_omitted_mask & ~bit)


ColBase._mask_updater = staticmethod(_update_table_masks)


@overload
def alias(table: type[Table], name: str) -> TableAlias: ...
@overload
def alias(table: type[TypeTable], name: str) -> TypeTableAlias: ...
def alias(table: AnyTable, name: str) -> TableAlias | TypeTableAlias:
    """Create a `TableAlias` or `TypeTableAlias` even when a table declares an `alias` column."""
    meta = try_table_info(table)
    if meta is None or (not meta.is_table and not meta.is_type_table):
        raise TypeError(f"pgd.alias() expects a Table or TypeTable subclass, got {table!r}")
    if meta.abstract:
        raise TypeError(f"Cannot alias abstract {table.__name__}.")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Table alias must be a non-empty string.")
    if meta.is_type_table:
        assert issubclass(table, TypeTable)
        return TypeTableAlias(table, name)
    return TableAlias(table, name)
