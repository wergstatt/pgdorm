"""Metaclass finalization & IR spec helpers for `TableMeta` (abstract, concrete, STI)."""

from collections.abc import Mapping

from pgdorm.enums import OnCommit, UniqueNulls
from pgdorm.model._expr import (
    UNSET,
    SchemaLintError,
    _FieldSpec,
    auto_pk_ident,
    auto_uq_ident,
    to_snake_case,
    validate_schema_name,
    validate_snake_ident,
)
from pgdorm.model._fields import ColBase
from pgdorm.model._rules import (
    ColumnIrSpec,
    TableIrSpec,
    resolve_constraints,
    resolve_policies,
)
from pgdorm.model._schema._meta_opts import (
    InheritedTableMeta,
    TableMetaOpts,
    build_slot_namespace,
    extract_inherited_meta,
    extract_own_annotations,
    parse_table_meta_opts,
)
from pgdorm.model._schema._sti import (
    build_sti_inheritance_checks,
    commit_sti_variant,
    validate_sti_variant_setup,
)
from pgdorm.model._schema._table_build import (
    build_table_columns,
    resolve_default_filters,
    resolve_discriminator_info,
    resolve_generated_columns,
    resolve_preserved_constraints,
    validate_primary_key_rules,
)


def _set_attrs(cls: type[object], attrs: Mapping[str, object]) -> None:
    for k, v in attrs.items():
        type.__setattr__(cls, k, v)


_INTERNAL_SCHEMA_MODULES: tuple[str, ...] = ("pgdorm.migrate.", "pgdorm.codegraph.")


def finalize_abstract_table(
    cls: type[object],
    own_anns: dict[str, object],
    own_specs: dict[str, _FieldSpec],
    inh: InheritedTableMeta,
    opts: TableMetaOpts,
) -> None:
    eff_schema = opts.schema if opts.schema is not None else inh.schema
    if opts.force_rls is True and not opts.rls:
        raise SchemaLintError(f"{cls.__name__}: `force_rls=True` requires `rls=True`.")
    if eff_schema is not None:
        allow_reserved = cls.__module__.startswith(_INTERNAL_SCHEMA_MODULES)
        validate_schema_name(eff_schema, allow_reserved=allow_reserved)
    cols, col_order, _ = build_table_columns(
        cls,
        own_anns,
        own_specs,
        inh.cols,
        inh.order,
        is_read_only=False,
        is_temp=False,
        mode="abstract",
    )
    _set_attrs(
        cls,
        {
            "__pg_schema__": eff_schema,
            "__pg_table__": to_snake_case(cls.__name__),
            "__pg_columns__": cols,
            "__pg_column_order__": tuple(col_order),
            "__pg_field_specs__": {**inh.specs, **own_specs},
            "__pg_rls_enabled__": bool(opts.rls),
            "__pg_rls_forced__": bool(opts.force_rls)
            if opts.force_rls is not None
            else bool(opts.rls),
        },
    )
    for cname, c in cols.items():
        setattr(cls, cname, c)


def _validate_concrete_table_ident(
    cls: type[object],
    eff_schema: str | None,
    *,
    temp: OnCommit | None,
    read_only: bool,
) -> tuple[str | None, str]:
    tbl_name = to_snake_case(cls.__name__)
    if not read_only and temp is None:
        if cls.__name__.endswith("Type"):
            raise SchemaLintError(
                f"{cls.__name__}: classes ending in `Type` must subclass `pg.TypeTable`."
            )
        validate_snake_ident(tbl_name, kind="table name")
    if temp is not None:
        return None, tbl_name
    if not eff_schema or not str(eff_schema).strip():
        raise SchemaLintError(
            f'{cls.__name__}: explicit `schema="..."` is required on concrete tables.'
        )
    allow_reserved = read_only or cls.__module__.startswith(_INTERNAL_SCHEMA_MODULES)
    validate_schema_name(eff_schema, allow_reserved=allow_reserved)
    return eff_schema, tbl_name


