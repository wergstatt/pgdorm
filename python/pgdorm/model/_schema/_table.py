from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import (
    Any,
    ClassVar,
    Self,
    dataclass_transform,
    get_type_hints,
)

import pgdorm.model._fields as _spec
from pgdorm._compat import disjoint_base, frozendict
from pgdorm.enums import OnCommit, _require_opt_enum
from pgdorm.model._expr import (
    BoolPredicate,
    Extension,
    PgValue,
    SchemaLintError,
    TypeFormLike,
    UnsetType,
    _FieldSpec,
    validate_comment,
)
from pgdorm.model._fields import (
    PLAIN_INHERITANCE,
    ColBase,
    ExternalPartition,
    InheritanceInfo,
    PartitionBy,
    PydanticCoreSchema,
    PydanticSchemaHandler,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedPolicy,
    ResolvedTemporal,
    ResolvedUnique,
    StiVariantInfo,
    TableIrSpec,
    TableMeta,
    alias_table,
    extract_class_annotations,
)
from pgdorm.model._rules import (
    resolve_constraints,
    resolve_generated,
    resolve_policies,
    resolve_preserved_constraints,
    validate_primary_key,
    validate_stamp_ignores,
    validate_unlogged_table,
)
from pgdorm.model._schema._table_builder import (
    TableIdentitySpec,
    collect_table_own_columns,
    commit_sti_variant_columns,
    configure_sti_or_physical_identity,
    propagate_sti_variant_constraints,
    register_mixin_specs,
    seed_inherited_columns,
    validate_sti_variant_constraints,
    validate_table_subclass_kwargs,
)
from pgdorm.model._schema._table_inst import (
    equal_table_instances,
    format_table_repr,
    init_table_instance,
    refresh_col_masks,
    replace_table_instance,
)
from pgdorm.model._schema._table_slots import (
    TableFilter,
    build_table_ir_spec_checked,
    collect_default_filters,
    configure_abstract_rls,
    configure_table_rls,
    extract_rls_kwargs,
    find_abstract_schema,
    find_concrete_parent,
    find_sti_root_in_mro,
    validate_default_filters,
    validate_table_class_attrs,
)
from pgdorm.model._schema._type_table import TypeTable, _TableSchemaAttrs


@dataclass(frozen=True, kw_only=True, slots=True)
class _TableFinalizeCtx:
    all_hints: dict[str, TypeFormLike]
    own_anns: dict[str, TypeFormLike]
    sti_root: type[Table] | None
    validated_variant: Enum | None
    read_only: bool
    rls: bool | None
    force_rls: bool | None


