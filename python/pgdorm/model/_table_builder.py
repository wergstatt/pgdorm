from collections.abc import Callable, Mapping
from dataclasses import replace
from enum import Enum

from pgdorm.enums import OnCommit, OnDelete
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    DiscriminatedRootInfo,
    ForeignKeySpec,
    StiVariantInfo,
    _FieldSpec,
)
from pgdorm.model._expr import Expr
from pgdorm.model._meta import iter_own_field_specs
from pgdorm.model._rules import (
    InheritanceTableCls,
    camel_to_snake,
    resolve_discriminator_pg_type,
    validate_fk_column_name,
    validate_identifier,
    validate_required_schema,
    validate_table_naming,
    validate_type_table_fk,
    validate_unique_nulls,
    validate_variant_member,
)
from pgdorm.model._sti_scope import scoped_variant_constraints
from pgdorm.model._types import (
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    resolve_pg_type,
)

type TableFilter = Callable[[TableRef], Expr[bool] | None]


def _bind_default_filter(fn: Callable[..., object]) -> TableFilter:
    def _call(target: TableRef) -> Expr[bool] | None:
        res = fn(target)
        if res is not None and not isinstance(res, Expr):
            raise SchemaLintError(
                f"{target.__name__}: __default_filter__ must return pg.Expr[bool] | None, "
                f"got {type(res).__name__}"
            )
        return res

    return _call


def find_abstract_schema(mro: tuple[type, ...], table_base: type) -> str | None:
    for base in mro[1:]:
        if issubclass(base, table_base) and getattr(base, "__pg_abstract__", False):
            schema: str | None = getattr(base, "__pg_schema__", None)
            if schema is not None:
                return schema
    return None


def find_concrete_parent[T](mro: tuple[type, ...], table_base: type[T]) -> type[T] | None:
    for base in mro[1:]:
        if (
            issubclass(base, table_base)
            and base is not table_base
            and not getattr(base, "__pg_abstract__", False)
        ):
            return base
    return None


def collect_default_filters(
    cls_name: str,
    mro: tuple[type, ...],
    table_base: type,
) -> tuple[TableFilter, ...]:
    collected: list[TableFilter] = []
    for base in reversed(mro):
        if not issubclass(base, table_base) or base is table_base:
            continue
        if "__default_filter__" not in base.__dict__:
            continue
        raw = base.__dict__["__default_filter__"]
        if not isinstance(raw, classmethod):
            raise SchemaLintError(
                f"{cls_name}: `__default_filter__` must be a "
                "`@classmethod def __default_filter__(cls) -> pg.Expr[bool]`."
            )
        collected.append(_bind_default_filter(raw.__func__))
    return tuple(collected)


def configure_sti_or_physical_identity[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    sti_found: tuple[InheritanceTableCls[TableClsT], DiscriminatedRootInfo] | None,
    variant: Enum | PgValue | None,
    schema: str | None,
    temp: bool,
    on_commit: OnCommit,
    is_type_table: bool,
    read_only: bool,
) -> Enum | None:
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
        cls.__pg_schema__ = sti_root.__pg_schema__
        cls.__pg_table__ = sti_root.__pg_table__
        cls.__pg_temp_mode__ = sti_root.__pg_temp_mode__
        return validated_variant

    if not temp:
        validate_required_schema(cls.__name__, schema)
    cls.__pg_schema__ = schema
    cls.__pg_table__ = camel_to_snake(cls.__name__)
    cls.__pg_temp_mode__ = on_commit if temp else None
    validate_table_naming(
        cls.__name__,
        cls.__pg_table__,
        is_type_table=is_type_table,
        temp_mode=cls.__pg_temp_mode__,
        read_only=read_only,
    )
    return None


def _propagate_sti_variant_column[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    sti_root: InheritanceTableCls[TableClsT],
    field_name: str,
    resolved: ResolvedColType,
    spec: _FieldSpec,
    pg_ty: str,
    py_ty: TypeFormLike | None,
    enum_ty: type[Enum] | None,
) -> None:
    existing = sti_root.__pg_columns__.get(field_name)
    if existing is None:
        # Uniqueness is scoped to the declaring variant's rows (see `_sti_scope`), never root-wide.
        root_spec = _FieldSpec(
            default=None,
            index=spec.index,
            fk=spec.fk,
            self_fk=spec.self_fk,
        )
        root_desc: ColBase = Col.from_resolved(
            name=field_name,
            resolved=resolved,
            owner=sti_root,
            spec=root_spec,
            pg_type=pg_ty,
            nullable=True,
            py_type=py_ty,
            enum_type=enum_ty,
        )
        sti_root.__pg_columns__[field_name] = root_desc
        sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)
        sti_root.__pg_own_columns__ = sti_root.__pg_column_order__
        return
    existing_sig = (
        existing.pg_type,
        existing.max_length,
        existing.numeric_precision,
        existing.numeric_scale,
        existing.enum_type,
    )
    new_sig = (
        pg_ty,
        resolved.max_length,
        resolved.numeric_precision,
        resolved.numeric_scale,
        enum_ty,
    )
    if existing_sig != new_sig:
        raise SchemaLintError(
            f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
            f"conflicting type {pg_ty!r} (existing on {sti_root.__name__!r}: "
            f"{existing.pg_type!r})"
        )
    if spec.fk is not None:
        if existing.fk is None:
            existing.fk = spec.fk
        elif (existing.fk.ref_schema, existing.fk.ref_table, existing.fk.ref_column) != (
            spec.fk.ref_schema,
            spec.fk.ref_table,
            spec.fk.ref_column,
        ):
            raise SchemaLintError(
                f"STI variant {cls.__name__!r} redeclares column {field_name!r} with "
                f"conflicting foreign key target {spec.fk.ref_table}.{spec.fk.ref_column} "
                f"(existing on {sti_root.__name__!r}: "
                f"{existing.fk.ref_table}.{existing.fk.ref_column})"
            )


