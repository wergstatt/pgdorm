import re
from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import Any, ClassVar, Literal, dataclass_transform, get_origin, get_type_hints

from pgdorm._pgdorm import render_svg_erd
from pgdorm.columns import Col, col, discriminator, fk, generated, pk
from pgdorm.schema_rules import (
    format_sql_literal,
    resolve_discriminator_pg_type,
    resolve_type_table_seeds,
    validate_primary_key,
    validate_type_table_pk,
    validate_variant_member,
)
from pgdorm.types import (
    _UNSET,
    Check,
    ColumnIrSpec,
    DiscriminatorSpec,
    ForeignKey,
    PartitionBy,
    PrimaryKey,
    Range,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedTemporal,
    ResolvedUnique,
    SchemaLintError,
    SetNull,
    TableIrSpec,
    TemporalPrimaryKey,
    TemporalUnique,
    Unique,
    _FieldSpec,
    resolve_pg_type,
)

__all__ = ["Col", "Range", "SchemaLintError", "Table", "TableMeta", "TypeTable", "to_svg_erd"]


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _extract_class_annotations(ns: dict[str, Any]) -> dict[str, Any]:
    annotate = get_annotate_from_class_namespace(ns)
    if annotate is not None:
        return call_annotate_function(annotate, Format.FORWARDREF)
    return ns.get("__annotations__", {})


def _hydrate_value(c: Col[Any], val: Any) -> Any:
    if val is not None and c.enum_type is not None and not isinstance(val, c.enum_type):
        return c.enum_type(val)
    return val


class TableMeta(type):
    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
        if bases and "__slots__" not in namespace:
            if kwargs.get("abstract", False):
                # Abstract mixins stay slot-free so multiple mixins never cause layout conflicts.
                namespace["__slots__"] = ()
            else:
                inherited_slots: set[str] = set()
                mixin_cols: list[str] = []
                for base in bases:
                    for anc in reversed(base.__mro__):
                        if anc is object or anc.__name__ == "Table":
                            continue
                        if getattr(anc, "__pg_abstract__", False):
                            for col_name in getattr(anc, "__pg_mixin_order__", ()):
                                if col_name not in mixin_cols:
                                    mixin_cols.append(col_name)
                        else:
                            inherited_slots.update(getattr(anc, "__slots__", ()))

                anns = _extract_class_annotations(namespace)
                own_cols = [
                    name
                    for name, ann in anns.items()
                    if not name.startswith("_")
                    and get_origin(ann) is not ClassVar
                    and not str(ann).startswith("ClassVar")
                ]
                slot_names: list[str] = []
                for name in (*mixin_cols, *own_cols):
                    slot = f"_col_{name}"
                    if slot not in inherited_slots and slot not in slot_names:
                        slot_names.append(slot)
                namespace["__slots__"] = tuple(slot_names)
        return super().__new__(mcs, cls_name, bases, namespace, **kwargs)


