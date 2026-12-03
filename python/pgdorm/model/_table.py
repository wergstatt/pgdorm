from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import (
    Any,
    ClassVar,
    Literal,
    Self,
    cast,
    dataclass_transform,
    disjoint_base,
    get_type_hints,
)

from pgdorm._pgdorm import render_svg_erd
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    PLAIN_INHERITANCE,
    ColumnIrSpec,
    CtiDisjointSpec,
    CtiSubtypeInfo,
    DiscriminatedRootInfo,
    InheritanceInfo,
    PartitionBy,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    StiVariantInfo,
    TableConstraint,
    TableIrSpec,
    _FieldSpec,
    fixed_variant,
)
from pgdorm.model._fields import col, discriminator, fk, generated, pk
from pgdorm.model._inheritance import build_inheritance_checks, init_cti_subclass
from pgdorm.model._meta import TableMeta, extract_class_annotations, iter_own_field_specs
from pgdorm.model._pydantic import (
    PydanticCoreSchema,
    PydanticSchemaHandler,
    build_table_core_schema,
)
from pgdorm.model._rules import (
    resolve_constraints,
    validate_primary_key,
    validate_schema_set,
)
from pgdorm.model._table_builder import (
    TableFilter,
    collect_default_filters,
    collect_table_own_columns,
    configure_sti_or_physical_identity,
    configure_type_table,
    validate_default_filters,
    validate_type_table_columns,
)
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TypeFormLike,
    UnsetType,
    resolve_pg_type,
)


