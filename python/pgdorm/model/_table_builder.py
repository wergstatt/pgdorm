from collections.abc import Callable, Mapping
from enum import Enum

from pgdorm.enums import OnCommit
from pgdorm.model._auto_ident import auto_ck_ident, auto_ix_ident
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    Check,
    DiscriminatedRootInfo,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Index,
    InheritanceInfo,
    Policy,
    StiVariantInfo,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
    fixed_variant,
)
from pgdorm.model._defaults import _FieldSpec
from pgdorm.model._expr import Expr, coerce_bool_predicate
from pgdorm.model._inheritance import build_inheritance_checks
from pgdorm.model._ir_specs import (
    PartitionBy,
    ResolvedCheck,
    ResolvedIndex,
    TableIrSpec,
    build_table_ir_spec,
)
from pgdorm.model._jsonb_dc import _DataclassJsonbAdapter
from pgdorm.model._meta import iter_own_field_specs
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
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    UnsetType,
    _JsonbTypeAdapter,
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


type TableFilter = Callable[[TableRef], Expr[bool] | None]


def _bind_default_filter(fn: Callable[..., object]) -> TableFilter:
    def _call(target: TableRef) -> Expr[bool] | None:
        res = fn(target)
        if res is None:
            return None
        try:
            # typing-boundary: runtime validation of user-defined __default_filter__ return value
            return coerce_bool_predicate(res, context=f"{target.__name__}.__default_filter__")  # ty: ignore[invalid-argument-type]
        except TypeError as exc:
            raise SchemaLintError(
                f"{target.__name__}: __default_filter__ must return "
                f"pg.Expr[bool] | pg.Col[bool] | None, got {type(res).__name__}"
            ) from exc

    return _call


def _iter_table_bases(
    mro: tuple[type[object], ...],
    table_base: type[object],
    *,
    abstract: bool,
    reverse: bool = False,
) -> list[type[object]]:
    seq = reversed(mro[1:]) if reverse else mro[1:]
    return [
        b
        for b in seq
        if issubclass(b, table_base)
        and b is not table_base
        and bool(getattr(b, "__pg_abstract__", False)) is abstract
    ]


def find_abstract_schema(mro: tuple[type, ...], table_base: type) -> str | None:
    return next(
        (
            sch
            for b in _iter_table_bases(mro, table_base, abstract=True)
            if (sch := getattr(b, "__pg_schema__", None)) is not None
        ),
        None,
    )


def extract_rls_kwargs(cls_name: str, kwargs: dict[str, object]) -> tuple[bool | None, bool | None]:
    raw_rls = kwargs.pop("rls", None)
    raw_force = kwargs.pop("force_rls", None)
    if raw_rls is not None and not isinstance(raw_rls, bool):
        raise TypeError(f"{cls_name}: `rls=` must be a bool, got {type(raw_rls).__name__}.")
    if raw_force is not None and not isinstance(raw_force, bool):
        raise TypeError(f"{cls_name}: `force_rls=` must be a bool, got {type(raw_force).__name__}.")
    return raw_rls, raw_force


def _find_abstract_rls(mro: tuple[type, ...], table_base: type) -> tuple[bool, bool]:
    for b in _iter_table_bases(mro, table_base, abstract=True):
        if getattr(b, "__pg_rls_enabled__", False):
            return True, bool(getattr(b, "__pg_rls_forced__", True))
    return False, False


def configure_abstract_rls[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    mro: tuple[type, ...],
    table_base: type,
    *,
    rls: bool | None,
    force_rls: bool | None,
) -> None:
    inherited_enabled, inherited_forced = _find_abstract_rls(mro, table_base)
    enabled = rls if rls is not None else inherited_enabled
    if not enabled:
        if force_rls is True:
            raise SchemaLintError(
                f"{cls.__name__}: `force_rls=True` requires `rls=True` (or at least one pg.Policy)."
            )
        cls.__pg_rls_enabled__, cls.__pg_rls_forced__ = False, False
        return
    cls.__pg_rls_enabled__ = True
    cls.__pg_rls_forced__ = (
        force_rls
        if force_rls is not None
        else (inherited_forced if rls is None and inherited_enabled else True)
    )


def _reject_unsupported_rls_target(
    cls_name: str,
    *,
    wants_rls: bool,
    sti_root: type[object] | None,
    read_only: bool,
    is_temp: bool,
) -> bool:
    """Return True when the table is an STI/read_only/temp target (raising if RLS requested)."""
    if sti_root is not None:
        if wants_rls:
            raise SchemaLintError(
                f"STI variant {cls_name!r} cannot enable RLS or declare pg.Policy; "
                f"declare RLS policies on STI root {sti_root.__name__!r}."
            )
        return True
    if read_only or is_temp:
        if wants_rls:
            kind = "read_only=True" if read_only else "temp=True"
            raise SchemaLintError(
                f"{cls_name}: {kind} tables cannot enable RLS or declare pg.Policy."
            )
        return True
    return False