@dataclass_transform(
    kw_only_default=True,
    field_specifiers=(col, pk, fk, generated, discriminator),
)
class Table(metaclass=TableMeta):
    __slots__ = ()
    __pg_schema__: ClassVar[str | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_temp_mode__: ClassVar[Literal["delete_rows", "drop"] | None] = None
    __pg_abstract__: ClassVar[bool] = False
    __pg_is_type_table__: ClassVar[bool] = False
    __pg_type_enum__: ClassVar[type[Enum] | None] = None
    __pg_type_seeds__: ClassVar[tuple[tuple[Enum, str], ...]] = ()
    __pg_mixin_specs__: ClassVar[dict[str, tuple[Any, _FieldSpec]]] = {}
    __pg_mixin_order__: ClassVar[tuple[str, ...]] = ()
    __pg_discriminator_col__: ClassVar[str | None] = None
    __pg_discriminator_spec__: ClassVar[DiscriminatorSpec | None] = None
    __pg_sti_root__: ClassVar[type[Table] | None] = None
    __pg_variant__: ClassVar[Enum | None] = None
    __pg_variants__: ClassVar[dict[Enum, type[Table]]] = {}
    __pg_variant_own_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_variant_required_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_cti_parent__: ClassVar[type[Table] | None] = None
    __pg_cti_pk__: ClassVar[str | None] = None
    __pg_cti_variants__: ClassVar[dict[Enum, type[Table]]] = {}
    __pg_columns__: ClassVar[dict[str, Col[Any]]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_own_columns__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]] = ()
    __pg_resolved_checks__: ClassVar[list[ResolvedCheck]] = []
    __pg_partition_by__: ClassVar[PartitionBy | None] = None
    __constraints__: ClassVar[Sequence[Any]] = ()

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        name: str | None = None,
        temp: bool = False,
        on_commit: Literal["delete_rows", "drop"] = "delete_rows",
        abstract: bool = False,
        variant: Any = None,
        joined: bool = False,
        partition_by: PartitionBy | None = None,
        strict_pk: bool = True,
        enum: type[Enum] | None = None,
        code_fn: Callable[[Any], str] | None = None,
        codes: Mapping[Any, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        cls.__pg_abstract__ = abstract
        cls.__pg_is_type_table__ = False
        cls.__pg_type_enum__ = None
        cls.__pg_type_seeds__ = ()
        cls.__pg_partition_by__ = partition_by
        cls.__pg_variants__ = {}
        cls.__pg_variant_own_cols__ = {}
        cls.__pg_variant_required_cols__ = {}
        cls.__pg_cti_parent__ = None
        cls.__pg_cti_pk__ = None
        cls.__pg_cti_variants__ = {}
        cls.__pg_variant__ = None
        cls.__pg_sti_root__ = None
        cls.__pg_discriminator_col__ = None
        cls.__pg_discriminator_spec__ = None
        cls.__pg_resolved_checks__ = []

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = _extract_class_annotations(dict(cls.__dict__))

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
            cls._init_cti_subclass(
                all_hints=all_hints,
                own_anns=own_anns,
                schema=schema,
                name=name,
                variant=variant,
            )
            return

        concrete_parent = cls._find_concrete_parent()
        if concrete_parent is not None and variant is None:
            raise SchemaLintError(
                f"{cls.__name__} subclasses concrete table {concrete_parent.__name__!r}; "
                "specify `joined=True` for Class-Table Inheritance (separate table) or "
                "`variant=<EnumMember>` for Single-Table Inheritance."
            )

        sti_root = cls._find_sti_root(variant) if variant is not None else None
        validated_variant: Enum | None = None
        if sti_root is not None:
            validated_variant = validate_variant_member(
                cls.__name__, variant, sti_root, sti_root.__pg_variants__
            )
            cls.__pg_variant__ = validated_variant
            cls.__pg_sti_root__ = sti_root
            cls.__pg_schema__ = sti_root.__pg_schema__
            cls.__pg_table__ = sti_root.__pg_table__
            cls.__pg_temp_mode__ = sti_root.__pg_temp_mode__
        else:
            cls.__pg_schema__ = schema
            cls.__pg_table__ = name or _camel_to_snake(cls.__name__)
            cls.__pg_temp_mode__ = on_commit if temp else None

        columns: dict[str, Col[Any]] = {}
        order: list[str] = []
        spec_id_to_name: dict[int, str] = {}

        if sti_root is not None:
            for col_name in sti_root.__pg_column_order__:
                root_col = sti_root.__pg_columns__[col_name]
                if col_name in sti_root.__dict__ and not any(
                    col_name in v.__dict__ for v in sti_root.__pg_variants__.values()
                ):
                    columns[col_name] = root_col
                    order.append(col_name)
        elif not is_type_table:
            cls._apply_abstract_mixins(columns, order, own_anns)

        own_variant_cols: list[str] = []
        own_variant_required_cols: list[str] = []
        for field_name in own_anns:
            ann = all_hints[field_name]
            if field_name.startswith("_") or get_origin(ann) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            if isinstance(raw_spec, _FieldSpec):
                spec_id_to_name[id(raw_spec)] = field_name
                spec = raw_spec
            else:
                spec = _FieldSpec(default=raw_spec)
            resolved = resolve_pg_type(ann, col_origin=Col)
            pg_ty = resolved.pg_type
            enum_ty = resolved.enum_type
            if spec.discriminator is not None:
                pg_ty, enum_ty = resolve_discriminator_pg_type(
                    cls.__name__, field_name, resolved, spec.discriminator
                )
                cls.__pg_discriminator_col__ = field_name
                cls.__pg_discriminator_spec__ = spec.discriminator
                cls.__pg_sti_root__ = cls
            descriptor: Col[Any] = Col(
                name=field_name,
                pg_type=pg_ty,
                nullable=resolved.nullable,
                owner=cls,
                spec=spec,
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
                if field_name not in sti_root.__pg_columns__:
                    root_desc: Col[Any] = Col(
                        name=field_name,
                        pg_type=pg_ty,
                        nullable=True,
                        owner=sti_root,
                        spec=_FieldSpec(default=None),
                        enum_type=enum_ty,
                    )
                    sti_root.__pg_columns__[field_name] = root_desc
                    sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)
                    sti_root.__pg_own_columns__ = sti_root.__pg_column_order__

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

        cls._resolve_constraints(columns, order, spec_id_to_name)
        if strict_pk and sti_root is None and cls.__pg_temp_mode__ is None:
            validate_primary_key(cls, columns, order)

        if is_type_table and enum is not None:
            pk_col = columns[f"{cls.__pg_table__}_id"]
            validate_type_table_pk(cls.__name__, cls.__pg_table__, pk_col, enum)
            code_col = columns.get("code")
            if code_col is None or not code_col.unique or code_col.pg_type != "text":
                raise SchemaLintError(
                    f"TypeTable {cls.__name__!r} must keep a unique TEXT `code` column."
                )

    @classmethod
    def _apply_abstract_mixins(
        cls,
        columns: dict[str, Col[Any]],
        order: list[str],
        own_anns: dict[str, Any],
    ) -> None:
        for base in reversed(cls.__mro__[1:]):
            if issubclass(base, Table) and base.__pg_abstract__:
                for m_name in base.__pg_mixin_order__:
                    if m_name in columns or m_name in own_anns:
                        continue
                    m_ann, m_spec = base.__pg_mixin_specs__[m_name]
                    resolved = resolve_pg_type(m_ann, col_origin=Col)
                    desc: Col[Any] = Col(
                        name=m_name,
                        pg_type=resolved.pg_type,
                        nullable=resolved.nullable,
                        owner=cls,
                        spec=m_spec,
                        enum_type=resolved.enum_type,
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
    def _init_cti_subclass(
        cls,
        *,
        all_hints: dict[str, Any],
        own_anns: dict[str, Any],
        schema: str | None,
        name: str | None,
        variant: Any,
    ) -> None:
        parent = cls._find_concrete_parent()
        if parent is None:
            raise SchemaLintError(f"{cls.__name__}(joined=True) must subclass a concrete Table")
        if parent.__pg_variant__ is not None and parent.__pg_cti_parent__ is None:
            raise SchemaLintError(
                f"{cls.__name__}(joined=True) cannot inherit from STI variant {parent.__name__!r}"
            )
        parent_pks = [n for n in parent.__pg_own_columns__ if parent.__pg_columns__[n].primary_key]
        if len(parent_pks) != 1:
            raise SchemaLintError(
                f"CTI parent {parent.__name__!r} must have a single-column primary key, "
                f"got {tuple(parent_pks)!r}"
            )
        pk_name = parent_pks[0]
        parent_pk_col = parent.__pg_columns__[pk_name]
        disc_col_name = parent.__pg_discriminator_col__

        validated_variant: Enum | None = None
        if disc_col_name is not None:
            if variant is None:
                raise SchemaLintError(
                    f"CTI subtype {cls.__name__}(joined=True) inherits from discriminated table "
                    f"{parent.__name__!r}; pass `variant=<EnumMember>` to enforce disjointness."
                )
            validated_variant = validate_variant_member(
                cls.__name__, variant, parent, parent.__pg_cti_variants__
            )
        elif variant is not None:
            raise SchemaLintError(
                f"CTI subtype {cls.__name__}(joined=True, variant={variant!r}) requires parent "
                f"{parent.__name__!r} to declare a TypeTable-backed `pg.discriminator(...)`."
            )

        cls.__pg_cti_parent__ = parent
        cls.__pg_cti_pk__ = pk_name
        cls.__pg_variant__ = validated_variant
        cls.__pg_schema__ = schema if schema is not None else parent.__pg_schema__
        cls.__pg_table__ = name or _camel_to_snake(cls.__name__)
        cls.__pg_temp_mode__ = None

        columns: dict[str, Col[Any]] = {}
        order: list[str] = []
        own_order: list[str] = []
        spec_id_to_name: dict[int, str] = {}

        pk_init_default = (
            None
            if (parent_pk_col.identity or parent_pk_col.default_sql is not None)
            else parent_pk_col.default
        )
        sub_pk_desc: Col[Any] = Col(
            name=pk_name,
            pg_type=parent_pk_col.pg_type,
            nullable=False,
            owner=cls,
            spec=_FieldSpec(
                primary_key=True,
                default=pk_init_default,
                default_factory=parent_pk_col.default_factory,
            ),
            enum_type=parent_pk_col.enum_type,
        )
        setattr(cls, pk_name, sub_pk_desc)
        columns[pk_name] = sub_pk_desc
        order.append(pk_name)
        own_order.append(pk_name)

        for p_name in parent.__pg_column_order__:
            if p_name == pk_name:
                continue
            if p_name == disc_col_name and validated_variant is not None:
                parent_disc = parent.__pg_columns__[p_name]
                lit = format_sql_literal(validated_variant, parent_disc.pg_type)
                sub_disc: Col[Any] = Col(
                    name=p_name,
                    pg_type=parent_disc.pg_type,
                    nullable=False,
                    owner=cls,
                    spec=_FieldSpec(
                        default=validated_variant,
                        default_sql=lit,
                        discriminator=parent.__pg_discriminator_spec__,
                    ),
                    enum_type=parent_disc.enum_type,
                )
                setattr(cls, p_name, sub_disc)
                columns[p_name] = sub_disc
                order.append(p_name)
                own_order.append(p_name)
                cls.__pg_discriminator_col__ = p_name
                cls.__pg_discriminator_spec__ = parent.__pg_discriminator_spec__
                cls.__pg_resolved_checks__.append(
                    ResolvedCheck(
                        name=f"chk_{cls.__pg_table__}_{p_name}",
                        expr_sql=f'"{p_name}" = {lit}',
                    )
                )
            else:
                columns[p_name] = parent.__pg_columns__[p_name]
                order.append(p_name)

        for field_name in own_anns:
            ann = all_hints[field_name]
            if field_name.startswith("_") or get_origin(ann) is ClassVar:
                continue
            if field_name in columns:
                raise SchemaLintError(
                    f"CTI subtype {cls.__name__!r} cannot re-declare inherited column "
                    f"{field_name!r} from {parent.__name__!r}"
                )
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            if isinstance(raw_spec, _FieldSpec):
                spec_id_to_name[id(raw_spec)] = field_name
                spec = raw_spec
            else:
                spec = _FieldSpec(default=raw_spec)
            if spec.primary_key:
                raise SchemaLintError(
                    f"CTI subtype {cls.__name__!r} shares parent primary key {pk_name!r} "
                    f"and cannot declare another PK column {field_name!r}"
                )
            resolved = resolve_pg_type(ann, col_origin=Col)
            descriptor: Col[Any] = Col(
                name=field_name,
                pg_type=resolved.pg_type,
                nullable=resolved.nullable,
                owner=cls,
                spec=spec,
                enum_type=resolved.enum_type,
            )
            setattr(cls, field_name, descriptor)
            columns[field_name] = descriptor
            order.append(field_name)
            own_order.append(field_name)

        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = tuple(order)
        cls.__pg_own_columns__ = tuple(own_order)
        cls._resolve_constraints(columns, own_order, spec_id_to_name)

        if disc_col_name is not None and validated_variant is not None:
            parent.__pg_cti_variants__[validated_variant] = cls
            uq_cols = (pk_name, disc_col_name)
            if not any(u.columns == uq_cols for u in parent.__pg_resolved_uniques__):
                parent.__pg_resolved_uniques__ = (
                    *parent.__pg_resolved_uniques__,
                    ResolvedUnique(columns=uq_cols),
                )
            sub_fk = ResolvedForeignKey(
                columns=(pk_name, disc_col_name),
                ref_schema=parent.__pg_schema__,
                ref_table=parent.__pg_table__,
                ref_columns=(pk_name, disc_col_name),
                on_delete="cascade",
                auto_index=False,
            )
        else:
            sub_fk = ResolvedForeignKey(
                columns=(pk_name,),
                ref_schema=parent.__pg_schema__,
                ref_table=parent.__pg_table__,
                ref_columns=(pk_name,),
                on_delete="cascade",
                auto_index=True,
            )
        cls.__pg_resolved_fks__ = (sub_fk, *cls.__pg_resolved_fks__)

    @classmethod
    def _register_mixin(cls, all_hints: dict[str, Any], own_anns: dict[str, Any]) -> None:
        mixin_specs: dict[str, tuple[Any, _FieldSpec]] = {}
        mixin_order: list[str] = []
        for base in reversed(cls.__mro__[1:]):
            if issubclass(base, Table) and base.__pg_abstract__:
                for m_name in base.__pg_mixin_order__:
                    if m_name not in mixin_specs:
                        mixin_specs[m_name] = base.__pg_mixin_specs__[m_name]
                        mixin_order.append(m_name)
        for field_name in own_anns:
            if field_name.startswith("_") or get_origin(all_hints[field_name]) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            spec = raw_spec if isinstance(raw_spec, _FieldSpec) else _FieldSpec(default=raw_spec)
            mixin_specs[field_name] = (all_hints[field_name], spec)
            if field_name not in mixin_order:
                mixin_order.append(field_name)
        cls.__pg_mixin_specs__ = mixin_specs
        cls.__pg_mixin_order__ = tuple(mixin_order)

    @classmethod
    def _find_sti_root(cls, variant: Any) -> type[Table]:
        for base in cls.__mro__[1:]:
            if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                root = base.__pg_sti_root__ or base
                if root.__pg_discriminator_col__ is not None:
                    return root
        raise SchemaLintError(
            f"{cls.__name__}(variant={variant!r}) must inherit from a Table "
            "declaring a TypeTable-backed `pg.discriminator(...)` column"
        )

    @classmethod
    def _resolve_constraints(
        cls,
        columns: dict[str, Col[Any]],
        order: list[str],
        spec_id_to_name: dict[int, str],
    ) -> None:
        def _resolve_ref(ref: Any) -> str:
            if isinstance(ref, str):
                return ref
            if isinstance(ref, Col):
                return ref.name
            if id(ref) in spec_id_to_name:
                return spec_id_to_name[id(ref)]
            raise TypeError(f"Unrecognized column reference in constraint: {ref!r}")

        resolved_fks: list[ResolvedForeignKey] = []
        for col_name in order:
            c = columns[col_name]
            if c.fk is not None:
                resolved_fks.append(
                    ResolvedForeignKey(
                        columns=(c.name,),
                        ref_schema=c.fk.ref_schema,
                        ref_table=c.fk.ref_table,
                        ref_columns=(c.fk.ref_column,),
                        on_delete=c.fk.on_delete,
                        auto_index=c.fk.auto_index,
                    )
                )

        resolved_uniques: list[ResolvedUnique] = []
        resolved_temporal: list[ResolvedTemporal] = []
        for constraint in cls.__dict__.get("__constraints__", ()):
            if isinstance(constraint, PrimaryKey):
                for ref in constraint.col_refs:
                    columns[_resolve_ref(ref)].primary_key = True
            elif isinstance(constraint, Unique):
                resolved_uniques.append(
                    ResolvedUnique(
                        name=constraint.name,
                        columns=tuple(_resolve_ref(r) for r in constraint.col_refs),
                    )
                )
            elif isinstance(constraint, Check):
                cls.__pg_resolved_checks__.append(
                    ResolvedCheck(name=constraint.name, expr_sql=constraint.expr_sql)
                )
            elif isinstance(constraint, ForeignKey):
                local_cols = tuple(_resolve_ref(r) for r in constraint.local_refs)
                if not constraint.ref_cols:
                    raise ValueError("ForeignKey requires referenced columns")
                if len(local_cols) != len(constraint.ref_cols):
                    raise ValueError("ForeignKey local and referenced column counts must match")
                ref_owner = constraint.ref_cols[0].owner
                ref_cols = tuple(c.name for c in constraint.ref_cols)
                on_del: str | None
                on_del_cols: tuple[str, ...] = ()
                if isinstance(constraint.on_delete, SetNull):
                    on_del = "set_null"
                    on_del_cols = tuple(_resolve_ref(r) for r in constraint.on_delete.col_refs)
                else:
                    on_del = constraint.on_delete
                resolved_fks.append(
                    ResolvedForeignKey(
                        name=constraint.name,
                        columns=local_cols,
                        ref_schema=ref_owner.__pg_schema__,
                        ref_table=ref_owner.__pg_table__,
                        ref_columns=ref_cols,
                        on_delete=on_del,
                        on_delete_columns=on_del_cols,
                        auto_index=constraint.auto_index,
                    )
                )
            elif isinstance(constraint, (TemporalPrimaryKey, TemporalUnique)):
                names = tuple(_resolve_ref(ref) for ref in constraint.col_refs)
                resolved_temporal.append(
                    ResolvedTemporal(
                        name=constraint.name,
                        columns=names[:-1],
                        range_column=names[-1],
                        is_primary_key=isinstance(constraint, TemporalPrimaryKey),
                    )
                )
        cls.__pg_resolved_fks__ = tuple(resolved_fks)
        cls.__pg_resolved_uniques__ = tuple(resolved_uniques)
        cls.__pg_resolved_temporal__ = tuple(resolved_temporal)

    def __init__(self, **kwargs: Any) -> None:
        cls = type(self)
        if cls.__pg_variant__ is not None:
            disc = (
                cls.__pg_sti_root__.__pg_discriminator_col__
                if cls.__pg_sti_root__ is not None
                else cls.__pg_discriminator_col__
            )
            if disc is not None and disc not in kwargs:
                kwargs[disc] = cls.__pg_variant__
        for name in self.__pg_column_order__:
            c = self.__pg_columns__[name]
            if name in kwargs:
                if c.generated is not None:
                    raise ValueError(f"Cannot manually assign generated column {name!r}")
                object.__setattr__(self, c.slot_name, kwargs[name])
            elif c.default_factory is not None:
                object.__setattr__(self, c.slot_name, c.default_factory())
            elif c.default is not _UNSET:
                object.__setattr__(self, c.slot_name, c.default)
            elif c.identity or c.default_sql is not None or c.generated is not None:
                object.__setattr__(self, c.slot_name, None)
            else:
                raise TypeError(f"{cls.__name__}() missing required argument: {name!r}")

    @classmethod
    def _from_row[RowT: "Table"](cls: type[RowT], row: tuple[Any, ...]) -> RowT:
        if cls.__pg_variants__ and cls.__pg_discriminator_col__ is not None:
            row_map = {
                name: _hydrate_value(cls.__pg_columns__[name], val)
                for name, val in zip(cls.__pg_column_order__, row, strict=True)
            }
            disc_val = row_map.get(cls.__pg_discriminator_col__)
            target_cls: type[Any] = cls.__pg_variants__.get(disc_val, cls)
            inst = object.__new__(target_cls)
            for name in target_cls.__pg_column_order__:
                object.__setattr__(inst, target_cls.__pg_columns__[name].slot_name, row_map[name])
            return inst  # type: ignore[return-value]
        inst = object.__new__(cls)
        for name, val in zip(cls.__pg_column_order__, row, strict=True):
            c = cls.__pg_columns__[name]
            object.__setattr__(inst, c.slot_name, _hydrate_value(c, val))
        return inst

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        if cls.__pg_abstract__:
            raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
        cols_spec = tuple(
            ColumnIrSpec(
                name=c.name,
                pg_type=c.pg_type,
                nullable=c.nullable,
                primary_key=c.primary_key,
                unique=c.unique,
                identity=c.identity,
                is_discriminator=c.name == cls.__pg_discriminator_col__,
                default_sql=c.default_sql,
                generated=c.generated,
            )
            for name in cls.__pg_own_columns__
            for c in (cls.__pg_columns__[name],)
        )
        checks = list(cls.__pg_resolved_checks__)
        if cls.__pg_variants__ and cls.__pg_discriminator_col__ is not None:
            disc = cls.__pg_discriminator_col__
            disc_ty = cls.__pg_columns__[disc].pg_type
            all_variant_cols: list[str] = []
            for v_cols in cls.__pg_variant_own_cols__.values():
                for c_name in v_cols:
                    if c_name not in all_variant_cols:
                        all_variant_cols.append(c_name)
            for v_member in cls.__pg_variants__:
                own_set = set(cls.__pg_variant_own_cols__.get(v_member, ()))
                req_cols = cls.__pg_variant_required_cols__.get(v_member, ())
                forbidden_cols = [c for c in all_variant_cols if c not in own_set]
                clauses = [f'"{c}" IS NOT NULL' for c in req_cols] + [
                    f'"{c}" IS NULL' for c in forbidden_cols
                ]
                if clauses:
                    lit = format_sql_literal(v_member, disc_ty)
                    checks.append(
                        ResolvedCheck(
                            name=f"chk_{cls.__pg_table__}_{v_member.name.lower()}",
                            expr_sql=f'"{disc}" <> {lit} OR ({" AND ".join(clauses)})',
                        )
                    )
            lits = ", ".join(format_sql_literal(v, disc_ty) for v in cls.__pg_variants__)
            checks.append(
                ResolvedCheck(
                    name=f"chk_{cls.__pg_table__}_{disc}_variants",
                    expr_sql=f'"{disc}" IN ({lits})',
                )
            )
        elif cls.__pg_cti_variants__ and cls.__pg_discriminator_col__ is not None:
            disc = cls.__pg_discriminator_col__
            disc_ty = cls.__pg_columns__[disc].pg_type
            lits = ", ".join(format_sql_literal(v, disc_ty) for v in cls.__pg_cti_variants__)
            checks.append(
                ResolvedCheck(
                    name=f"chk_{cls.__pg_table__}_{disc}_variants",
                    expr_sql=f'"{disc}" IN ({lits})',
                )
            )
        return TableIrSpec(
            schema=cls.__pg_schema__,
            name=cls.__pg_table__,
            columns=cols_spec,
            foreign_keys=cls.__pg_resolved_fks__,
            unique_constraints=cls.__pg_resolved_uniques__,
            temporal_constraints=cls.__pg_resolved_temporal__,
            checks=tuple(checks),
            partition_by=cls.__pg_partition_by__,
            temp_mode=cls.__pg_temp_mode__,
        )

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{name}={getattr(self, self.__pg_columns__[name].slot_name)!r}"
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


class TypeTable(Table, abstract=True):
    """Lookup table base class backed by a Python Enum (enforces unique `code` column)."""

    code: Col[str] = col(unique=True)


def to_svg_erd(*tables: type[Table]) -> str:
    return render_svg_erd([t._to_ir_spec() for t in tables])
