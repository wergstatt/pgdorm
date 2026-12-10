from collections.abc import Iterable, Sequence
from enum import Enum
from typing import (
    Any,
    ClassVar,
    Self,
    dataclass_transform,
    disjoint_base,
    get_type_hints,
)

import pgdorm.model._fields as _spec
from pgdorm._pgdorm import render_svg_erd
from pgdorm.enums import OnCommit, _require_enum
from pgdorm.model._columns import ColBase, alias_table
from pgdorm.model._constraints import (
    PLAIN_INHERITANCE,
    Generated,
    InheritanceInfo,
    PartitionBy,
    StiVariantInfo,
    TableConstraint,
)
from pgdorm.model._defaults import _FieldSpec
from pgdorm.model._expr import Expr
from pgdorm.model._ir_specs import (
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
    TriggerSpec,
)
from pgdorm.model._meta import TableMeta, extract_class_annotations
from pgdorm.model._pydantic import (
    PydanticCoreSchema,
    PydanticSchemaHandler,
    build_table_core_schema,
)
from pgdorm.model._rules import (
    resolve_constraints,
    resolve_generated,
    validate_primary_key,
    validate_schema_set,
)
from pgdorm.model._rules_constraints import validate_unlogged_table
from pgdorm.model._table_builder import (
    TableFilter,
    build_joined_subtype_info,
    build_table_ir_spec_checked,
    collect_default_filters,
    collect_table_own_columns,
    collect_table_triggers,
    configure_sti_or_physical_identity,
    equal_table_instances,
    find_abstract_schema,
    find_concrete_parent,
    find_sti_root_in_mro,
    format_table_repr,
    init_table_instance,
    propagate_sti_variant_constraints,
    register_mixin_specs,
    seed_inherited_columns,
    validate_default_filters,
    validate_table_class_attrs,
    validate_table_subclass_kwargs,
)
from pgdorm.model._type_table import TypeTable
from pgdorm.model._types import (
    PgValue,
    SchemaLintError,
    TypeFormLike,
    UnsetType,
)


