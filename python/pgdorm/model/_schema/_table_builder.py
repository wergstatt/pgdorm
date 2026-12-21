"""STI variant propagation, mixin column assembly, and table subclass identity validation."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from pgdorm.enums import OnCommit
from pgdorm.model._expr import (
    ForeignKeySpec,
    PgValue,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    _FieldSpec,
    auto_ck_ident,
    auto_ix_ident,
)
from pgdorm.model._fields import (
    ColBase,
    DiscriminatedRootInfo,
    ResolvedCheck,
    ResolvedIndex,
    StiVariantInfo,
    iter_own_field_specs,
)
from pgdorm.model._rules import (
    InheritanceTableCls,
    build_and_attach_col,
    camel_to_snake,
    format_sql_literal,
    validate_required_schema,
    validate_reserved_schema,
    validate_table_naming,
    validate_variant_member,
)
from pgdorm.model._schema._table_slots import _iter_table_bases


def _variant_literal[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT], info: StiVariantInfo[TableClsT]
) -> tuple[str, str]:
    variant: Enum = info.variant
    disc_ty = sti_root.__pg_columns__[info.discriminator_col].pg_type
    return info.discriminator_col, format_sql_literal(variant, disc_ty)


def scoped_variant_constraints[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT],
    variant_cls: InheritanceTableCls[TableClsT],
    info: StiVariantInfo[TableClsT],
) -> tuple[list[ResolvedCheck], list[ResolvedIndex]]:
    """Scope a variant's CHECKs and UNIQUEs to its own rows of the shared single table."""
    disc, lit = _variant_literal(sti_root, info)
    table = sti_root.__pg_table__
    checks = [
        ResolvedCheck(name=auto_ck_ident(table, expr_sql), expr_sql=expr_sql, enforced=ck.enforced)
        for ck in variant_cls.__pg_resolved_checks__
        for expr_sql in (f"{disc} <> {lit} OR ({ck.expr_sql})",)
    ]
    where_sql = f"{disc} = {lit}"
    own_cols = sti_root.__pg_variant_own_cols__.get(info.variant, ())
    raw_uniques = (
        [
            ResolvedIndex(
                name="", columns=uq.columns, unique=True, nulls_not_distinct=uq.nulls_not_distinct
            )
            for uq in variant_cls.__pg_resolved_uniques__
        ]
        + [
            ResolvedIndex(
                name="",
                columns=(c,),
                unique=True,
                nulls_not_distinct=variant_cls.__pg_columns__[c].nulls_not_distinct,
            )
            for c in own_cols
            if variant_cls.__pg_columns__[c].unique
        ]
        + [ix for ix in variant_cls.__pg_resolved_indexes__ if ix.unique]
    )
    indexes = [
        ResolvedIndex(
            name=auto_ix_ident(
                table,
                ix.columns,
                ix.column_orders,
                unique=True,
                where_sql=sw,
                using=str(ix.using),
                opclasses=ix.opclasses,
            ),
            columns=ix.columns,
            column_orders=ix.column_orders,
            unique=True,
            nulls_not_distinct=ix.nulls_not_distinct,
            where_sql=sw,
            using=ix.using,
            opclasses=ix.opclasses,
            include=ix.include,
            exprs=ix.exprs,
            storage_params=ix.storage_params,
        )
        for ix in raw_uniques
        for sw in (f"({where_sql}) AND ({ix.where_sql})" if ix.where_sql else where_sql,)
    ]
    return checks, indexes


@dataclass(frozen=True, kw_only=True, slots=True)
class TableIdentitySpec:
    """Physical/STI table identity options for `configure_sti_or_physical_identity`."""

    variant: Enum | PgValue | None = None
    schema: str | None = None
    temp: OnCommit | None = None
    is_type_table: bool = False
    read_only: bool = False


