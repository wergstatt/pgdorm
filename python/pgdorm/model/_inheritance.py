from enum import Enum
from typing import ClassVar, cast

from pgdorm.model._columns import Col, ColBase
from pgdorm.model._rules import (
    InheritanceTableCls,
    camel_to_snake,
    format_sql_literal,
    resolve_constraints,
    validate_table_naming,
    validate_variant_member,
)
from pgdorm.model._types import (
    UNSET,
    CtiDisjointSpec,
    CtiSubtypeInfo,
    DiscriminatedRootInfo,
    DiscriminatorSpec,
    PgValue,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedUnique,
    SchemaLintError,
    StiVariantInfo,
    TableRef,
    TypeFormLike,
    _FieldSpec,
    get_type_origin,
    resolve_pg_type,
)


def _parent_discriminator[TableClsT: TableRef](
    parent: InheritanceTableCls[TableClsT],
) -> tuple[str, DiscriminatorSpec] | None:
    match parent.__pg_inheritance__:
        case DiscriminatedRootInfo(discriminator_col=col_name, discriminator_spec=spec):
            return (col_name, spec)
        case CtiSubtypeInfo(
            disjoint=CtiDisjointSpec(discriminator_col=col_name, discriminator_spec=spec)
        ):
            return (col_name, spec)
        case _:
            return None


def init_cti_subclass[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    parent: InheritanceTableCls[TableClsT] | None,
    all_hints: dict[str, TypeFormLike],
    own_anns: dict[str, TypeFormLike],
    schema: str | None,
    variant: Enum | PgValue | None,
) -> None:
    if parent is None:
        raise SchemaLintError(f"{cls.__name__}(joined=True) must subclass a concrete Table")
    if parent.__pg_frozen__:
        raise SchemaLintError(
            f"Cannot register CTI subtype {cls.__name__!r} on frozen table "
            f"{parent.__name__!r}; import all subtypes before calling Registry.freeze()."
        )
    if isinstance(parent.__pg_inheritance__, StiVariantInfo):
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
    parent_disc_info = _parent_discriminator(parent)

    disc_col_name: str | None = None
    disc_spec: DiscriminatorSpec | None = None
    validated_variant: Enum | None = None
    if parent_disc_info is not None:
        disc_col_name, disc_spec = parent_disc_info
        if variant is None:
            raise SchemaLintError(
                f"CTI subtype {cls.__name__}(joined=True) inherits from discriminated table "
                f"{parent.__name__!r}; pass `variant=<EnumMember>` to enforce disjointness."
            )
        validated_variant = validate_variant_member(
            cls.__name__, variant, disc_spec, parent.__pg_cti_variants__
        )
    elif variant is not None:
        raise SchemaLintError(
            f"CTI subtype {cls.__name__}(joined=True, variant={variant!r}) requires parent "
            f"{parent.__name__!r} to declare a TypeTable-backed `pg.discriminator(...)`."
        )

    disjoint_spec = (
        CtiDisjointSpec(
            variant=validated_variant,
            discriminator_col=disc_col_name,
            discriminator_spec=disc_spec,
        )
        if disc_col_name is not None and disc_spec is not None and validated_variant is not None
        else None
    )
    cls.__pg_inheritance__ = CtiSubtypeInfo(
        parent=cast(TableClsT, parent),
        pk_name=pk_name,
        disjoint=disjoint_spec,
    )
    cls.__pg_schema__ = schema if schema is not None else parent.__pg_schema__
    cls.__pg_table__ = camel_to_snake(cls.__name__)
    cls.__pg_temp_mode__ = None
    validate_table_naming(
        cls.__name__,
        cls.__pg_table__,
        is_type_table=False,
        temp_mode=None,
        read_only=False,
    )
    if (cls.__pg_schema__, cls.__pg_table__) == (parent.__pg_schema__, parent.__pg_table__):
        raise SchemaLintError(
            f"CTI subtype {cls.__name__!r} cannot share physical table "
            f"{cls.__pg_table__!r} with its parent {parent.__name__!r}."
        )

    columns: dict[str, ColBase] = {}
    order: list[str] = []
    own_order: list[str] = []
    spec_id_to_name: dict[int, str] = {}

    pk_init_default = (
        None
        if (parent_pk_col.identity or parent_pk_col.default_sql is not None)
        else parent_pk_col.default
    )
    sub_pk_desc: ColBase = parent_pk_col._clone(
        owner=cls,
        nullable=False,
        spec=_FieldSpec(
            primary_key=True,
            default=pk_init_default,
            default_factory=parent_pk_col.default_factory,
        ),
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
            sub_disc: ColBase = parent_disc._clone(
                owner=cls,
                nullable=False,
                spec=_FieldSpec(
                    default=validated_variant,
                    default_sql=lit,
                    discriminator=disc_spec,
                ),
            )
            setattr(cls, p_name, sub_disc)
            columns[p_name] = sub_disc
            order.append(p_name)
            own_order.append(p_name)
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
        if field_name.startswith("_") or get_type_origin(ann) is ClassVar:
            continue
        if field_name in columns:
            raise SchemaLintError(
                f"CTI subtype {cls.__name__!r} cannot re-declare inherited column "
                f"{field_name!r} from {parent.__name__!r}"
            )
        raw_spec = cls.__dict__.get(field_name, UNSET)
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
        descriptor: ColBase = Col.from_resolved(
            name=field_name,
            resolved=resolved,
            owner=cls,
            spec=spec,
        )
        setattr(cls, field_name, descriptor)
        columns[field_name] = descriptor
        order.append(field_name)
        own_order.append(field_name)

    cls.__pg_columns__ = columns
    cls.__pg_column_order__ = tuple(order)
    cls.__pg_own_columns__ = tuple(own_order)
    resolve_constraints(cls, columns, own_order, spec_id_to_name)

    if disc_col_name is not None and validated_variant is not None:
        parent.__pg_cti_variants__[validated_variant] = cast(TableClsT, cls)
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


def build_inheritance_checks[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
) -> list[ResolvedCheck]:
    checks = list(cls.__pg_resolved_checks__)
    disc_info = _parent_discriminator(cls)
    if disc_info is None:
        return checks
    disc, _ = disc_info
    if cls.__pg_variants__:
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
    elif cls.__pg_cti_variants__:
        disc_ty = cls.__pg_columns__[disc].pg_type
        lits = ", ".join(format_sql_literal(v, disc_ty) for v in cls.__pg_cti_variants__)
        checks.append(
            ResolvedCheck(
                name=f"chk_{cls.__pg_table__}_{disc}_variants",
                expr_sql=f'"{disc}" IN ({lits})',
            )
        )
    return checks