@disjoint_base
@dataclass_transform(kw_only_default=True, field_specifiers=(col, pk, fk, generated, discriminator))
class Table(metaclass=TableMeta):
    __slots__ = ("_pg_omitted_mask", "_pg_xmin")
    _pg_omitted_mask: int
    _pg_xmin: int | None
    __name__: ClassVar[str]
    __qualname__: ClassVar[str]
    __pg_schema__: ClassVar[str | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_temp_mode__: ClassVar[Literal["delete_rows", "drop"] | None] = None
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
    __constraints__: ClassVar[Sequence[TableConstraint]] = ()

    @classmethod
    def _reset_class_state(
        cls,
        *,
        abstract: bool,
        read_only: bool,
        optimistic_lock: bool,
        partition_by: PartitionBy | None,
        preserved_constraints: Sequence[str],
        default_filter: TableFilter | Sequence[TableFilter] | None,
    ) -> None:
        cls.__pg_abstract__ = abstract
        cls.__pg_read_only__ = read_only
        cls.__pg_frozen__ = False
        cls.__pg_optimistic_lock__ = optimistic_lock or any(
            getattr(b, "__pg_optimistic_lock__", False) for b in cls.__mro__[1:]
        )
        cls.__pg_is_type_table__ = False
        cls.__pg_type_enum__ = None
        cls.__pg_type_seeds__ = ()
        cls.__pg_partition_by__ = partition_by
        cls.__pg_pk_order__ = ()
        cls.__pg_preserved_constraints__ = tuple(preserved_constraints)
        cls.__pg_inheritance__ = PLAIN_INHERITANCE
        cls.__pg_variants__ = {}
        cls.__pg_variant_own_cols__ = {}
        cls.__pg_variant_required_cols__ = {}
        cls.__pg_cti_variants__ = {}
        cls.__pg_resolved_checks__ = []
        cls.__pg_filters__ = collect_default_filters(
            cls.__name__, cls.__mro__[1:], Table, default_filter
        )

    def __init_subclass__[E: Enum](
        cls,
        *,
        schema: str | None = None,
        temp: bool = False,
        on_commit: Literal["delete_rows", "drop"] = "delete_rows",
        abstract: bool = False,
        read_only: bool = False,
        variant: Enum | PgValue | None = None,
        joined: bool = False,
        partition_by: PartitionBy | None = None,
        strict_pk: bool = True,
        preserved_constraints: Sequence[str] = (),
        enum: type[E] | None = None,
        code_fn: Callable[[E], str] | None = None,
        codes: Mapping[E, str] | None = None,
        default_filter: TableFilter | Sequence[TableFilter] | None = None,
        optimistic_lock: bool = False,
        **kwargs: Any,  # typing-boundary: cooperative super().__init_subclass__ forwarding
    ) -> None:
        if "name" in kwargs:
            raise SchemaLintError(
                f"{cls.__name__}: explicit `name=` table overrides are forbidden; "
                "table names are derived strictly from the class name in snake_case."
            )
        if schema == "_pgdorm" and cls.__module__ != "pgdorm.migrate._exec._schema":
            raise SchemaLintError(
                f"{cls.__name__}: schema '_pgdorm' is reserved for pgdorm's internal "
                "migration ledger."
            )
        super().__init_subclass__(**kwargs)
        cls._reset_class_state(
            abstract=abstract,
            read_only=read_only,
            optimistic_lock=optimistic_lock,
            partition_by=partition_by,
            preserved_constraints=preserved_constraints,
            default_filter=default_filter,
        )

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = extract_class_annotations(dict(cls.__dict__))
        if abstract:
            cls._register_mixin(all_hints, own_anns)
            return

        is_type_table = any(b.__name__ == "TypeTable" and b is not cls for b in cls.__mro__[1:])
        configure_type_table(
            cls, is_type_table=is_type_table, enum=enum, code_fn=code_fn, codes=codes
        )

        if joined:
            cls._init_joined_subtype(all_hints, own_anns, schema=schema, variant=variant)
            return

        concrete_parent = cls._find_concrete_parent()
        if concrete_parent is not None and variant is None:
            raise SchemaLintError(
                f"{cls.__name__} subclasses concrete table {concrete_parent.__name__!r}; "
                "specify `joined=True` for Class-Table Inheritance (separate table) or "
                "`variant=<EnumMember>` for Single-Table Inheritance."
            )

        sti_found = cls._find_sti_root(variant) if variant is not None else None
        validated_variant = configure_sti_or_physical_identity(
            cls,
            sti_found=sti_found,
            variant=variant,
            schema=schema,
            temp=temp,
            on_commit=on_commit,
            is_type_table=is_type_table,
            read_only=read_only,
            strict_pk=strict_pk,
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
            is_type_table=is_type_table,
            enum=enum,
            strict_pk=strict_pk,
            read_only=read_only,
        )

    @classmethod
    def _init_joined_subtype(
        cls,
        all_hints: dict[str, TypeFormLike],
        own_anns: dict[str, TypeFormLike],
        *,
        schema: str | None,
        variant: Enum | PgValue | None,
    ) -> None:
        cti_parent = cls._find_concrete_parent()
        if cti_parent is None:
            raise SchemaLintError(f"{cls.__name__}(joined=True) must subclass a concrete Table")
        pk_name, disjoint_spec, cti_variant = init_cti_subclass(
            cls,
            parent=cti_parent,
            all_hints=all_hints,
            own_anns=own_anns,
            schema=schema,
            variant=variant,
        )
        cls.__pg_inheritance__ = CtiSubtypeInfo(
            parent=cti_parent, pk_name=pk_name, disjoint=disjoint_spec
        )
        if cti_variant is not None:
            cti_parent.__pg_cti_variants__[cti_variant] = cls

    @classmethod
    def _finalize_table_columns(
        cls,
        *,
        all_hints: dict[str, TypeFormLike],
        own_anns: dict[str, TypeFormLike],
        sti_root: type[Table] | None,
        validated_variant: Enum | None,
        is_type_table: bool,
        enum: type[Enum] | None,
        strict_pk: bool,
        read_only: bool,
    ) -> None:
        columns: dict[str, ColBase] = {}
        order: list[str] = []
        spec_id_to_name: dict[int, str] = {}

        if sti_root is not None:
            for col_name in sti_root.__pg_column_order__:
                if col_name in sti_root.__dict__:
                    columns[col_name] = sti_root.__pg_columns__[col_name]
                    order.append(col_name)
        elif not is_type_table:
            cls._apply_abstract_mixins(columns, order, own_anns)

        own_var_cols, own_var_req = collect_table_own_columns(
            cls,
            own_anns=own_anns,
            all_hints=all_hints,
            columns=columns,
            order=order,
            spec_id_to_name=spec_id_to_name,
            sti_root=sti_root,
        )
        if is_type_table:
            # Place TypeTable's own PK first, then inherited `code` + any mixin columns.
            cls._apply_abstract_mixins(columns, order, own_anns)

        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = tuple(order)
        cls.__pg_own_columns__ = tuple(order)

        if sti_root is not None and validated_variant is not None:
            sti_root.__pg_variants__[validated_variant] = cls
            sti_root.__pg_variant_own_cols__[validated_variant] = tuple(own_var_cols)
            sti_root.__pg_variant_required_cols__[validated_variant] = tuple(own_var_req)

        resolve_constraints(cls, columns, order, spec_id_to_name)
        if strict_pk and not read_only and sti_root is None and cls.__pg_temp_mode__ is None:
            validate_primary_key(cls, columns, order)
        if is_type_table and enum is not None:
            validate_type_table_columns(cls.__name__, cls.__pg_table__, columns, enum)
        validate_default_filters(cls, cls.__pg_filters__, cls.__name__)

    @classmethod
    def _apply_abstract_mixins(
        cls,
        columns: dict[str, ColBase],
        order: list[str],
        own_anns: dict[str, TypeFormLike],
    ) -> None:
        for base in reversed(cls.__mro__[1:]):
            if issubclass(base, Table) and base.__pg_abstract__:
                for m_name in base.__pg_mixin_order__:
                    if m_name in columns or m_name in own_anns:
                        continue
                    m_ann, m_spec = base.__pg_mixin_specs__[m_name]
                    desc: ColBase = Col.from_resolved(
                        name=m_name,
                        resolved=resolve_pg_type(m_ann, col_origin=Col),
                        owner=cls,
                        spec=m_spec,
                    )
                    setattr(cls, m_name, desc)
                    columns[m_name] = desc
                    order.append(m_name)

    @classmethod
    def _find_concrete_parent(cls) -> type[Table] | None:
        for base in cls.__mro__[1:]:
            if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                return base
        return None

    @classmethod
    def _register_mixin(
        cls, all_hints: dict[str, TypeFormLike], own_anns: dict[str, TypeFormLike]
    ) -> None:
        mixin_specs: dict[str, tuple[TypeFormLike, _FieldSpec]] = {}
        mixin_order: list[str] = []
        for base in reversed(cls.__mro__[1:]):
            if issubclass(base, Table) and base.__pg_abstract__:
                for m_name in base.__pg_mixin_order__:
                    if m_name not in mixin_specs:
                        mixin_specs[m_name] = base.__pg_mixin_specs__[m_name]
                        mixin_order.append(m_name)
        for field_name, ann, spec in iter_own_field_specs(cls.__dict__, own_anns, all_hints):
            mixin_specs[field_name] = (ann, spec)
            if field_name not in mixin_order:
                mixin_order.append(field_name)
        cls.__pg_mixin_specs__ = mixin_specs
        cls.__pg_mixin_order__ = tuple(mixin_order)

    @classmethod
    def _find_sti_root(cls, variant: Enum | PgValue) -> tuple[type[Table], DiscriminatedRootInfo]:
        for base in cls.__mro__[1:]:
            if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                root: type[Table] = (
                    base.__pg_inheritance__.root
                    if isinstance(base.__pg_inheritance__, StiVariantInfo)
                    else base
                )
                if isinstance(root.__pg_inheritance__, DiscriminatedRootInfo):
                    return root, root.__pg_inheritance__
        raise SchemaLintError(
            f"{cls.__name__}(variant={variant!r}) must inherit from a Table "
            "declaring a TypeTable-backed `pg.discriminator(...)` column"
        )

    def __init__(self, **kwargs: PgValue | UnsetType) -> None:
        cls = type(self)
        unknown = [k for k in kwargs if k not in self.__pg_columns__]
        if unknown:
            bad = ", ".join(repr(k) for k in sorted(unknown))
            raise TypeError(f"{cls.__name__}() got unexpected keyword argument(s): {bad}")
        fv = fixed_variant(cls.__pg_inheritance__)
        if fv is not None and fv[0] not in kwargs:
            kwargs[fv[0]] = fv[1]
        omitted_mask = 0
        for idx, name in enumerate(self.__pg_column_order__):
            c = self.__pg_columns__[name]
            if name in kwargs and kwargs[name] is not UNSET:
                if c.generated is not None:
                    raise ValueError(f"Cannot manually assign generated column {name!r}")
                object.__setattr__(self, c.slot_name, kwargs[name])
            elif c.default_factory is not None:
                object.__setattr__(self, c.slot_name, c.default_factory())
            elif c.default is not UNSET:
                object.__setattr__(self, c.slot_name, c.default)
            elif (
                c.identity
                or c.default_sql is not None
                or c.generated is not None
                or c.server_managed
            ):
                object.__setattr__(self, c.slot_name, None)
                omitted_mask |= 1 << idx
            else:
                raise TypeError(f"{cls.__name__}() missing required argument: {name!r}")
        object.__setattr__(self, "_pg_omitted_mask", omitted_mask)
        object.__setattr__(self, "_pg_xmin", None)

    @property
    def xmin(self) -> int | None:
        """PostgreSQL `xmin` system transaction ID hydrated on `optimistic_lock=True` tables."""
        return self._pg_xmin

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        if cls.__pg_abstract__:
            raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
        if cls.__pg_read_only__:
            raise SchemaLintError(
                f"Cannot emit DDL for read_only=True table {cls.__name__!r} ({cls.__pg_table__!r})"
            )
        disc_col: str | None = None
        match cls.__pg_inheritance__:
            case DiscriminatedRootInfo(discriminator_col=d):
                disc_col = d
            case CtiSubtypeInfo(disjoint=CtiDisjointSpec(discriminator_col=d)):
                disc_col = d
            case _:
                pass
        cols_spec = tuple(
            ColumnIrSpec(
                name=c.name,
                pg_type=c.pg_type,
                nullable=c.nullable,
                primary_key=c.primary_key,
                unique=c.unique,
                identity=c.identity,
                is_discriminator=c.name == disc_col,
                default_sql=c.default_sql,
                generated=c.generated,
            )
            for name in cls.__pg_own_columns__
            for c in (cls.__pg_columns__[name],)
        )
        return TableIrSpec(
            schema=cls.__pg_schema__,
            name=cls.__pg_table__,
            columns=cols_spec,
            pk_order=cls.__pg_pk_order__,
            foreign_keys=cls.__pg_resolved_fks__,
            unique_constraints=cls.__pg_resolved_uniques__,
            indexes=cls.__pg_resolved_indexes__,
            temporal_constraints=cls.__pg_resolved_temporal__,
            checks=tuple(build_inheritance_checks(cls)),
            preserved_constraints=cls.__pg_preserved_constraints__,
            partition_by=cls.__pg_partition_by__,
            temp_mode=cls.__pg_temp_mode__,
        )

    @classmethod
    def alias(cls, name: str) -> type[Self]:
        """Return a typed table alias handle (`mgr = Employee.alias('mgr')`) for self-joins."""
        if not name or not name.strip():
            raise ValueError("Table alias must be a non-empty string")
        # typing-boundary: TableAlias proxies Table class attributes with aliased Col qualifiers
        return cast(type[Self], TableAlias(cls, name))

    @classmethod
    def _construct_from_dict(cls, target_cls: type[Table], data: dict[str, PgValue]) -> Table:
        return target_cls(**data)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: TypeFormLike, handler: PydanticSchemaHandler
    ) -> PydanticCoreSchema:
        return build_table_core_schema(cls, cls, handler, construct=cls._construct_from_dict)

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{name}='<redacted>'"
            if self.__pg_columns__[name].secret
            else f"{name}={getattr(self, self.__pg_columns__[name].slot_name)!r}"
            for name in self.__pg_column_order__
        )
        return f"{type(self).__name__}({fields})"

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        return all(
            getattr(self, self.__pg_columns__[n].slot_name)
            == getattr(other, self.__pg_columns__[n].slot_name)
            for n in self.__pg_column_order__
        )