def configure_table_rls[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    mro: tuple[type, ...],
    table_base: type,
    *,
    rls: bool | None,
    force_rls: bool | None,
    sti_root: type[object] | None,
    read_only: bool,
) -> None:
    has_policies = bool(cls.__pg_resolved_policies__)
    wants_rls = has_policies or rls is True or force_rls is True
    if _reject_unsupported_rls_target(
        cls.__name__,
        wants_rls=wants_rls,
        sti_root=sti_root,
        read_only=read_only,
        is_temp=cls.__pg_temp_mode__ is not None,
    ):
        return
    if has_policies and rls is False:
        raise SchemaLintError(
            f"{cls.__name__}: cannot set `rls=False` on a table declaring pg.Policy(...)."
        )
    inherited_enabled, _ = _find_abstract_rls(mro, table_base)
    configure_abstract_rls(
        cls,
        mro,
        table_base,
        rls=True if has_policies and not inherited_enabled else rls,
        force_rls=force_rls,
    )
    if cls.__pg_rls_enabled__ and not has_policies:
        raise SchemaLintError(
            f"{cls.__name__}: RLS is enabled (`rls=True`/`force_rls=True`) but resolved 0 "
            "pg.Policy entries; declare at least one pg.Policy inside "
            "`@classmethod def __policies__(cls) -> tuple[pg.Policy, ...]`."
        )


def find_concrete_parent[T](mro: tuple[type, ...], table_base: type[T]) -> type[T] | None:
    # typing-boundary: _iter_table_bases filters by issubclass(b, table_base)
    return next(iter(_iter_table_bases(mro, table_base, abstract=False)), None)  # ty: ignore[invalid-explicit-return]


def collect_default_filters(
    cls_name: str,
    mro: tuple[type, ...],
    table_base: type,
) -> tuple[TableFilter, ...]:
    collected: list[TableFilter] = []
    for base in reversed(mro):
        if (
            not issubclass(base, table_base)
            or base is table_base
            or "__default_filter__" not in base.__dict__
        ):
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


def _propagate_sti_variant_column[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    sti_root: InheritanceTableCls[TableClsT],
    descriptor: ColBase,
    spec: _FieldSpec,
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
        sti_root.__pg_columns__[field_name] = descriptor._clone(
            owner=sti_root, nullable=True, spec=root_spec
        )
        setattr(sti_root, f"_col_{field_name}", None)
        sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)
        sti_root.__pg_own_columns__ = sti_root.__pg_column_order__
        return
    _check_sti_redeclared_attrs(cls, sti_root, existing, descriptor)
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
    if variant_cls.__pg_resolved_temporal__:
        raise SchemaLintError(
            f"STI variant {variant_cls.__name__!r} cannot declare TemporalUnique; "
            f"declare temporal constraints on STI root {sti_root.__name__!r}."
        )
    if (
        variant_cls.__pg_partition_by__ is not None
        or variant_cls.__pg_external_partition__ is not None
    ):
        raise SchemaLintError(
            f"STI variant {variant_cls.__name__!r} cannot declare PartitionBy/ExternalPartition; "
            f"declare partitioning on STI root {sti_root.__name__!r}."
        )
    if variant_cls.__pg_resolved_excludes__:
        raise SchemaLintError(
            f"STI variant {variant_cls.__name__!r} cannot declare Exclude; "
            f"declare exclusion constraints on STI root {sti_root.__name__!r}."
        )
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
) -> tuple[list[str], list[str]]:
    own_variant_cols: list[str] = []
    own_variant_required_cols: list[str] = []
    for field_name, ann, raw_spec in iter_own_field_specs(cls.__dict__, own_anns, all_hints):
        descriptor, spec = build_and_attach_col(cls, field_name, ann, raw_spec)
        columns[field_name] = descriptor
        if field_name not in order:
            order.append(field_name)
        if sti_root is not None:
            own_variant_cols.append(field_name)
            if not descriptor.nullable:
                own_variant_required_cols.append(field_name)
            _propagate_sti_variant_column(cls, sti_root, descriptor, spec)
    return own_variant_cols, own_variant_required_cols