def configure_sti_or_physical_identity[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    sti_found: tuple[InheritanceTableCls[TableClsT], DiscriminatedRootInfo] | None,
    spec: TableIdentitySpec,
) -> Enum | None:
    if sti_found is not None:
        sti_root, sti_disc_info = sti_found
        if sti_root.__pg_frozen__:
            raise SchemaLintError(
                f"Cannot register STI variant {cls.__name__!r} on frozen table "
                f"{sti_root.__name__!r}; import all variants before calling Registry.freeze()."
            )
        validated_variant = validate_variant_member(
            cls.__name__, spec.variant, sti_disc_info.discriminator_spec, sti_root.__pg_variants__
        )
        cls.__pg_schema__ = sti_root.__pg_schema__
        cls.__pg_table__ = sti_root.__pg_table__
        cls.__pg_temp_mode__ = sti_root.__pg_temp_mode__
        return validated_variant

    if spec.temp is None:
        validate_required_schema(cls.__name__, spec.schema)
    cls.__pg_schema__ = spec.schema
    cls.__pg_table__ = camel_to_snake(cls.__name__)
    cls.__pg_temp_mode__ = spec.temp
    validate_table_naming(
        cls.__name__,
        cls.__pg_table__,
        is_type_table=spec.is_type_table,
        temp_mode=cls.__pg_temp_mode__,
        read_only=spec.read_only,
    )
    return None


def _col_conflict_sig(c: ColBase) -> tuple[object, ...]:
    return (c.pg_type, c.max_length, c.numeric_precision, c.numeric_scale, c.enum_type)


def _validate_sti_variant_col_attrs[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    sti_root: InheritanceTableCls[TableClsT],
    field_name: str,
    spec: _FieldSpec,
) -> None:
    if spec.generated is not None:
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} column {field_name!r} cannot use pg.generated(); "
            f"declare generated columns on STI root {sti_root.__name__!r}."
        )
    if spec.stamp is not None:
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} column {field_name!r} cannot use pg.{spec.stamp}_at(); "
            f"declare timestamp stamps on STI root {sti_root.__name__!r}."
        )
    if spec.default_sql is not None:
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} column {field_name!r} cannot declare server-side "
            f"SQL default {spec.default_sql!r}; declare server defaults on STI root "
            f"{sti_root.__name__!r} or use a Python default on the variant."
        )


def _check_sti_redeclared_attrs[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    sti_root: InheritanceTableCls[TableClsT],
    existing: ColBase,
    descriptor: ColBase,
) -> None:
    field_name = descriptor.name
    if _col_conflict_sig(existing) != _col_conflict_sig(descriptor):
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
            f"conflicting type {descriptor.pg_type!r} (existing on {sti_root.__name__!r}: "
            f"{existing.pg_type!r})"
        )
    if existing.secret != descriptor.secret:
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
            f"conflicting secret={descriptor.secret!r} "
            f"(existing on {sti_root.__name__!r}: {existing.secret!r})"
        )
    if existing.indexed != descriptor.indexed:
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
            f"conflicting index={descriptor.indexed!r} "
            f"(existing on {sti_root.__name__!r}: {existing.indexed!r})"
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PendingStiVariant:
    own_cols: tuple[str, ...]
    required_cols: tuple[str, ...]
    new_root_cols: tuple[tuple[str, ColBase], ...]
    root_fk_updates: tuple[tuple[ColBase, ForeignKeySpec], ...]


def _stage_sti_variant_column[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    sti_root: InheritanceTableCls[TableClsT],
    descriptor: ColBase,
    spec: _FieldSpec,
    new_root_cols: list[tuple[str, ColBase]],
    root_fk_updates: list[tuple[ColBase, ForeignKeySpec]],
) -> None:
    field_name = descriptor.name
    _validate_sti_variant_col_attrs(cls, sti_root, field_name, spec)
    existing = sti_root.__pg_columns__.get(field_name)
    if existing is None:
        # Uniqueness is scoped to the declaring variant's rows (see `scoped_variant_constraints`).
        root_spec = _FieldSpec(
            default=None,
            index=spec.index,
            fk=spec.fk,
            self_fk=spec.self_fk,
            logical_fk=spec.logical_fk,
            immutable=spec.immutable,
            secret=spec.secret,
        )
        cloned = descriptor._clone(owner=sti_root, nullable=True, spec=root_spec)
        new_root_cols.append((field_name, cloned))
        return
    _check_sti_redeclared_attrs(cls, sti_root, existing, descriptor)
    if spec.fk is None:
        return
    if existing.fk is None:
        root_fk_updates.append((existing, spec.fk))
    elif (existing.fk.ref_schema, existing.fk.ref_table, existing.fk.ref_column) != (
        spec.fk.ref_schema,
        spec.fk.ref_table,
        spec.fk.ref_column,
    ):
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
            f"conflicting foreign key target {spec.fk.ref_table}.{spec.fk.ref_column} "
            f"(existing on {sti_root.__name__!r}: {existing.fk.ref_table}.{existing.fk.ref_column})"
        )


