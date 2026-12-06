from collections.abc import Callable, Mapping
from dataclasses import replace
from enum import Enum

from pgdorm.enums import OnCommit, OnDelete
from pgdorm.model._auto_ident import auto_ck_ident, auto_ix_ident
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    CtiSubtypeInfo,
    DiscriminatedRootInfo,
    InheritanceInfo,
    StiVariantInfo,
    fixed_variant,
)
from pgdorm.model._defaults import ForeignKeySpec, _FieldSpec
from pgdorm.model._expr import Expr
from pgdorm.model._inheritance import build_inheritance_checks, init_cti_subclass
from pgdorm.model._ir_specs import (
    ResolvedCheck,
    ResolvedIndex,
    TableIrSpec,
    TriggerSpec,
    build_table_ir_spec,
)
from pgdorm.model._meta import iter_own_field_specs
from pgdorm.model._rules import (
    InheritanceTableCls,
    camel_to_snake,
    format_sql_literal,
    resolve_discriminator_pg_type,
    validate_fk_column_name,
    validate_identifier,
    validate_required_schema,
    validate_table_naming,
    validate_type_table_fk,
    validate_unique_nulls,
    validate_variant_member,
)
from pgdorm.model._types import (
    UNSET,
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    UnsetType,
    resolve_pg_type,
)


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
    """Scope a variant's CHECKs and UNIQUEs to its own rows of the shared single table.

    Sibling variants live in the same physical table, so an unscoped rule would also bind their
    rows: checks become `disc <> v OR (...)` and uniques partial unique indexes `WHERE disc = v`.
    """
    disc, lit = _variant_literal(sti_root, info)
    table = sti_root.__pg_table__
    checks = []
    for ck in variant_cls.__pg_resolved_checks__:
        expr_sql = f"{disc} <> {lit} OR ({ck.expr_sql})"
        checks.append(
            ResolvedCheck(
                name=auto_ck_ident(table, expr_sql), expr_sql=expr_sql, enforced=ck.enforced
            )
        )

    where_sql = f"{disc} = {lit}"
    unique_sets: list[tuple[tuple[str, ...], bool]] = [
        (uq.columns, uq.nulls_not_distinct) for uq in variant_cls.__pg_resolved_uniques__
    ]
    own_cols = sti_root.__pg_variant_own_cols__.get(info.variant, ())
    unique_sets.extend(
        ((c,), variant_cls.__pg_columns__[c].nulls_not_distinct)
        for c in own_cols
        if variant_cls.__pg_columns__[c].unique
    )
    indexes = [
        ResolvedIndex(
            name=auto_ix_ident(table, cols, unique=True, where_sql=where_sql),
            columns=cols,
            unique=True,
            nulls_not_distinct=nnd,
            where_sql=where_sql,
        )
        for cols, nnd in unique_sets
    ]
    return checks, indexes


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


def apply_abstract_mixins(
    cls: TableRef,
    mro: tuple[type[object], ...],
    table_base: type[object],
    columns: dict[str, ColBase],
    order: list[str],
    own_anns: Mapping[str, TypeFormLike],
) -> None:
    for base in reversed(mro[1:]):
        if issubclass(base, table_base) and getattr(base, "__pg_abstract__", False):
            mixin_order: tuple[str, ...] = getattr(base, "__pg_mixin_order__", ())
            mixin_specs: Mapping[str, tuple[TypeFormLike, _FieldSpec]] = getattr(
                base, "__pg_mixin_specs__", {}
            )
            for m_name in mixin_order:
                if m_name in columns or m_name in own_anns:
                    continue
                m_ann, m_spec = mixin_specs[m_name]
                desc: ColBase = Col.from_resolved(
                    name=m_name,
                    resolved=resolve_pg_type(m_ann, col_origin=Col),
                    owner=cls,
                    spec=m_spec,
                )
                setattr(cls, m_name, desc)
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
    for base in reversed(mro[1:]):
        if issubclass(base, table_base) and getattr(base, "__pg_abstract__", False):
            base_order: tuple[str, ...] = getattr(base, "__pg_mixin_order__", ())
            base_specs: Mapping[str, tuple[TypeFormLike, _FieldSpec]] = getattr(
                base, "__pg_mixin_specs__", {}
            )
            for m_name in base_order:
                if m_name not in mixin_specs:
                    mixin_specs[m_name] = base_specs[m_name]
                    mixin_order.append(m_name)
    for field_name, ann, spec in iter_own_field_specs(cls_dict, own_anns, all_hints):
        mixin_specs[field_name] = (ann, spec)
        if field_name not in mixin_order:
            mixin_order.append(field_name)
    return mixin_specs, tuple(mixin_order)