def validate_default_filters(cls: TableRef, filters: tuple[TableFilter, ...]) -> None:
    for fn in filters:
        fn(cls)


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
    for base in _iter_table_bases(mro, table_base, abstract=False):
        inh: object = getattr(base, "__pg_inheritance__", None)
        root: type[T] = inh.root if isinstance(inh, StiVariantInfo) else base  # ty: ignore[invalid-assignment]
        if isinstance(root_inh := getattr(root, "__pg_inheritance__", None), DiscriminatedRootInfo):
            return root, root_inh
    raise SchemaLintError(
        f"{cls_name}(variant={variant!r}) must inherit from a Table "
        "declaring a TypeTable-backed `pg.discriminator(...)` column"
    )


def _apply_fixed_variant[T](
    cls_name: str, inheritance: InheritanceInfo[T], kwargs: dict[str, PgValue | UnsetType]
) -> None:
    if (fv := fixed_variant(inheritance)) is None:
        return
    disc_col, expected = fv
    if disc_col in kwargs and kwargs[disc_col] != expected:
        raise ValueError(f"{cls_name}() requires {disc_col}={expected!r}, got {kwargs[disc_col]!r}")
    kwargs[disc_col] = expected


def _validate_col_value(c: ColBase, value: object) -> object:
    if isinstance(c.type_decorator, (_JsonbTypeAdapter, _DataclassJsonbAdapter)) and (
        value is not None or not c.nullable
    ):
        return c.type_decorator.validate_value(value)
    return value


def _assign_col_value(
    inst: object,
    cls_name: str,
    c: ColBase,
    kwargs: dict[str, PgValue | UnsetType],
) -> bool:
    """Assign one column slot on `inst`; return True if omitted (server-populated)."""
    name = c.name
    if getattr(type(inst), c.slot_name) is None:
        if name in kwargs and kwargs[name] is not UNSET:
            raise TypeError(
                f"Cannot set variant-only column {name!r} on STI root {cls_name}(); "
                "instantiate the concrete variant subclass instead."
            )
        return False
    if name in kwargs and kwargs[name] is not UNSET:
        if c.generated is not None:
            raise ValueError(f"Cannot manually assign generated column {name!r}")
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, kwargs[name]))
        return False
    if c.default_factory is not None:
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, c.default_factory()))
        return False
    if c.default is not UNSET:
        object.__setattr__(inst, c.slot_name, _validate_col_value(c, c.default))
        return False
    if c.identity or c.default_sql is not None or c.generated is not None or c.server_managed:
        object.__setattr__(inst, c.slot_name, None)
        return True
    raise TypeError(f"{cls_name}() missing required argument: {name!r}")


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
    _apply_fixed_variant(cls_name, inheritance, kwargs)
    omitted_mask = 0
    for idx, name in enumerate(column_order):
        if _assign_col_value(inst, cls_name, columns[name], kwargs):
            omitted_mask |= 1 << idx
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
        inheritance.discriminator_col if isinstance(inheritance, DiscriminatedRootInfo) else None
    )
    return build_table_ir_spec(cls, disc_col, build_inheritance_checks(cls))


_TABLE_CONSTRAINT_TYPES = (
    Unique,
    Index,
    Check,
    ForeignKey,
    TemporalForeignKey,
    TemporalUnique,
    Exclude,
    PartitionBy,
    ExternalPartition,
    Policy,
)


def _find_bare_constraint(val: object) -> type | None:
    if isinstance(val, _TABLE_CONSTRAINT_TYPES):
        return type(val)
    if isinstance(val, (tuple, list)):
        for item in val:
            if isinstance(item, _TABLE_CONSTRAINT_TYPES):
                return type(item)
    return None


def validate_table_class_attrs(cls_name: str, cls_dict: Mapping[str, object]) -> None:
    """Reject `__indexes__`, `__checks__`, and bare class-attribute constraint declarations."""
    if "__indexes__" in cls_dict:
        raise SchemaLintError(
            f"{cls_name}: `__indexes__` is not supported; declare indexes inside "
            "`@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`."
        )
    if "__checks__" in cls_dict:
        raise SchemaLintError(
            f"{cls_name}: `__checks__` is not supported; declare check constraints inside "
            "`@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`."
        )
    for attr_name, val in cls_dict.items():
        if attr_name in ("__constraints__", "__policies__") or attr_name.startswith("__pg_"):
            continue
        if (bad_type := _find_bare_constraint(val)) is not None:
            hook = (
                "`@classmethod def __policies__(cls) -> tuple[pg.Policy, ...]`"
                if bad_type is Policy
                else "`@classmethod def __constraints__(cls) -> tuple[pg.TableConstraint, ...]`"
            )
            raise SchemaLintError(
                f"{cls_name}.{attr_name}: {bad_type.__name__} cannot be assigned as a class "
                f"attribute; return it from {hook}."
            )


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