@disjoint_base
@dataclass_transform(kw_only_default=True, field_specifiers=_spec.FIELD_SPECIFIERS)
class Table(_TableSchemaAttrs, metaclass=TableMeta):
    __slots__ = ("_pg_omitted_mask", "_pg_supplied_mask", "_pg_xmin")
    __hash__ = None
    _pg_omitted_mask: int
    _pg_supplied_mask: int
    _pg_xmin: int | None
    __name__: ClassVar[str]
    __qualname__: ClassVar[str]
    __pg_schema__: ClassVar[str | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_temp_mode__: ClassVar[OnCommit | None] = None
    __pg_abstract__: ClassVar[bool] = False
    __pg_read_only__: ClassVar[bool] = False
    __pg_optimistic_lock__: ClassVar[bool] = False
    __pg_frozen__: ClassVar[bool] = False
    __pg_is_type_table__: ClassVar[bool] = False
    __pg_type_enum__: ClassVar[type[Enum] | None] = None
    __pg_type_seeds__: ClassVar[tuple[tuple[Enum, str], ...]] = ()
    __pg_mixin_specs__: ClassVar[dict[str, tuple[TypeFormLike, _FieldSpec]]] = {}
    __pg_mixin_order__: ClassVar[tuple[str, ...]] = ()
    __pg_inheritance__: ClassVar[InheritanceInfo[type[Table]]] = PLAIN_INHERITANCE
    __pg_variants__: ClassVar[dict[Enum, type[Table]]] = {}
    __pg_variant_own_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_filters__: ClassVar[tuple[TableFilter, ...]] = ()
    __pg_variant_required_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_columns__: ClassVar[dict[str, ColBase]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_col_bits__: ClassVar[frozendict[str, int]] = frozendict()
    __pg_writable_mask__: ClassVar[int] = 0
    __pg_own_columns__: ClassVar[tuple[str, ...]] = ()
    __pg_pk_order__: ClassVar[tuple[str, ...]] = ()
    __pg_preserved_constraints__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_logical_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]] = ()
    __pg_resolved_indexes__: ClassVar[tuple[ResolvedIndex, ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]] = ()
    __pg_resolved_excludes__: ClassVar[tuple[ResolvedExclude, ...]] = ()
    __pg_resolved_checks__: ClassVar[list[ResolvedCheck]] = []
    __pg_resolved_policies__: ClassVar[tuple[ResolvedPolicy, ...]] = ()
    __pg_rls_enabled__: ClassVar[bool] = False
    __pg_rls_forced__: ClassVar[bool] = False
    __pg_partition_by__: ClassVar[PartitionBy | None] = None
    __pg_external_partition__: ClassVar[ExternalPartition | None] = None
    __pg_extensions__: ClassVar[tuple[Extension, ...]] = ()
    __pg_unlogged__: ClassVar[bool] = False
    __pg_comment__: ClassVar[str | None] = None

    @classmethod
    def __default_filter__(cls) -> BoolPredicate | None:
        return None

    @classmethod
    def _reset_class_state(
        cls,
        *,
        abstract: bool,
        read_only: bool,
        optimistic_lock: bool,
    ) -> None:
        cls.__pg_abstract__, cls.__pg_read_only__, cls.__pg_frozen__ = abstract, read_only, False
        cls.__pg_optimistic_lock__ = optimistic_lock or any(
            getattr(b, "__pg_optimistic_lock__", False) for b in cls.__mro__[1:]
        )
        cls.__pg_is_type_table__, cls.__pg_type_enum__, cls.__pg_type_seeds__ = False, None, ()
        cls.__pg_partition_by__, cls.__pg_pk_order__ = None, ()
        cls.__pg_external_partition__, cls.__pg_extensions__ = None, ()
        cls.__pg_resolved_excludes__ = ()
        cls.__pg_logical_fks__ = ()
        cls.__pg_preserved_constraints__ = ()
        cls.__pg_inheritance__ = PLAIN_INHERITANCE
        cls.__pg_variants__ = {}
        cls.__pg_variant_own_cols__, cls.__pg_variant_required_cols__ = {}, {}
        cls.__pg_resolved_checks__ = []
        cls.__pg_resolved_policies__ = ()
        cls.__pg_rls_enabled__, cls.__pg_rls_forced__ = False, False
        cls.__pg_filters__ = collect_default_filters(cls.__name__, cls.__mro__, Table)

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        temp: OnCommit | None = None,
        abstract: bool = False,
        read_only: bool = False,
        variant: Enum | PgValue | None = None,
        optimistic_lock: bool = False,
        unlogged: bool = False,
        comment: str | None = None,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        _require_opt_enum(temp, OnCommit, param="temp")
        rls, force_rls = extract_rls_kwargs(cls.__name__, kwargs)
        validate_unlogged_table(
            cls.__name__, unlogged=unlogged, temp=temp is not None, partitioned=False
        )
        resolved_schema = schema if schema is not None else find_abstract_schema(cls.__mro__, Table)
        validate_table_subclass_kwargs(cls.__name__, cls.__module__, resolved_schema, kwargs)
        validate_table_class_attrs(cls.__name__, cls.__dict__)
        super().__init_subclass__(**kwargs)
        cls._reset_class_state(
            abstract=abstract,
            read_only=read_only,
            optimistic_lock=optimistic_lock,
        )
        cls.__pg_unlogged__ = unlogged
        cls.__pg_comment__ = validate_comment(comment, context=f"Table {cls.__name__!r}")

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = extract_class_annotations(dict(cls.__dict__))
        if abstract:
            cls.__pg_schema__ = resolved_schema
            configure_abstract_rls(cls, cls.__mro__, Table, rls=rls, force_rls=force_rls)
            cls.__pg_mixin_specs__, cls.__pg_mixin_order__ = register_mixin_specs(
                cls.__dict__, cls.__mro__, Table, all_hints, own_anns
            )
            return

        concrete_parent = find_concrete_parent(cls.__mro__, Table)
        if concrete_parent is not None and variant is None:
            raise SchemaLintError(
                f"{cls.__name__} subclasses concrete table {concrete_parent.__name__!r}; "
                "specify `variant=<EnumMember>` for Single-Table Inheritance or compose "
                "separate tables via a 1:1 unique `pg.fk(...)`."
            )

        sti_found = (
            find_sti_root_in_mro(cls.__name__, cls.__mro__, Table, variant)
            if variant is not None
            else None
        )
        validated_variant = configure_sti_or_physical_identity(
            cls,
            sti_found=sti_found,
            spec=TableIdentitySpec(
                variant=variant,
                schema=resolved_schema,
                temp=temp,
                is_type_table=False,
                read_only=read_only,
            ),
        )
        sti_root: type[Table] | None = None
        if sti_found is not None and validated_variant is not None:
            sti_root, sti_disc_info = sti_found
            cls.__pg_inheritance__ = StiVariantInfo(
                root=sti_root,
                variant=validated_variant,
                discriminator_col=sti_disc_info.discriminator_col,
            )
        cls._finalize_table_columns(
            _TableFinalizeCtx(
                all_hints=all_hints,
                own_anns=own_anns,
                sti_root=sti_root,
                validated_variant=validated_variant,
                read_only=read_only,
                rls=rls,
                force_rls=force_rls,
            )
        )

    @classmethod
    def _finalize_table_columns(cls, ctx: _TableFinalizeCtx) -> None:
        columns: dict[str, ColBase] = {}
        order: list[str] = []
        seed_inherited_columns(cls, cls.__mro__, Table, columns, order, ctx.own_anns, ctx.sti_root)
        pending_sti = collect_table_own_columns(
            cls,
            own_anns=ctx.own_anns,
            all_hints=ctx.all_hints,
            columns=columns,
            order=order,
            sti_root=ctx.sti_root,
        )
        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = cls.__pg_own_columns__ = tuple(order)
        resolve_generated(cls, columns)
        refresh_col_masks(cls)
        resolve_constraints(cls, columns, order)
        cls.__pg_preserved_constraints__ = resolve_preserved_constraints(cls)
        resolve_policies(cls, cls.__mro__, Table, rls=ctx.rls)
        configure_table_rls(
            cls,
            cls.__mro__,
            Table,
            rls=ctx.rls,
            force_rls=ctx.force_rls,
            sti_root=ctx.sti_root,
            read_only=ctx.read_only,
        )
        validate_unlogged_table(
            cls.__name__,
            unlogged=cls.__pg_unlogged__,
            temp=False,
            partitioned=cls.__pg_partition_by__ is not None,
            external_partition=cls.__pg_external_partition__ is not None,
        )
        if ctx.sti_root is not None:
            validate_sti_variant_constraints(ctx.sti_root, cls)
        elif not ctx.read_only and cls.__pg_temp_mode__ is None:
            validate_primary_key(cls, columns, order)
        validate_stamp_ignores(cls.__name__, columns)
        validate_default_filters(cls, cls.__pg_filters__)
        if ctx.sti_root is not None:
            assert ctx.validated_variant is not None
            assert pending_sti is not None
            commit_sti_variant_columns(ctx.sti_root, pending_sti)
            refresh_col_masks(ctx.sti_root)
            ctx.sti_root.__pg_variants__[ctx.validated_variant] = cls
            ctx.sti_root.__pg_variant_own_cols__[ctx.validated_variant] = pending_sti.own_cols
            ctx.sti_root.__pg_variant_required_cols__[ctx.validated_variant] = (
                pending_sti.required_cols
            )
            propagate_sti_variant_constraints(ctx.sti_root, cls)

    def __init__(self, **kwargs: PgValue | UnsetType) -> None:
        cls = type(self)
        init_table_instance(
            self,
            cls.__name__,
            self.__pg_columns__,
            self.__pg_column_order__,
            cls.__pg_inheritance__,
            kwargs,
        )

    @property
    def xmin(self) -> int | None:
        return self._pg_xmin

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        return build_table_ir_spec_checked(
            cls,
            is_abstract=cls.__pg_abstract__,
            is_read_only=cls.__pg_read_only__,
            inheritance=cls.__pg_inheritance__,
        )

    @classmethod
    def alias(cls, name: str) -> type[Self]:
        return alias_table(cls, name)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: TypeFormLike, handler: PydanticSchemaHandler
    ) -> PydanticCoreSchema:
        from pgdorm.model._schema._pydantic import (  # noqa: PLC0415 — optional [pydantic] extra
            build_table_core_schema,
        )

        return build_table_core_schema(cls, cls, handler, construct=lambda t, d: t(**d))

    def __replace__(self, /, **changes: PgValue | UnsetType) -> Self:
        cls = type(self)
        return replace_table_instance(self, cls, cls.__pg_inheritance__, changes)

    def __repr__(self) -> str:
        return format_table_repr(self, self.__pg_columns__, self.__pg_column_order__)

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        return equal_table_instances(self, other, self.__pg_columns__, self.__pg_column_order__)