def finalize_concrete_table(
    cls: type[object],
    own_anns: dict[str, object],
    own_specs: dict[str, _FieldSpec],
    inh: InheritedTableMeta,
    opts: TableMetaOpts,
) -> None:
    eff_schema = opts.schema if opts.schema is not None else inh.schema
    resolved_schema, tbl_name = _validate_concrete_table_ident(
        cls, eff_schema, temp=opts.temp, read_only=opts.read_only
    )
    merged_specs = {**inh.specs, **own_specs}
    _set_attrs(
        cls,
        {
            "__pg_schema__": resolved_schema,
            "__pg_table__": tbl_name,
            "__pg_sti_root__": None,
            "__pg_variant__": None,
            "__pg_variants__": {},
            "__pg_variant_own_cols__": {},
            "__pg_variant_required_cols__": {},
        },
    )

    cols, col_order, _ = build_table_columns(
        cls,
        own_anns,
        merged_specs,
        inh.cols,
        inh.order,
        is_read_only=opts.read_only,
        is_temp=opts.temp is not None,
        mode="concrete",
    )
    col_bits = {cname: 1 << idx for idx, cname in enumerate(col_order)}
    for cname, c in cols.items():
        c._bit = col_bits[cname]
        setattr(cls, cname, c)
    _set_attrs(
        cls,
        {
            "__pg_columns__": cols,
            "__pg_column_order__": tuple(col_order),
            "__pg_base_col_names__": frozenset(col_order),
            "__pg_col_bits__": col_bits,
            "__pg_field_specs__": merged_specs,
            "__pg_pk_order__": tuple(c for c in col_order if cols[c].primary_key),
            "__pg_inheritance__": resolve_discriminator_info(cls, merged_specs),
            "__pg_generated__": resolve_generated_columns(cls, cols, merged_specs),
            "__pg_preserved_constraints__": resolve_preserved_constraints(cls),
        },
    )
    resolve_constraints(cls, cols, col_order)
    validate_primary_key_rules(
        cls, cols, col_order, is_read_only=opts.read_only, is_temp=opts.temp is not None
    )
    type.__setattr__(cls, "__pg_filters__", resolve_default_filters(cls))
    resolve_policies(
        cls,
        rls=opts.rls,
        force_rls=opts.force_rls,
        inherited_rls=inh.rls,
        inherited_force_rls=inh.force_rls,
        is_temp=opts.temp is not None,
        is_read_only=opts.read_only,
        is_sti_variant=False,
    )
    type.__setattr__(cls, "__pg_field_specs__", {})


def finalize_sti_variant(
    cls: type[object],
    own_anns: dict[str, object],
    own_specs: dict[str, _FieldSpec],
    inh: InheritedTableMeta,
    opts: TableMetaOpts,
) -> None:
    parent = inh.concrete_parent
    if parent is None:
        raise SchemaLintError(f"{cls.__name__}: `variant=` requires subclassing a concrete Table.")
    root: type[object] = getattr(parent, "__pg_sti_root__", None) or parent
    raw_gen = [k for k, sp in own_specs.items() if sp.generated_mode is not None]
    raw_stamps = [k for k, sp in own_specs.items() if sp.is_created_at or sp.is_updated_at]
    raw_def_sql = [
        k for k, sp in own_specs.items() if sp.default_sql is not None or hasattr(sp.default, "sql")
    ]
    validate_sti_variant_setup(
        cls.__name__, root, opts.variant, opts.rls, raw_gen, raw_stamps, raw_def_sql
    )

    _set_attrs(
        cls,
        {
            "__pg_schema__": getattr(root, "__pg_schema__", None),
            "__pg_table__": getattr(root, "__pg_table__", ""),
            "__pg_sti_root__": root,
            "__pg_variant__": opts.variant,
            "__pg_inheritance__": getattr(root, "__pg_inheritance__", None),
            "__pg_pk_order__": getattr(root, "__pg_pk_order__", ()),
        },
    )

    base_names: frozenset[str] = getattr(root, "__pg_base_col_names__", frozenset())
    base_cols = {k: v for k, v in inh.cols.items() if k in base_names}
    base_order = [k for k in inh.order if k in base_names]
    cols, col_order, own_built = build_table_columns(
        cls,
        own_anns,
        own_specs,
        base_cols,
        base_order,
        is_read_only=False,
        is_temp=False,
        mode="sti_variant",
    )
    for cname, c in cols.items():
        setattr(cls, cname, c)
    _set_attrs(
        cls,
        {
            "__pg_columns__": cols,
            "__pg_column_order__": tuple(col_order),
            "__pg_col_bits__": {c: 1 << i for i, c in enumerate(col_order)},
            "__pg_filters__": resolve_default_filters(cls),
            "__pg_rls_enabled__": False,
            "__pg_rls_forced__": False,
            "__pg_resolved_policies__": (),
        },
    )

    own_required = [
        cname
        for cname, c in own_built.items()
        if not c.nullable and c.default is UNSET and c.default_factory is None
    ]
    commit_sti_variant(cls, root, opts.variant, own_built, own_required)
    from pgdorm.model._schema._dto_cache import invalidate_dto_caches  # noqa: PLC0415

    invalidate_dto_caches(root)