class TableAlias:
    """Lightweight typed alias proxy returned by `Table.alias('name')`."""

    __slots__ = ("__pg_alias__", "__pg_alias_target__", "_aliased_cols")

    def __init__(self, target: type[Table], alias_name: str) -> None:
        self.__pg_alias__ = alias_name
        self.__pg_alias_target__ = target
        self._aliased_cols: dict[str, ColBase] = {
            col_name: col._with_alias(alias_name) for col_name, col in target.__pg_columns__.items()
        }

    @property
    def __name__(self) -> str:
        return f"{self.__pg_alias_target__.__name__}({self.__pg_alias__})"

    @property
    def __pg_columns__(self) -> dict[str, ColBase]:
        return self._aliased_cols

    def __getattr__(self, item: str) -> Any:  # typing-boundary: dynamic proxy to aliased Table cls
        if item in self._aliased_cols:
            return self._aliased_cols[item]
        return getattr(self.__pg_alias_target__, item)


def unwrap_table_alias(table: type[Table] | TableAlias) -> tuple[type[Table], str | None]:
    if isinstance(table, TableAlias):
        return table.__pg_alias_target__, table.__pg_alias__
    return table, None


class TypeTable(Table, abstract=True):
    """Lookup table base class backed by a Python Enum (enforces unique `code` column)."""

    code: Col[str] = col(unique=True)


def to_svg_erd(*tables: type[Table]) -> str:
    validate_schema_set(tables)
    return render_svg_erd([t._to_ir_spec() for t in tables])
