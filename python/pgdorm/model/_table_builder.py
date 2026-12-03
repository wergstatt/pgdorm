from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import Any

from pgdorm.enums import OnCommit
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    DiscriminatedRootInfo,
    _FieldSpec,
)
from pgdorm.model._expr import Expr
from pgdorm.model._meta import iter_own_field_specs
from pgdorm.model._rules import (
    InheritanceTableCls,
    camel_to_snake,
    resolve_discriminator_pg_type,
    resolve_type_table_seeds,
    validate_table_naming,
    validate_type_table_pk,
    validate_variant_member,
)
from pgdorm.model._types import (
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    resolve_pg_type,
)

# typing-boundary: class-header default_filter lambda receives cls before the Table class exists
type TableFilter = Callable[[Any], Expr[bool]]


def collect_default_filters(
    cls_name: str,
    mro_bases: tuple[type, ...],
    table_base: type,
    default_filter: TableFilter | Sequence[TableFilter] | None,
) -> tuple[TableFilter, ...]:
    inherited: list[TableFilter] = list(
        dict.fromkeys(
            fn
            for base in reversed(mro_bases)
            if issubclass(base, table_base) and base is not table_base
            for fn in getattr(base, "__pg_filters__", ())
        )
    )
    if default_filter is not None:
        extras: tuple[TableFilter, ...] = (
            tuple(default_filter) if isinstance(default_filter, Sequence) else (default_filter,)
        )
        for fn in extras:
            if not callable(fn):
                raise SchemaLintError(
                    f"{cls_name}: default_filter must be a callable returning pg.Expr"
                )
            if fn not in inherited:
                inherited.append(fn)
    return tuple(inherited)


def configure_type_table[TableClsT: TableRef, E: Enum](
    cls: InheritanceTableCls[TableClsT],
    *,
    is_type_table: bool,
    enum: type[E] | None,
    code_fn: Callable[[E], str] | None,
    codes: Mapping[E, str] | None,
) -> None:
    if not is_type_table:
        if enum is not None or code_fn is not None or codes is not None:
            raise SchemaLintError(
                f"{cls.__name__}: `enum=`, `code_fn=`, and `codes=` are only valid on "
                "pg.TypeTable subclasses."
            )
        return
    if enum is None:
        raise SchemaLintError(
            f"TypeTable {cls.__name__!r} must specify `enum=<IntEnum|UUID Enum>`."
        )
    cls.__pg_is_type_table__ = True
    cls.__pg_type_enum__ = enum
    cls.__pg_type_seeds__ = resolve_type_table_seeds(
        cls.__name__, enum, code_fn=code_fn, codes=codes
    )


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
    strict_pk: bool,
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
    return None


def _propagate_sti_variant_column[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    sti_root: InheritanceTableCls[TableClsT],
    field_name: str,
    resolved: ResolvedColType,
    pg_ty: str,
    py_ty: TypeFormLike | None,
    enum_ty: type[Enum] | None,
) -> None:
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


def collect_table_own_columns[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    *,
    own_anns: Mapping[str, TypeFormLike],
    all_hints: Mapping[str, TypeFormLike],
    columns: dict[str, ColBase],
    order: list[str],
    spec_id_to_name: dict[int, str],
    sti_root: InheritanceTableCls[TableClsT] | None,
) -> tuple[list[str], list[str]]:
    own_variant_cols: list[str] = []
    own_variant_required_cols: list[str] = []
    for field_name, ann, spec in iter_own_field_specs(
        cls.__dict__, own_anns, all_hints, spec_id_to_name
    ):
        resolved = resolve_pg_type(ann, col_origin=Col)
        pg_ty, enum_ty, py_ty = resolved.pg_type, resolved.enum_type, resolved.py_type
        if spec.discriminator is not None:
            pg_ty, enum_ty = resolve_discriminator_pg_type(
                cls.__name__, field_name, resolved, spec.discriminator
            )
            py_ty = enum_ty
            cls.__pg_inheritance__ = DiscriminatedRootInfo(
                discriminator_col=field_name, discriminator_spec=spec.discriminator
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
            _propagate_sti_variant_column(
                cls, sti_root, field_name, resolved, pg_ty, py_ty, enum_ty
            )
    return own_variant_cols, own_variant_required_cols


def validate_type_table_columns(
    cls_name: str,
    table_name: str,
    columns: dict[str, ColBase],
    enum: type[Enum],
) -> None:
    validate_type_table_pk(cls_name, table_name, columns[f"{table_name}_id"], enum)
    code_col = columns.get("code")
    if code_col is None or not code_col.unique or code_col.pg_type != "text":
        raise SchemaLintError(f"TypeTable {cls_name!r} must keep a unique TEXT `code` column.")


def validate_default_filters(
    cls: TableRef, filters: tuple[TableFilter, ...], cls_name: str
) -> None:
    for fn in filters:
        sample = fn(cls)
        if not isinstance(sample, Expr):
            raise SchemaLintError(
                f"{cls_name}: default_filter must return a pg.Expr, got {type(sample).__name__}"
            )
