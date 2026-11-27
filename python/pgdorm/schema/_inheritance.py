from enum import Enum
from typing import Any, ClassVar, get_origin

from pgdorm.schema._columns import Col
from pgdorm.schema._rules import (
    camel_to_snake,
    format_sql_literal,
    resolve_constraints,
    validate_variant_member,
)
from pgdorm.schema._types import (
    _UNSET,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedUnique,
    SchemaLintError,
    _FieldSpec,
    resolve_pg_type,
)


def init_cti_subclass(
    cls: Any,
    *,
    parent: Any,
    all_hints: dict[str, Any],
    own_anns: dict[str, Any],
    schema: str | None,
    name: str | None,
    variant: Any,
) -> None:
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
    cls.__pg_table__ = name or camel_to_snake(cls.__name__)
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
        py_type=parent_pk_col.py_type,
        enum_type=parent_pk_col.enum_type,
        max_length=parent_pk_col.max_length,
        numeric_precision=parent_pk_col.numeric_precision,
        numeric_scale=parent_pk_col.numeric_scale,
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
                py_type=parent_disc.py_type,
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
            py_type=resolved.py_type,
            enum_type=resolved.enum_type,
            max_length=resolved.max_length,
            numeric_precision=resolved.numeric_precision,
            numeric_scale=resolved.numeric_scale,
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


def build_inheritance_checks(cls: Any) -> list[ResolvedCheck]:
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
    return checks
