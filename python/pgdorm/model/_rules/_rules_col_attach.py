"""Column resolution, auto TypeTable FK attachment, discriminator checks, and descriptor wiring."""

from collections.abc import Mapping
from dataclasses import replace
from enum import Enum

from pgdorm.enums import OnDelete
from pgdorm.model._expr import (
    DiscriminatorSpec,
    ForeignKeySpec,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    _FieldSpec,
    resolve_jsonb_type,
    resolve_pg_type,
    validate_identifier,
)
from pgdorm.model._fields import Col, ColBase, DiscriminatedRootInfo
from pgdorm.model._rules._rules_columns import (
    InheritanceTableCls,
    enforces_fk_names,
    require_type_table_enum,
    validate_closed_world_fk,
    validate_fk_column_name,
    validate_fk_pg_type,
    validate_logical_fk_column_name,
    validate_unique_nulls,
)


def validate_type_table_fk(
    cls_name: str,
    field_name: str,
    resolved: ResolvedColType,
    ref_table_cls: TableRef,
    ref_column: str,
) -> tuple[str, type[Enum]]:
    """Enforce `<type_table>_id` or `<role>_<type_table>_id` naming and `Col[<Enum>]` typing."""
    validate_fk_column_name(cls_name, field_name, ref_table_cls.__pg_table__, ref_column)
    expected_enum = require_type_table_enum(cls_name, field_name, resolved.enum_type, ref_table_cls)
    pk_cols: Mapping[str, ColBase] = getattr(ref_table_cls, "__pg_columns__", {})
    ref_pg_ty = pk_cols[ref_column].pg_type
    if resolved.explicit_int_width:
        validate_fk_pg_type(
            cls_name,
            field_name,
            resolved.pg_type,
            ref_table_cls.__pg_table__,
            ref_column,
            ref_pg_ty,
        )
    return ref_pg_ty, expected_enum


def resolve_discriminator_pg_type(
    cls_name: str,
    field_name: str,
    resolved: ResolvedColType,
    disc_spec: DiscriminatorSpec,
) -> tuple[str, type[Enum]]:
    if resolved.nullable:
        raise SchemaLintError(f"Discriminator column {cls_name}.{field_name} cannot be nullable.")
    if resolved.pg_type == "text" or resolved.pg_type.startswith("varchar"):
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} cannot be a string type; "
            f"annotate with Col[{disc_spec.enum_type.__name__}]."
        )
    if field_name != disc_spec.ref_column:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} targeting TypeTable "
            f"{disc_spec.type_table.__name__!r} must be named {disc_spec.ref_column!r}."
        )
    if resolved.enum_type is not disc_spec.enum_type:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} must be annotated with "
            f"Col[{disc_spec.enum_type.__name__}] (from {disc_spec.type_table.__name__})."
        )
    return disc_spec.pg_type, disc_spec.enum_type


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
        or spec.logical_fk is not None
        or spec.discriminator is not None
        or spec.generated is not None
        or spec.primary_key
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


def _maybe_default_pk_identity[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    pg_ty: str,
    spec: _FieldSpec,
) -> _FieldSpec:
    if (
        spec.primary_key
        and not spec.partition_key
        and not spec.identity
        and cls.__pg_temp_mode__ is None
        and not cls.__pg_read_only__
        and not cls.__pg_is_type_table__
        and pg_ty == "int8"
        and field_name == f"{cls.__pg_table__}_id"
    ):
        return replace(spec, identity=True)
    return spec


def _validate_col_special_roles(
    cls_name: str, field_name: str, pg_ty: str, *, nullable: bool, spec: _FieldSpec
) -> None:
    if spec.stamp is not None and (pg_ty != "timestamptz" or nullable):
        raise SchemaLintError(
            f"{cls_name}.{field_name}: pg.{spec.stamp}_at() requires `Col[datetime]` "
            f"(timestamptz NOT NULL), got {pg_ty!r}{' NULL' if nullable else ''}."
        )
    if spec.is_public_id and (pg_ty != "uuid" or nullable):
        raise SchemaLintError(
            f"{cls_name}.{field_name}: pg.public_id() requires `Col[UUID]` "
            f"(uuid NOT NULL), got {pg_ty!r}{' NULL' if nullable else ''}."
        )


