from enum import Enum

from pgdorm.enums import OnDelete
from pgdorm.model._auto_ident import auto_ck_ident, auto_fk_ident, auto_uq_ident
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    CtiDisjointSpec,
    CtiSubtypeInfo,
    DiscriminatedRootInfo,
    DiscriminatorSpec,
    StiVariantInfo,
)
from pgdorm.model._defaults import _FieldSpec
from pgdorm.model._ir_specs import ResolvedCheck, ResolvedForeignKey, ResolvedUnique
from pgdorm.model._meta import iter_own_field_specs
from pgdorm.model._rules import (
    InheritanceTableCls,
    camel_to_snake,
    format_sql_literal,
    resolve_constraints,
    resolve_generated,
    validate_table_naming,
    validate_variant_member,
)
from pgdorm.model._types import (
    PgValue,
    SchemaLintError,
    TableRef,
    TypeFormLike,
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


def _validate_cti_parent[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    parent: InheritanceTableCls[TableClsT],
    variant: Enum | PgValue | None,
) -> tuple[str, CtiDisjointSpec | None]:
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
    parent_disc = _parent_discriminator(parent)
    if parent_disc is None:
        if variant is not None:
            raise SchemaLintError(
                f"CTI subtype {cls.__name__}(joined=True, variant={variant!r}) requires parent "
                f"{parent.__name__!r} to declare a TypeTable-backed `pg.discriminator(...)`."
            )
        return parent_pks[0], None
    disc_col_name, disc_spec = parent_disc
    if variant is None:
        raise SchemaLintError(
            f"CTI subtype {cls.__name__}(joined=True) inherits from discriminated table "
            f"{parent.__name__!r}; pass `variant=<EnumMember>` to enforce disjointness."
        )
    validated = validate_variant_member(
        cls.__name__, variant, disc_spec, parent.__pg_cti_variants__
    )
    return parent_pks[0], CtiDisjointSpec(
        variant=validated, discriminator_col=disc_col_name, discriminator_spec=disc_spec
    )


def _populate_cti_inherited_columns[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    parent: InheritanceTableCls[TableClsT],
    pk_name: str,
    disjoint: CtiDisjointSpec | None,
) -> tuple[dict[str, ColBase], list[str], list[str]]:
    parent_pk_col = parent.__pg_columns__[pk_name]
    pk_init_default = (
        None
        if (parent_pk_col.identity or parent_pk_col.default_sql is not None)
        else parent_pk_col.default
    )
    sub_pk: ColBase = parent_pk_col._clone(
        owner=cls,
        nullable=False,
        spec=_FieldSpec(
            primary_key=True,
            default=pk_init_default,
            default_factory=parent_pk_col.default_factory,
        ),
    )
    setattr(cls, pk_name, sub_pk)
    columns: dict[str, ColBase] = {pk_name: sub_pk}
    order = [pk_name]
    own_order = [pk_name]

    for p_name in parent.__pg_column_order__:
        if p_name == pk_name:
            continue
        if disjoint is not None and p_name == disjoint.discriminator_col:
            parent_disc = parent.__pg_columns__[p_name]
            lit = format_sql_literal(disjoint.variant, parent_disc.pg_type)
            sub_disc: ColBase = parent_disc._clone(
                owner=cls,
                nullable=False,
                spec=_FieldSpec(
                    default=disjoint.variant,
                    default_sql=lit,
                    discriminator=disjoint.discriminator_spec,
                ),
            )
            setattr(cls, p_name, sub_disc)
            columns[p_name] = sub_disc
            order.append(p_name)
            own_order.append(p_name)
            expr_sql = f'"{p_name}" = {lit}'
            cls.__pg_resolved_checks__.append(
                ResolvedCheck(name=auto_ck_ident(cls.__pg_table__, expr_sql), expr_sql=expr_sql)
            )
        else:
            columns[p_name] = parent.__pg_columns__[p_name]
            order.append(p_name)
    return columns, order, own_order


def _attach_cti_parent_fk[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    parent: InheritanceTableCls[TableClsT],
    pk_name: str,
    disjoint: CtiDisjointSpec | None,
) -> None:
    if disjoint is not None:
        uq_cols = (pk_name, disjoint.discriminator_col)
        if not any(u.columns == uq_cols for u in parent.__pg_resolved_uniques__):
            parent.__pg_resolved_uniques__ = (
                *parent.__pg_resolved_uniques__,
                ResolvedUnique(name=auto_uq_ident(parent.__pg_table__, uq_cols), columns=uq_cols),
            )
        sub_fk = ResolvedForeignKey(
            name=auto_fk_ident(cls.__pg_table__, uq_cols, parent.__pg_table__, uq_cols),
            columns=uq_cols,
            ref_schema=parent.__pg_schema__,
            ref_table=parent.__pg_table__,
            ref_columns=uq_cols,
            on_delete=OnDelete.CASCADE,
            auto_index=False,
        )
    else:
        sub_fk = ResolvedForeignKey(
            name=auto_fk_ident(cls.__pg_table__, (pk_name,), parent.__pg_table__, (pk_name,)),
            columns=(pk_name,),
            ref_schema=parent.__pg_schema__,
            ref_table=parent.__pg_table__,
            ref_columns=(pk_name,),
            on_delete=OnDelete.CASCADE,
            auto_index=True,
        )
    cls.__pg_resolved_fks__ = (sub_fk, *cls.__pg_resolved_fks__)


def init_cti_subclass[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    parent: InheritanceTableCls[TableClsT],
    all_hints: dict[str, TypeFormLike],
    own_anns: dict[str, TypeFormLike],
    schema: str | None,
    variant: Enum | PgValue | None,
) -> tuple[str, CtiDisjointSpec | None, Enum | None]:
    pk_name, disjoint = _validate_cti_parent(cls, parent, variant)
    cls.__pg_schema__ = schema if schema is not None else parent.__pg_schema__
    cls.__pg_table__ = camel_to_snake(cls.__name__)
    cls.__pg_temp_mode__ = None
    validate_table_naming(
        cls.__name__, cls.__pg_table__, is_type_table=False, temp_mode=None, read_only=False
    )
    if (cls.__pg_schema__, cls.__pg_table__) == (parent.__pg_schema__, parent.__pg_table__):
        raise SchemaLintError(
            f"CTI subtype {cls.__name__!r} cannot share physical table "
            f"{cls.__pg_table__!r} with its parent {parent.__name__!r}."
        )

    columns, order, own_order = _populate_cti_inherited_columns(cls, parent, pk_name, disjoint)
    for field_name, ann, spec in iter_own_field_specs(cls.__dict__, own_anns, all_hints):
        if field_name in columns:
            raise SchemaLintError(
                f"CTI subtype {cls.__name__!r} cannot re-declare inherited column "
                f"{field_name!r} from {parent.__name__!r}"
            )
        if spec.primary_key:
            raise SchemaLintError(
                f"CTI subtype {cls.__name__!r} shares parent primary key {pk_name!r} "
                f"and cannot declare another PK column {field_name!r}"
            )
        descriptor: ColBase = Col.from_resolved(
            name=field_name,
            resolved=resolve_pg_type(ann, col_origin=Col),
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
    resolve_generated(cls, columns)
    resolve_constraints(cls, columns, own_order)
    _attach_cti_parent_fk(cls, parent, pk_name, disjoint)
    return pk_name, disjoint, (disjoint.variant if disjoint is not None else None)


def _variant_in_check(
    table: str, disc: str, disc_ty: str, variants: set[Enum] | list[Enum]
) -> ResolvedCheck:
    lits = ", ".join(format_sql_literal(v, disc_ty) for v in variants)
    expr_sql = f'"{disc}" IN ({lits})'
    return ResolvedCheck(name=auto_ck_ident(table, expr_sql), expr_sql=expr_sql)


def _sti_variant_checks[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT], disc: str, disc_ty: str
) -> list[ResolvedCheck]:
    all_variant_cols = list(
        dict.fromkeys(c for v_cols in cls.__pg_variant_own_cols__.values() for c in v_cols)
    )
    out: list[ResolvedCheck] = []
    for v_member in cls.__pg_variants__:
        own_set = set(cls.__pg_variant_own_cols__.get(v_member, ()))
        req_cols = cls.__pg_variant_required_cols__.get(v_member, ())
        clauses = [f'"{c}" IS NOT NULL' for c in req_cols] + [
            f'"{c}" IS NULL' for c in all_variant_cols if c not in own_set
        ]
        if clauses:  # pragma: no branch
            lit = format_sql_literal(v_member, disc_ty)
            expr_sql = f'"{disc}" <> {lit} OR ({" AND ".join(clauses)})'
            out.append(
                ResolvedCheck(name=auto_ck_ident(cls.__pg_table__, expr_sql), expr_sql=expr_sql)
            )
    out.append(_variant_in_check(cls.__pg_table__, disc, disc_ty, list(cls.__pg_variants__)))
    return out


def build_inheritance_checks[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
) -> list[ResolvedCheck]:
    checks = list(cls.__pg_resolved_checks__)
    disc_info = _parent_discriminator(cls)
    if disc_info is None:
        return checks
    disc, _ = disc_info
    disc_ty = cls.__pg_columns__[disc].pg_type
    if cls.__pg_variants__:
        checks.extend(_sti_variant_checks(cls, disc, disc_ty))
    elif cls.__pg_cti_variants__:
        checks.append(
            _variant_in_check(cls.__pg_table__, disc, disc_ty, list(cls.__pg_cti_variants__))
        )
    return checks
