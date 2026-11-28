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
from pgdorm.model._columns import Col, ColBase, col, discriminator, fk, generated, pk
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
from pgdorm.model._expr import Expr
from pgdorm.model._inheritance import build_inheritance_checks, init_cti_subclass
from pgdorm.model._meta import TableMeta, extract_class_annotations
from pgdorm.model._pydantic import (
    PydanticCoreSchema,
    PydanticSchemaHandler,
    build_table_core_schema,
)
from pgdorm.model._rules import (
    camel_to_snake,
    resolve_constraints,
    resolve_discriminator_pg_type,
    resolve_type_table_seeds,
    validate_primary_key,
    validate_schema_set,
    validate_table_naming,
    validate_type_table_pk,
    validate_variant_member,
)
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TypeFormLike,
    UnsetType,
    get_type_origin,
    resolve_pg_type,
)

# typing-boundary: class-header default_filter lambda receives cls before the Table class exists
type TableFilter = Callable[[Any], Expr[bool]]


@disjoint_base
@dataclass_transform(
    kw_only_default=True,
    field_specifiers=(col, pk, fk, generated, discriminator),
)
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

        inherited_filters: list[TableFilter] = list(
            dict.fromkeys(
                fn
                for base in reversed(cls.__mro__[1:])
                if issubclass(base, Table) and base is not Table
                for fn in base.__pg_filters__
            )
        )
        if default_filter is not None:
            extras: tuple[TableFilter, ...] = (
                tuple(default_filter) if isinstance(default_filter, Sequence) else (default_filter,)
            )
            for fn in extras:
                if not callable(fn):
                    raise SchemaLintError(
                        f"{cls.__name__}: default_filter must be a callable returning pg.Expr"
                    )
                if fn not in inherited_filters:
                    inherited_filters.append(fn)
        cls.__pg_filters__ = tuple(inherited_filters)

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = extract_class_annotations(dict(cls.__dict__))

        if abstract:
            cls._register_mixin(all_hints, own_anns)
            return

        is_type_table = any(b.__name__ == "TypeTable" and b is not cls for b in cls.__mro__[1:])
        if not is_type_table and (enum is not None or code_fn is not None or codes is not None):
            raise SchemaLintError(
                f"{cls.__name__}: `enum=`, `code_fn=`, and `codes=` are only valid on "
                "pg.TypeTable subclasses."
            )
        if is_type_table:
            if enum is None:
                raise SchemaLintError(
                    f"TypeTable {cls.__name__!r} must specify `enum=<IntEnum|UUID Enum>`."
                )
            cls.__pg_is_type_table__ = True
            cls.__pg_type_enum__ = enum
            cls.__pg_type_seeds__ = resolve_type_table_seeds(
                cls.__name__, enum, code_fn=code_fn, codes=codes
            )

        if joined:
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
                parent=cti_parent,
                pk_name=pk_name,
                disjoint=disjoint_spec,
            )
            if cti_variant is not None:
                cti_parent.__pg_cti_variants__[cti_variant] = cls
            return

        concrete_parent = cls._find_concrete_parent()
        if concrete_parent is not None and variant is None:
            raise SchemaLintError(
                f"{cls.__name__} subclasses concrete table {concrete_parent.__name__!r}; "
                "specify `joined=True` for Class-Table Inheritance (separate table) or "
                "`variant=<EnumMember>` for Single-Table Inheritance."
            )

        sti_found = cls._find_sti_root(variant) if variant is not None else None
        sti_root: type[Table] | None = None
        validated_variant: Enum | None = None
        if sti_found is not None:
            sti_root, sti_disc_info = sti_found
            if sti_root.__pg_frozen__:
                raise SchemaLintError(
                    f"Cannot register STI variant {cls.__name__!r} on frozen table "
                    f"{sti_root.__name__!r}; import all variants before calling Registry.freeze()."
                )
            validated_variant = validate_variant_member(
                cls.__name__, variant, sti_disc_info.discriminator_spec, sti_root.__pg_variants__
            )
            cls.__pg_inheritance__ = StiVariantInfo(
                root=sti_root,
                variant=validated_variant,
                discriminator_col=sti_disc_info.discriminator_col,
            )
            cls.__pg_schema__ = sti_root.__pg_schema__
            cls.__pg_table__ = sti_root.__pg_table__
            cls.__pg_temp_mode__ = sti_root.__pg_temp_mode__
        else:
            cls.__pg_schema__ = schema
            cls.__pg_table__ = camel_to_snake(cls.__name__)
            cls.__pg_temp_mode__ = on_commit if temp else None
            validate_table_naming(
                cls.__name__,
                cls.__pg_table__,
                is_type_table=is_type_table,
                temp_mode=cls.__pg_temp_mode__,
                read_only=read_only,
                strict_naming=strict_pk,
            )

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

        own_variant_cols: list[str] = []
        own_variant_required_cols: list[str] = []
        for field_name in own_anns:
            ann = all_hints[field_name]
            if field_name.startswith("_") or get_type_origin(ann) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, UNSET)
            if isinstance(raw_spec, _FieldSpec):
                spec_id_to_name[id(raw_spec)] = field_name
                spec = raw_spec
            else:
                spec = _FieldSpec(default=raw_spec)
            resolved = resolve_pg_type(ann, col_origin=Col)
            pg_ty = resolved.pg_type
            enum_ty = resolved.enum_type
            py_ty = resolved.py_type
            if spec.discriminator is not None:
                pg_ty, enum_ty = resolve_discriminator_pg_type(
                    cls.__name__, field_name, resolved, spec.discriminator
                )
                py_ty = enum_ty
                cls.__pg_inheritance__ = DiscriminatedRootInfo(
                    discriminator_col=field_name,
                    discriminator_spec=spec.discriminator,
                )
            descriptor: ColBase = Col.from_resolved(
                name=field_name,
                resolved=resolved,
                owner=cls,
                spec=spec,
                pg_type=pg_ty,
                py_type=py_ty,
                enum_type=enum_ty,
            )
            setattr(cls, field_name, descriptor)
            columns[field_name] = descriptor
            if field_name not in order:
                order.append(field_name)

            if sti_root is not None:
                own_variant_cols.append(field_name)
                if not resolved.nullable:
                    own_variant_required_cols.append(field_name)
                existing = sti_root.__pg_columns__.get(field_name)
                if existing is None:
                    root_desc: ColBase = Col.from_resolved(
                        name=field_name,
                        resolved=resolved,
                        owner=sti_root,
                        spec=_FieldSpec(default=None),
                        pg_type=pg_ty,
                        nullable=True,
                        py_type=py_ty,
                        enum_type=enum_ty,
                    )
                    sti_root.__pg_columns__[field_name] = root_desc
                    sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)
                    sti_root.__pg_own_columns__ = sti_root.__pg_column_order__
                elif (
                    existing.pg_type,
                    existing.max_length,
                    existing.numeric_precision,
                    existing.numeric_scale,
                    existing.enum_type,
                ) != (
                    pg_ty,
                    resolved.max_length,
                    resolved.numeric_precision,
                    resolved.numeric_scale,
                    enum_ty,
                ):
                    raise SchemaLintError(
                        f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
                        f"conflicting type {pg_ty!r} (existing on {sti_root.__name__!r}: "
                        f"{existing.pg_type!r})"
                    )

        if is_type_table:
            # Place TypeTable's own PK first, then inherited `code` + any mixin columns.
            cls._apply_abstract_mixins(columns, order, own_anns)

        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = tuple(order)
        cls.__pg_own_columns__ = tuple(order)

        if sti_root is not None and validated_variant is not None:
            sti_root.__pg_variants__[validated_variant] = cls
            sti_root.__pg_variant_own_cols__[validated_variant] = tuple(own_variant_cols)
            sti_root.__pg_variant_required_cols__[validated_variant] = tuple(
                own_variant_required_cols
            )

        resolve_constraints(cls, columns, order, spec_id_to_name)
        if strict_pk and not read_only and sti_root is None and cls.__pg_temp_mode__ is None:
            validate_primary_key(cls, columns, order)

        if is_type_table and enum is not None:
            pk_col = columns[f"{cls.__pg_table__}_id"]
            validate_type_table_pk(cls.__name__, cls.__pg_table__, pk_col, enum)
            code_col = columns.get("code")
            if code_col is None or not code_col.unique or code_col.pg_type != "text":
                raise SchemaLintError(
                    f"TypeTable {cls.__name__!r} must keep a unique TEXT `code` column."
                )

        for fn in cls.__pg_filters__:
            sample = fn(cls)
            if not isinstance(sample, Expr):
                raise SchemaLintError(
                    f"{cls.__name__}: default_filter must return a pg.Expr, "
                    f"got {type(sample).__name__}"
                )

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
                    resolved = resolve_pg_type(m_ann, col_origin=Col)
                    desc: ColBase = Col.from_resolved(
                        name=m_name,
                        resolved=resolved,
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
        for field_name in own_anns:
            if field_name.startswith("_") or get_type_origin(all_hints[field_name]) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, UNSET)
            spec = raw_spec if isinstance(raw_spec, _FieldSpec) else _FieldSpec(default=raw_spec)
            mixin_specs[field_name] = (all_hints[field_name], spec)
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