def build_table_ir_spec(cls: type[object]) -> TableIrSpec:
    if getattr(cls, "__pg_abstract__", False):
        raise TypeError(f"Cannot build IR spec for abstract mixin {cls.__name__}.")
    if getattr(cls, "__pg_read_only__", False):
        raise SchemaLintError(
            f"Cannot generate DDL IR spec for read_only=True table {cls.__name__}."
        )
    root: type[object] = getattr(cls, "__pg_sti_root__", None) or cls
    tbl_name = str(getattr(root, "__pg_table__", ""))
    cols: dict[str, ColBase] = getattr(root, "__pg_columns__", {})
    col_order: tuple[str, ...] = getattr(root, "__pg_column_order__", ())
    pk_order: tuple[str, ...] = tuple(getattr(root, "__pg_pk_order__", ()))
    base_names: frozenset[str] = getattr(root, "__pg_base_col_names__", frozenset())
    is_sti = getattr(root, "__pg_inheritance__", None) is not None
    col_specs = tuple(
        ColumnIrSpec(
            name=cols[cn].name,
            pg_type=cols[cn].pg_type,
            nullable=cols[cn].nullable,
            primary_key=cols[cn].primary_key,
            identity=cols[cn].identity,
            unique=cols[cn].unique,
            unique_name=(
                auto_uq_ident(
                    tbl_name,
                    (cols[cn].name,),
                    nulls_not_distinct=cols[cn].nulls is UniqueNulls.NOT_DISTINCT,
                )
                if cols[cn].unique
                else None
            ),
            nulls_not_distinct=cols[cn].nulls is UniqueNulls.NOT_DISTINCT,
            default_sql=None if (is_sti and cn not in base_names) else cols[cn].default_sql,
            generated=cols[cn].generated,
            collation=cols[cn].collation,
            comment=cols[cn].comment,
        )
        for cn in col_order
    )
    all_checks = (*getattr(root, "__pg_resolved_checks__", ()), *build_sti_inheritance_checks(root))
    return TableIrSpec(
        schema=getattr(root, "__pg_schema__", None),
        name=tbl_name,
        columns=col_specs,
        pk_order=pk_order,
        pk_name=auto_pk_ident(tbl_name, pk_order) if pk_order else None,
        foreign_keys=tuple(getattr(root, "__pg_resolved_fks__", ())),
        unique_constraints=tuple(getattr(root, "__pg_resolved_uniques__", ())),
        indexes=tuple(getattr(root, "__pg_resolved_indexes__", ())),
        temporal_constraints=tuple(getattr(root, "__pg_resolved_temporal__", ())),
        excludes=tuple(getattr(root, "__pg_resolved_excludes__", ())),
        checks=all_checks,
        partition_by=getattr(root, "__pg_partition_by__", None),
        external_partition=getattr(root, "__pg_external_partition__", None) is not None,
        temp_mode=getattr(root, "__pg_temp_mode__", None),
        unlogged=bool(getattr(root, "__pg_unlogged__", False)),
        comment=getattr(root, "__pg_comment__", None),
        preserved_constraints=tuple(getattr(root, "__pg_preserved_constraints__", ())),
        rls_enabled=bool(getattr(root, "__pg_rls_enabled__", False)),
        rls_forced=bool(getattr(root, "__pg_rls_forced__", False)),
        policies=tuple(getattr(root, "__pg_resolved_policies__", ())),
    )


__all__ = [
    "InheritedTableMeta",
    "TableMetaOpts",
    "build_slot_namespace",
    "build_table_ir_spec",
    "extract_inherited_meta",
    "extract_own_annotations",
    "finalize_abstract_table",
    "finalize_concrete_table",
    "finalize_sti_variant",
    "parse_table_meta_opts",
]