type AnyTable = type[Table | TypeTable]


# Extensions live once per database; pgdorm installs them here so dropping an app schema
# never takes an extension away from other schemas.
EXTENSION_SCHEMA = "public"


def _table_needs_btree_gist(tbl: AnyTable) -> bool:
    types = {name: col.pg_type.lower() for name, col in tbl.__pg_columns__.items()}
    if any(
        not types[c].endswith("range") for tc in tbl.__pg_resolved_temporal__ for c in tc.columns
    ):
        return True
    if any(
        not types[c].endswith("range")
        for fk in tbl.__pg_resolved_fks__
        if fk.period
        for c in fk.columns[:-1]
    ):
        return True
    return any(
        op == "=" and not types[c].endswith("range")
        for ex in tbl.__pg_resolved_excludes__
        if str(ex.using).lower() == "gist"
        for c, op in ex.elements
    )


def _add_required_ext(by_name: dict[str, Extension], ext: Extension) -> None:
    prev = by_name.get(ext.name)
    if prev is None:
        by_name[ext.name] = ext
    elif prev != ext:
        raise SchemaLintError(
            f"Conflicting pg.Extension definitions for {ext.name!r} across tables."
        )


def required_extension_specs(tables: Iterable[AnyTable]) -> tuple[Extension, ...]:
    """Full `Extension` specs required by `tables` (auto-detected + declared extensions)."""
    by_name: dict[str, Extension] = {}
    for tbl in tables:
        if _table_needs_btree_gist(tbl) and "btree_gist" not in by_name:
            _add_required_ext(by_name, Extension("btree_gist"))
        if "pg_trgm" not in by_name and any(
            oc in ("gin_trgm_ops", "gist_trgm_ops")
            for idx in tbl.__pg_resolved_indexes__
            for oc in idx.opclasses
        ):
            _add_required_ext(by_name, Extension("pg_trgm"))
        for ext in tbl.__pg_extensions__:
            _add_required_ext(by_name, ext)
    return tuple(by_name.values())


def required_extensions(tables: Iterable[AnyTable]) -> tuple[str, ...]:
    """Extension names `tables` need (`btree_gist`, `pg_trgm`, and extension-attached features)."""
    return tuple(ext.name for ext in required_extension_specs(tables))