def commit_sti_variant_columns[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT], pending: PendingStiVariant
) -> None:
    for field_name, root_col in pending.new_root_cols:
        sti_root.__pg_columns__[field_name] = root_col
        setattr(sti_root, f"_col_{field_name}", None)
        sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)
        sti_root.__pg_own_columns__ = sti_root.__pg_column_order__
    for existing, fk_spec in pending.root_fk_updates:
        existing.fk = fk_spec


def validate_sti_variant_constraints[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT], variant_cls: InheritanceTableCls[TableClsT]
) -> None:
    checks = (
        (bool(variant_cls.__pg_resolved_temporal__), "TemporalUnique", "temporal constraints"),
        (
            variant_cls.__pg_partition_by__ is not None
            or variant_cls.__pg_external_partition__ is not None,
            "PartitionBy/ExternalPartition",
            "partitioning",
        ),
        (bool(variant_cls.__pg_resolved_excludes__), "Exclude", "exclusion constraints"),
    )
    for invalid, what, scope in checks:
        if invalid:
            raise SchemaLintError(
                f"STI variant {variant_cls.__name__!r} cannot declare {what}; "
                f"declare {scope} on STI root {sti_root.__name__!r}."
            )


def propagate_sti_variant_constraints[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT],
    variant_cls: InheritanceTableCls[TableClsT],
) -> None:
    """Merge a validated variant's FKs, indexes, CHECKs, and UNIQUEs onto its physical root."""
    existing_fks = {fk.name for fk in sti_root.__pg_resolved_fks__}
    sti_root.__pg_resolved_fks__ = (
        *sti_root.__pg_resolved_fks__,
        *(fk for fk in variant_cls.__pg_resolved_fks__ if fk.name not in existing_fks),
    )
    existing_lfks = {
        (fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns)
        for fk in sti_root.__pg_logical_fks__
    }
    sti_root.__pg_logical_fks__ = (
        *sti_root.__pg_logical_fks__,
        *(
            fk
            for fk in variant_cls.__pg_logical_fks__
            if (fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns) not in existing_lfks
        ),
    )
    info = variant_cls.__pg_inheritance__
    assert isinstance(info, StiVariantInfo)
    scoped_checks, scoped_uniques = scoped_variant_constraints(sti_root, variant_cls, info)
    sti_root.__pg_resolved_checks__ = [*sti_root.__pg_resolved_checks__, *scoped_checks]

    existing_ix = {ix.name for ix in sti_root.__pg_resolved_indexes__}
    merged_ix = list(sti_root.__pg_resolved_indexes__)
    plain_ix = (ix for ix in variant_cls.__pg_resolved_indexes__ if not ix.unique)
    for ix in (*plain_ix, *scoped_uniques):
        if ix.name not in existing_ix:
            existing_ix.add(ix.name)
            merged_ix.append(ix)
    sti_root.__pg_resolved_indexes__ = tuple(merged_ix)