@disjoint_base
@dataclass_transform(kw_only_default=True, field_specifiers=_spec.FIELD_SPECIFIERS)
class Table(metaclass=TableMeta):
    __slots__ = ("_pg_omitted_mask", "_pg_xmin")
    __hash__ = None
    _pg_omitted_mask: int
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
    __pg_cti_variants__: ClassVar[dict[Enum, type[Table]]] = {}
    __pg_columns__: ClassVar[dict[str, ColBase]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_own_columns__: ClassVar[tuple[str, ...]] = ()
    __pg_pk_order__: ClassVar[tuple[str, ...]] = ()
    __pg_preserved_constraints__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]] = ()
    __pg_resolved_indexes__: ClassVar[tuple[ResolvedIndex, ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]] = ()
    __pg_resolved_checks__: ClassVar[list[ResolvedCheck]] = []
    __pg_partition_by__: ClassVar[PartitionBy | None] = None
    __pg_unlogged__: ClassVar[bool] = False
    __pg_comment__: ClassVar[str | None] = None
    __pg_triggers__: ClassVar[tuple[TriggerSpec, ...]] = ()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return ()

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return ()

    @classmethod
    def __triggers__(cls) -> tuple[TriggerSpec, ...]:
        return ()

    @classmethod
    def __default_filter__(cls) -> Expr[bool] | None:
        return None

    @classmethod
    def _reset_class_state(
        cls,
        *,
        abstract: bool,
        read_only: bool,
        optimistic_lock: bool,
        preserved_constraints: Sequence[str],
    ) -> None:
        cls.__pg_abstract__, cls.__pg_read_only__, cls.__pg_frozen__ = abstract, read_only, False
        cls.__pg_optimistic_lock__ = optimistic_lock or any(
            getattr(b, "__pg_optimistic_lock__", False) for b in cls.__mro__[1:]
        )
        cls.__pg_is_type_table__, cls.__pg_type_enum__, cls.__pg_type_seeds__ = False, None, ()
        cls.__pg_partition_by__, cls.__pg_pk_order__ = None, ()
        cls.__pg_preserved_constraints__ = tuple(preserved_constraints)
        cls.__pg_inheritance__ = PLAIN_INHERITANCE
        cls.__pg_variants__, cls.__pg_cti_variants__ = {}, {}
        cls.__pg_variant_own_cols__, cls.__pg_variant_required_cols__ = {}, {}
        cls.__pg_resolved_checks__ = []
        cls.__pg_triggers__ = ()
        cls.__pg_filters__ = collect_default_filters(cls.__name__, cls.__mro__, Table)

    def __init_subclass__(  # noqa: PLR0913
        cls,
        *,
        schema: str | None = None,
        temp: bool = False,
        on_commit: OnCommit = OnCommit.DELETE_ROWS,
        abstract: bool = False,
        read_only: bool = False,
        variant: Enum | PgValue | None = None,
        joined: bool = False,
        preserved_constraints: Sequence[str] = (),
        optimistic_lock: bool = False,
        unlogged: bool = False,
        comment: str | None = None,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        _require_enum(on_commit, OnCommit, param="on_commit")
        validate_unlogged_table(cls.__name__, unlogged=unlogged, temp=temp, partitioned=False)
        resolved_schema = schema if schema is not None else find_abstract_schema(cls.__mro__, Table)
        validate_table_subclass_kwargs(cls.__name__, cls.__module__, resolved_schema, kwargs)
        validate_table_class_attrs(cls.__name__, cls.__dict__)
        super().__init_subclass__(**kwargs)
        cls._reset_class_state(
            abstract=abstract,
            read_only=read_only,
            optimistic_lock=optimistic_lock,
            preserved_constraints=preserved_constraints,
        )
        cls.__pg_unlogged__, cls.__pg_comment__ = unlogged, comment

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = extract_class_annotations(dict(cls.__dict__))
        if abstract:
            cls.__pg_schema__ = resolved_schema
            cls.__pg_mixin_specs__, cls.__pg_mixin_order__ = register_mixin_specs(
                cls.__dict__, cls.__mro__, Table, all_hints, own_anns
            )
            return

        if joined:
            if temp:
                raise SchemaLintError(
                    f"{cls.__name__}: `joined=True` cannot be combined with `temp=True`."
                )
            info, cti_parent, cti_variant = build_joined_subtype_info(
                cls,
                cls.__mro__,
                Table,
                all_hints,
                own_anns,
                schema=resolved_schema,
                variant=variant,
            )
            cls.__pg_inheritance__ = info
            if cti_variant is not None:
                cti_parent.__pg_cti_variants__[cti_variant] = cls
            validate_default_filters(cls, cls.__pg_filters__)
            cls.__pg_triggers__ = collect_table_triggers(cls, Table)
            return

        concrete_parent = find_concrete_parent(cls.__mro__, Table)
        if concrete_parent is not None and variant is None:
            raise SchemaLintError(
                f"{cls.__name__} subclasses concrete table {concrete_parent.__name__!r}; "
                "specify `joined=True` for Class-Table Inheritance (separate table) or "
                "`variant=<EnumMember>` for Single-Table Inheritance."
            )

        sti_found = (
            find_sti_root_in_mro(cls.__name__, cls.__mro__, Table, variant)
            if variant is not None
            else None
        )
        validated_variant = configure_sti_or_physical_identity(
            cls,
            sti_found=sti_found,
            variant=variant,
            schema=resolved_schema,
            temp=temp,
            on_commit=on_commit,
            is_type_table=False,
            read_only=read_only,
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
            all_hints=all_hints,
            own_anns=own_anns,
            sti_root=sti_root,
            validated_variant=validated_variant,
            read_only=read_only,
        )

    @classmethod
    def _finalize_table_columns(
        cls,
        *,
        all_hints: dict[str, TypeFormLike],
        own_anns: dict[str, TypeFormLike],
        sti_root: type[Table] | None,
        validated_variant: Enum | None,
        read_only: bool,
    ) -> None:
        columns: dict[str, ColBase] = {}
        order: list[str] = []
        seed_inherited_columns(cls, cls.__mro__, Table, columns, order, own_anns, sti_root)
        own_var_cols, own_var_req = collect_table_own_columns(
            cls,
            own_anns=own_anns,
            all_hints=all_hints,
            columns=columns,
            order=order,
            sti_root=sti_root,
        )
        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = cls.__pg_own_columns__ = tuple(order)
        if sti_root is not None and validated_variant is not None:
            sti_root.__pg_variants__[validated_variant] = cls
            sti_root.__pg_variant_own_cols__[validated_variant] = tuple(own_var_cols)
            sti_root.__pg_variant_required_cols__[validated_variant] = tuple(own_var_req)
        resolve_generated(cls, columns)
        resolve_constraints(cls, columns, order)
        validate_unlogged_table(
            cls.__name__,
            unlogged=cls.__pg_unlogged__,
            temp=False,
            partitioned=cls.__pg_partition_by__ is not None,
        )
        if sti_root is not None:
            propagate_sti_variant_constraints(sti_root, cls)
        elif not read_only and cls.__pg_temp_mode__ is None:
            validate_primary_key(cls, columns, order)
        validate_default_filters(cls, cls.__pg_filters__)
        cls.__pg_triggers__ = collect_table_triggers(cls, Table)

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
        return build_table_core_schema(cls, cls, handler, construct=lambda t, d: t(**d))

    def __repr__(self) -> str:
        return format_table_repr(self, self.__pg_columns__, self.__pg_column_order__)

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        return equal_table_instances(self, other, self.__pg_columns__, self.__pg_column_order__)


type AnyTable = type[Table | TypeTable]


def to_svg_erd(*tables: AnyTable, focus: Sequence[AnyTable] = ()) -> str:
    validate_schema_set(tables)
    return render_svg_erd([t._to_ir_spec() for t in tables], [t.__pg_table__ for t in focus])


# Extensions live once per database; pgdorm installs them here so dropping an app schema
# never takes an extension away from other schemas.
EXTENSION_SCHEMA = "public"


def required_extensions(tables: Iterable[AnyTable]) -> tuple[str, ...]:
    """Extensions `tables` need (`btree_gist` for temporal keys, `pg_trgm` for trigram ops)."""
    exts: list[str] = []
    for tbl in tables:
        if (temporals := tbl.__pg_resolved_temporal__) and "btree_gist" not in exts:
            types = {c.name: c.pg_type for c in tbl._to_ir_spec().columns}
            if any(not types[c].lower().endswith("range") for tc in temporals for c in tc.columns):
                exts.append("btree_gist")
        if "pg_trgm" not in exts and any(
            idx.opclass in ("gin_trgm_ops", "gist_trgm_ops") for idx in tbl.__pg_resolved_indexes__
        ):
            exts.append("pg_trgm")
    return tuple(exts)