def build_joined_subtype_info[T](
    cls: InheritanceTableCls,
    mro: tuple[type[object], ...],
    table_base: type[T],
    all_hints: dict[str, TypeFormLike],
    own_anns: dict[str, TypeFormLike],
    *,
    schema: str | None,
    variant: Enum | PgValue | None,
) -> tuple[CtiSubtypeInfo[type[T]], type[T], Enum | None]:
    cti_parent = find_concrete_parent(mro, table_base)
    if cti_parent is None:
        raise SchemaLintError(f"{cls.__name__}(joined=True) must subclass a concrete Table")
    pk_name, disjoint_spec, cti_variant = init_cti_subclass(
        cls,
        parent=cti_parent,  # ty: ignore[invalid-argument-type]
        all_hints=all_hints,
        own_anns=own_anns,
        schema=schema,
        variant=variant,
    )
    info = CtiSubtypeInfo(parent=cti_parent, pk_name=pk_name, disjoint=disjoint_spec)
    return info, cti_parent, cti_variant


def seed_inherited_columns(
    cls: TableRef,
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


def format_table_repr(
    inst: object, columns: Mapping[str, ColBase], column_order: tuple[str, ...]
) -> str:
    fields = ", ".join(
        f"{n}='<redacted>'" if columns[n].secret else f"{n}={getattr(inst, columns[n].slot_name)!r}"
        for n in column_order
    )
    return f"{type(inst).__name__}({fields})"


def equal_table_instances(
    left: object,
    right: object,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
) -> bool:
    return all(
        getattr(left, columns[n].slot_name) == getattr(right, columns[n].slot_name)
        for n in column_order
    )


def find_sti_root_in_mro[T](
    cls_name: str,
    mro: tuple[type[object], ...],
    table_base: type[T],
    variant: Enum | PgValue,
) -> tuple[type[T], DiscriminatedRootInfo]:
    for base in mro[1:]:
        if (
            issubclass(base, table_base)
            and base is not table_base
            and not getattr(base, "__pg_abstract__", False)
        ):
            inh: object = getattr(base, "__pg_inheritance__", None)
            root: type[T] = inh.root if isinstance(inh, StiVariantInfo) else base
            root_inh: object = getattr(root, "__pg_inheritance__", None)
            if isinstance(root_inh, DiscriminatedRootInfo):
                return root, root_inh
    raise SchemaLintError(
        f"{cls_name}(variant={variant!r}) must inherit from a Table "
        "declaring a TypeTable-backed `pg.discriminator(...)` column"
    )


def collect_table_triggers(cls: type[object], table_base: type[object]) -> tuple[TriggerSpec, ...]:
    collected: list[TriggerSpec] = []
    for base in reversed(cls.__mro__):
        if base is table_base or base is object:
            continue
        if "__triggers__" in base.__dict__:
            collected.extend(base.__triggers__())  # ty: ignore[missing-attribute]
    for tr in collected:
        tr.validate_for_table(cls)
    return tuple(collected)


def init_table_instance[T](
    inst: object,
    cls_name: str,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
    inheritance: InheritanceInfo[T],
    kwargs: dict[str, PgValue | UnsetType],
) -> None:
    unknown = [k for k in kwargs if k not in columns]
    if unknown:
        bad = ", ".join(repr(k) for k in sorted(unknown))
        raise TypeError(f"{cls_name}() got unexpected keyword argument(s): {bad}")
    fv = fixed_variant(inheritance)
    if fv is not None and fv[0] not in kwargs:
        kwargs[fv[0]] = fv[1]
    omitted_mask = 0
    for idx, name in enumerate(column_order):
        c = columns[name]
        if name in kwargs and kwargs[name] is not UNSET:
            if c.generated is not None:
                raise ValueError(f"Cannot manually assign generated column {name!r}")
            object.__setattr__(inst, c.slot_name, kwargs[name])
        elif c.default_factory is not None:
            object.__setattr__(inst, c.slot_name, c.default_factory())
        elif c.default is not UNSET:
            object.__setattr__(inst, c.slot_name, c.default)
        elif c.identity or c.default_sql is not None or c.generated is not None or c.server_managed:
            object.__setattr__(inst, c.slot_name, None)
            omitted_mask |= 1 << idx
        else:
            raise TypeError(f"{cls_name}() missing required argument: {name!r}")
    object.__setattr__(inst, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(inst, "_pg_xmin", None)


def build_table_ir_spec_checked[T](
    cls: InheritanceTableCls,
    *,
    is_abstract: bool,
    is_read_only: bool,
    inheritance: InheritanceInfo[T],
) -> TableIrSpec:
    if is_abstract:
        raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
    if is_read_only:
        msg = f"Cannot emit DDL for read_only=True table {cls.__name__!r} ({cls.__pg_table__!r})"
        raise SchemaLintError(msg)
    disc_col = (
        inheritance.discriminator_col
        if isinstance(inheritance, DiscriminatedRootInfo)
        else (
            inheritance.disjoint.discriminator_col
            if isinstance(inheritance, CtiSubtypeInfo) and inheritance.disjoint
            else None
        )
    )
    return build_table_ir_spec(cls, disc_col, build_inheritance_checks(cls))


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
    if resolved_schema == "_pgdorm" and cls_module != "pgdorm.migrate._exec._schema":
        raise SchemaLintError(f"{cls_name}: schema '_pgdorm' is reserved for pgdorm.")