def collect_table_own_columns[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    own_anns: Mapping[str, TypeFormLike],
    all_hints: Mapping[str, TypeFormLike],
    columns: dict[str, ColBase],
    order: list[str],
    sti_root: InheritanceTableCls[TableClsT] | None,
) -> PendingStiVariant | None:
    own_variant_cols: list[str] = []
    own_variant_required_cols: list[str] = []
    new_root_cols: list[tuple[str, ColBase]] = []
    root_fk_updates: list[tuple[ColBase, ForeignKeySpec]] = []
    for field_name, ann, raw_spec in iter_own_field_specs(cls.__dict__, own_anns, all_hints):
        descriptor, spec = build_and_attach_col(cls, field_name, ann, raw_spec)
        columns[field_name] = descriptor
        if field_name not in order:
            order.append(field_name)
        if sti_root is not None:
            own_variant_cols.append(field_name)
            if not descriptor.nullable:
                own_variant_required_cols.append(field_name)
            _stage_sti_variant_column(
                cls, sti_root, descriptor, spec, new_root_cols, root_fk_updates
            )
    if sti_root is None:
        return None
    return PendingStiVariant(
        own_cols=tuple(own_variant_cols),
        required_cols=tuple(own_variant_required_cols),
        new_root_cols=tuple(new_root_cols),
        root_fk_updates=tuple(root_fk_updates),
    )


def apply_abstract_mixins[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    mro: tuple[type[object], ...],
    table_base: type[object],
    columns: dict[str, ColBase],
    order: list[str],
    own_anns: Mapping[str, TypeFormLike],
) -> None:
    for base in _iter_table_bases(mro, table_base, abstract=True, reverse=True):
        mixin_specs: Mapping[str, tuple[TypeFormLike, _FieldSpec]] = getattr(
            base, "__pg_mixin_specs__", {}
        )
        for m_name in getattr(base, "__pg_mixin_order__", ()):
            if m_name in columns or m_name in own_anns:
                continue
            m_ann, m_spec = mixin_specs[m_name]
            desc, _ = build_and_attach_col(cls, m_name, m_ann, m_spec)
            columns[m_name] = desc
            order.append(m_name)


def register_mixin_specs(
    cls_dict: Mapping[str, object],
    mro: tuple[type[object], ...],
    table_base: type[object],
    all_hints: dict[str, TypeFormLike],
    own_anns: dict[str, TypeFormLike],
) -> tuple[dict[str, tuple[TypeFormLike, _FieldSpec]], tuple[str, ...]]:
    mixin_specs: dict[str, tuple[TypeFormLike, _FieldSpec]] = {}
    mixin_order: list[str] = []
    for base in _iter_table_bases(mro, table_base, abstract=True, reverse=True):
        base_specs: Mapping[str, tuple[TypeFormLike, _FieldSpec]] = getattr(
            base, "__pg_mixin_specs__", {}
        )
        for m_name in getattr(base, "__pg_mixin_order__", ()):
            if m_name not in mixin_specs:
                mixin_specs[m_name] = base_specs[m_name]
                mixin_order.append(m_name)
    for field_name, ann, spec in iter_own_field_specs(cls_dict, own_anns, all_hints):
        mixin_specs[field_name] = (ann, spec)
        if field_name not in mixin_order:
            mixin_order.append(field_name)
    return mixin_specs, tuple(mixin_order)


def seed_inherited_columns[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    mro: tuple[type[object], ...],
    table_base: type[object],
    columns: dict[str, ColBase],
    order: list[str],
    own_anns: Mapping[str, TypeFormLike],
    sti_root: type[object] | None,
) -> None:
    if sti_root is None:
        apply_abstract_mixins(cls, mro, table_base, columns, order, own_anns)
        return
    root_order: tuple[str, ...] = getattr(sti_root, "__pg_column_order__", ())
    root_cols: Mapping[str, ColBase] = getattr(sti_root, "__pg_columns__", {})
    for col_name in root_order:
        if col_name in sti_root.__dict__:
            columns[col_name] = root_cols[col_name]
            order.append(col_name)


def validate_table_subclass_kwargs(
    cls_name: str, cls_module: str, resolved_schema: str | None, kwargs: Mapping[str, object]
) -> None:
    if "name" in kwargs:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` table overrides are forbidden; "
            "table names are derived strictly from the class name in snake_case."
        )
    if any(k in kwargs for k in ("enum", "code_fn", "codes")):
        raise SchemaLintError(
            f"{cls_name}: `enum=`, `code_fn=`, and `codes=` are only valid on "
            "pg.TypeTable subclasses."
        )
    validate_reserved_schema(cls_name, resolved_schema, module=cls_module)