def propagate_sti_variant_constraints[TableClsT: TableRef](
    sti_root: InheritanceTableCls[TableClsT],
    variant_cls: InheritanceTableCls[TableClsT],
) -> None:
    """Merge a variant's FKs, indexes, CHECKs, and UNIQUEs onto its physical root table."""
    existing_fks = {fk.name: fk for fk in sti_root.__pg_resolved_fks__}
    merged_fks = list(sti_root.__pg_resolved_fks__)
    for fk in variant_cls.__pg_resolved_fks__:
        if fk.name not in existing_fks:
            existing_fks[fk.name] = fk
            merged_fks.append(fk)
    sti_root.__pg_resolved_fks__ = tuple(merged_fks)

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


def _maybe_auto_type_table_fk[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    resolved: ResolvedColType,
    spec: _FieldSpec,
) -> _FieldSpec:
    if (
        cls.__pg_temp_mode__ is not None
        or cls.__pg_read_only__
        or spec.fk is not None
        or spec.self_fk is not None
        or spec.discriminator is not None
        or spec.primary_key
        or resolved.enum_type is None
        or not getattr(resolved.enum_type, "__pg_is_type_table__", False)
    ):
        return spec
    # typing-boundary: TypeTable subclasses satisfy TableRef at runtime
    auto_tt: TableRef = resolved.enum_type  # ty: ignore[invalid-assignment]
    return replace(
        spec,
        fk=ForeignKeySpec(
            ref_table=auto_tt.__pg_table__,
            ref_column=f"{auto_tt.__pg_table__}_id",
            ref_schema=auto_tt.__pg_schema__,
            on_delete=OnDelete.RESTRICT,
            ref_type_table=auto_tt,
        ),
    )


def _resolve_and_validate_col[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    resolved: ResolvedColType,
    spec: _FieldSpec,
) -> tuple[str, type[Enum] | None, TypeFormLike | None]:
    pg_ty, enum_ty, py_ty = resolved.pg_type, resolved.enum_type, resolved.py_type
    if spec.discriminator is not None:
        pg_ty, enum_ty = resolve_discriminator_pg_type(
            cls.__name__, field_name, resolved, spec.discriminator
        )
        py_ty = enum_ty
        cls.__pg_inheritance__ = DiscriminatedRootInfo(
            discriminator_col=field_name, discriminator_spec=spec.discriminator
        )
    elif spec.fk is not None and spec.fk.ref_type_table is not None:
        pg_ty, enum_ty = validate_type_table_fk(
            cls.__name__, field_name, resolved, spec.fk.ref_type_table, spec.fk.ref_column
        )
    elif spec.fk is not None and not cls.__pg_read_only__ and cls.__pg_temp_mode__ is None:
        validate_fk_column_name(cls.__name__, field_name, spec.fk.ref_table, spec.fk.ref_column)
    if spec.stamp is not None and (pg_ty != "timestamptz" or resolved.nullable):
        raise SchemaLintError(
            f"{cls.__name__}.{field_name}: pg.{spec.stamp}_at() requires `Col[datetime]` "
            f"(timestamptz NOT NULL), got {pg_ty!r}{' NULL' if resolved.nullable else ''}."
        )
    if not cls.__pg_read_only__:
        validate_identifier("Column", f"{cls.__name__}.{field_name}", field_name)
        validate_unique_nulls(
            cls.__name__,
            field_name,
            unique=spec.unique,
            nullable=resolved.nullable,
            nulls=spec.nulls,
        )
    return pg_ty, enum_ty, py_ty


def collect_table_own_columns[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    own_anns: Mapping[str, TypeFormLike],
    all_hints: Mapping[str, TypeFormLike],
    columns: dict[str, ColBase],
    order: list[str],
    sti_root: InheritanceTableCls[TableClsT] | None,
) -> tuple[list[str], list[str]]:
    own_variant_cols: list[str] = []
    own_variant_required_cols: list[str] = []
    for field_name, ann, raw_spec in iter_own_field_specs(cls.__dict__, own_anns, all_hints):
        resolved = resolve_pg_type(ann, col_origin=Col)
        spec = _maybe_auto_type_table_fk(cls, resolved, raw_spec)
        pg_ty, enum_ty, py_ty = _resolve_and_validate_col(cls, field_name, resolved, spec)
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
            _propagate_sti_variant_column(
                cls, sti_root, field_name, resolved, spec, pg_ty, py_ty, enum_ty
            )
    return own_variant_cols, own_variant_required_cols


def validate_default_filters(cls: TableRef, filters: tuple[TableFilter, ...]) -> None:
    for fn in filters:
        fn(cls)