def _validate_col_fk_naming[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    resolved: ResolvedColType,
    spec: _FieldSpec,
) -> tuple[str, type[Enum] | None]:
    pg_ty, enum_ty = resolved.pg_type, resolved.enum_type
    if spec.fk is not None:
        validate_closed_world_fk(
            cls, field_name, spec.fk.ref_table, ref_read_only=spec.fk.ref_read_only
        )
        if spec.fk.ref_type_table is not None:
            pg_ty, enum_ty = validate_type_table_fk(
                cls.__name__, field_name, resolved, spec.fk.ref_type_table, spec.fk.ref_column
            )
        elif enforces_fk_names(cls):
            validate_fk_column_name(cls.__name__, field_name, spec.fk.ref_table, spec.fk.ref_column)
    elif spec.logical_fk is not None and enforces_fk_names(cls):
        validate_logical_fk_column_name(
            cls.__name__, field_name, spec.logical_fk.ref_table, spec.logical_fk.ref_column
        )
    return pg_ty, enum_ty


def _validate_attached_fk_pg_type(
    cls_name: str, field_name: str, descriptor: ColBase, spec: _FieldSpec
) -> None:
    if spec.fk is not None:
        validate_fk_pg_type(
            cls_name,
            field_name,
            descriptor.pg_type,
            spec.fk.ref_table,
            spec.fk.ref_column,
            spec.fk.ref_pg_type,
        )
    elif spec.logical_fk is not None:
        validate_fk_pg_type(
            cls_name,
            field_name,
            descriptor.pg_type,
            spec.logical_fk.ref_table,
            spec.logical_fk.ref_column,
            spec.logical_fk.ref_pg_type,
        )


def build_and_attach_col[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    ann: TypeFormLike,
    raw_spec: _FieldSpec,
) -> tuple[ColBase, _FieldSpec]:
    """Single-source column resolution, linting, auto TypeTable FK, and descriptor attachment."""
    resolved = (
        resolve_jsonb_type(ann, col_origin=Col)
        if raw_spec.is_jsonb
        else resolve_pg_type(ann, col_origin=Col)
    )
    spec = _maybe_auto_type_table_fk(cls, resolved, raw_spec)
    pg_ty, enum_ty, py_ty = resolved.pg_type, resolved.enum_type, resolved.py_type
    spec = _maybe_default_pk_identity(cls, field_name, pg_ty, spec)
    if spec.discriminator is not None:
        if isinstance(cls.__pg_inheritance__, DiscriminatedRootInfo):
            raise SchemaLintError(
                f"{cls.__name__}: table cannot declare more than one pg.discriminator() column."
            )
        pg_ty, enum_ty = resolve_discriminator_pg_type(
            cls.__name__, field_name, resolved, spec.discriminator
        )
        py_ty = enum_ty
        cls.__pg_inheritance__ = DiscriminatedRootInfo(
            discriminator_col=field_name, discriminator_spec=spec.discriminator
        )
    else:
        pg_ty, enum_ty = _validate_col_fk_naming(cls, field_name, resolved, spec)
    _validate_col_special_roles(
        cls.__name__, field_name, pg_ty, nullable=resolved.nullable, spec=spec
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
    eff_resolved = replace(resolved, pg_type=pg_ty, py_type=py_ty, enum_type=enum_ty)
    descriptor: ColBase = Col.from_resolved(
        name=field_name,
        resolved=eff_resolved,
        owner=cls,
        spec=spec,
    )
    _validate_attached_fk_pg_type(cls.__name__, field_name, descriptor, spec)
    setattr(cls, field_name, descriptor)
    return descriptor, spec
