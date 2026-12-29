"""Metaclass finalization & IR spec helpers for `TableMeta` (abstract, concrete, STI)."""

import annotationlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Generic, Protocol

from pgdorm.enums import GeneratedMode, OnCommit, UniqueNulls
from pgdorm.model._expr import (
    UNSET,
    SchemaLintError,
    _FieldSpec,
    auto_pk_ident,
    auto_uq_ident,
    format_storage_param_value,
    to_snake_case,
    validate_comment,
    validate_schema_name,
    validate_snake_ident,
    validate_storage_param_key,
)
from pgdorm.model._fields import ColBase, col
from pgdorm.model._rules import (
    ColumnIrSpec,
    TableInfo,
    TableIrSpec,
    bind_default_filter_hook,
    col_definition_signature,
    resolve_constraints,
    resolve_default_filters,
    resolve_policies,
    set_table_meta,
    table_info,
    try_table_info,
)
from pgdorm.model._schema._sti import (
    build_sti_inheritance_checks,
    commit_sti_variant,
    validate_sti_variant_setup,
)
from pgdorm.model._schema._table_build import (
    build_table_columns,
    contains_col_origin,
    is_column_annotation,
    resolve_discriminator_info,
    resolve_generated_columns,
    resolve_preserved_constraints,
    validate_ident_byte_len,
    validate_primary_key_rules,
    validate_resolved_constraints_and_uniques,
)

_TABLE_KNOWN_KWARGS = frozenset(
    {
        "schema",
        "abstract",
        "temp",
        "unlogged",
        "read_only",
        "optimistic_lock",
        "variant",
        "rls",
        "force_rls",
        "comment",
        "with_",
    }
)


def _validate_table_with_params(cls_name: str, with_: object) -> tuple[tuple[str, str], ...]:
    if with_ is None:
        return ()
    if not isinstance(with_, Mapping):
        raise TypeError(
            f"{cls_name}: `with_=` expects a Mapping of storage parameters, "
            f"got {type(with_).__name__}"
        )
    return tuple(
        sorted(
            (validate_storage_param_key(k).lower(), format_storage_param_value(v))
            for k, v in with_.items()
        )
    )


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class TableMetaOpts:
    """Parsed class-keyword options for `class MyTable(pg.Table, ...):`."""

    schema: str | None = None
    abstract: bool = False
    temp: OnCommit | None = None
    unlogged: bool = False
    read_only: bool = False
    optimistic_lock: bool = False
    variant: object = None
    rls: bool | None = None
    force_rls: bool | None = None
    comment: str | None = None
    storage_params: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True, repr=False, eq=False, match_args=False)
class InheritedTableMeta:
    """Inherited column, schema, and RLS metadata collected from `Table` base classes."""

    cols: dict[str, ColBase]
    order: list[str]
    specs: dict[str, _FieldSpec]
    origins: dict[str, type]
    schema: str | None
    rls: bool
    force_rls: bool
    concrete_parent: type[object] | None


def _reject_unknown_table_kwargs(cls_name: str, raw_kwargs: dict[str, object]) -> None:
    extra = {k: v for k, v in raw_kwargs.items() if k not in _TABLE_KNOWN_KWARGS}
    if "name" in extra:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` table overrides are forbidden; rename the Python class."
        )
    if "enum" in extra:
        raise SchemaLintError(f"{cls_name}: `enum=` is only valid on pg.TypeTable.")
    if extra:
        raise TypeError(f"{cls_name}: unexpected Table keyword argument(s): {sorted(extra)}")


def parse_table_meta_opts(cls_name: str, raw_kwargs: dict[str, object]) -> TableMetaOpts:
    _reject_unknown_table_kwargs(cls_name, raw_kwargs)
    temp = raw_kwargs.get("temp")
    if temp is not None and not isinstance(temp, OnCommit):
        raise TypeError(f"{cls_name}: temp must be a OnCommit enum member, got {temp!r}")
    unlogged = bool(raw_kwargs.get("unlogged", False))
    if unlogged and temp is not None:
        raise SchemaLintError(
            f"{cls_name}: unlogged=True cannot be combined with temp=OnCommit (temporary tables)."
        )
    rls = raw_kwargs.get("rls")
    force_rls = raw_kwargs.get("force_rls")
    if rls is not None and not isinstance(rls, bool):
        raise TypeError(f"{cls_name}: `rls=` must be a bool, got {rls!r}")
    if force_rls is not None and not isinstance(force_rls, bool):
        raise TypeError(f"{cls_name}: `force_rls=` must be a bool, got {force_rls!r}")
    raw_schema = raw_kwargs.get("schema")
    if raw_schema is not None and not isinstance(raw_schema, str):
        raise TypeError(f"{cls_name}: `schema=` must be a str, got {type(raw_schema).__name__}")
    raw_comment = raw_kwargs.get("comment")
    storage_params = _validate_table_with_params(cls_name, raw_kwargs.get("with_"))
    abstract = bool(raw_kwargs.get("abstract", False))
    read_only = bool(raw_kwargs.get("read_only", False))
    variant = raw_kwargs.get("variant")
    if storage_params and (abstract or read_only or variant is not None):
        raise SchemaLintError(
            f"{cls_name}: `with_=` storage parameters are only valid on concrete managed tables."
        )
    return TableMetaOpts(
        schema=raw_schema,
        abstract=abstract,
        temp=temp,
        unlogged=unlogged,
        read_only=read_only,
        optimistic_lock=bool(raw_kwargs.get("optimistic_lock", False)),
        variant=variant,
        rls=rls,
        force_rls=force_rls,
        comment=validate_comment(raw_comment),
        storage_params=storage_params,
    )


def extract_own_annotations(
    namespace: Mapping[str, object],
    fmt: annotationlib.Format = annotationlib.Format.VALUE,
) -> dict[str, object]:
    anns = namespace.get("__annotations__")
    if isinstance(anns, Mapping):
        return dict(anns)
    annotate = annotationlib.get_annotate_from_class_namespace(namespace)
    if annotate is not None:
        return dict(annotationlib.call_annotate_function(annotate, fmt))
    return {}


def _own_anns_safe(base: type) -> dict[str, object]:
    try:
        return extract_own_annotations(base.__dict__, annotationlib.Format.VALUE)
    except NameError:
        return extract_own_annotations(base.__dict__, annotationlib.Format.FORWARDREF)


def _base_declares_columns(base: type) -> bool:
    if any(isinstance(v, _FieldSpec) for v in base.__dict__.values()):
        return True
    return any(contains_col_origin(ann) for ann in _own_anns_safe(base).values())


def _is_user_protocol(base: type) -> bool:
    return base is not Protocol and base.__dict__.get("_is_protocol") is True


def _base_lacks_slots(base: type) -> bool:
    raw_slots = base.__dict__.get("__slots__")
    if raw_slots is None:
        return True
    slots = (raw_slots,) if isinstance(raw_slots, str) else raw_slots
    return "__dict__" in slots


def _validate_protocol_base(cls_name: str, anc: type) -> None:
    if any(isinstance(v, _FieldSpec) for v in anc.__dict__.values()):
        raise SchemaLintError(
            f"{cls_name}: Protocol base {anc.__name__} declares field specifiers. "
            f"Write `class {anc.__name__}(pgd.Table, abstract=True):` or keep the Protocol "
            "annotation-only."
        )
    if _base_lacks_slots(anc):
        raise SchemaLintError(
            f"{cls_name}: Protocol base {anc.__name__} must define `__slots__ = ()` "
            "so Table rows do not get a `__dict__`."
        )


def _validate_non_table_ancestor(cls_name: str, anc: type) -> None:
    if _is_user_protocol(anc):
        _validate_protocol_base(cls_name, anc)
        return
    if _base_declares_columns(anc):
        raise SchemaLintError(
            f"{cls_name}: base class {anc.__name__} declares columns but is not a "
            f"Table. Write `class {anc.__name__}(pgd.Table, abstract=True):`."
        )
    if _base_lacks_slots(anc):
        raise SchemaLintError(
            f"{cls_name}: non-Table mixin {anc.__name__} must define `__slots__ = ()` "
            "(or subclass `pgd.Table` with `abstract=True`) so rows do not get "
            "a `__dict__`."
        )


def validate_base_classes(cls_name: str, bases: tuple[type, ...]) -> None:
    """Reject non-Table mixins and Protocol bases that leak `__dict__` or misdeclare columns."""
    seen: set[type] = set()
    for base in bases:
        for anc in base.__mro__:
            if (
                anc is object
                or anc in (Generic, Protocol)
                or anc in seen
                or try_table_info(anc) is not None
            ):
                continue
            seen.add(anc)
            _validate_non_table_ancestor(cls_name, anc)


def _validate_protocol_columns(cls: type[object], cols: Mapping[str, ColBase]) -> None:
    for anc in cls.__mro__:
        if not _is_user_protocol(anc):
            continue
        missing = [
            k
            for k, ann in _own_anns_safe(anc).items()
            if is_column_annotation(k, ann) and contains_col_origin(ann) and k not in cols
        ]
        if missing:
            raise SchemaLintError(
                f"{cls.__name__}: missing column(s) {missing} declared on Protocol base "
                f"{anc.__name__}."
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class _InheritedColAcc:
    cols: dict[str, ColBase]
    order: list[str]
    specs: dict[str, _FieldSpec]
    origins: dict[str, type]


def _set_inherited_col(
    acc: _InheritedColAcc,
    cname: str,
    new_col: ColBase,
    new_origin: type,
    new_spec: _FieldSpec | None,
) -> None:
    acc.cols[cname] = new_col
    acc.origins[cname] = new_origin
    acc.specs.pop(cname, None)
    if new_spec is not None:
        acc.specs[cname] = new_spec


def _merge_inherited_column(
    cls_name: str,
    base: type,
    meta: TableInfo,
    cname: str,
    acc: _InheritedColAcc,
) -> None:
    new_col = meta.columns[cname]
    new_spec = meta.field_specs.get(cname)
    new_origin = meta.col_origins.get(cname, base)
    if cname not in acc.cols:
        acc.order.append(cname)
        _set_inherited_col(acc, cname, new_col, new_origin, new_spec)
        return
    cur_origin = acc.origins[cname]
    if cur_origin is new_origin or issubclass(cur_origin, new_origin):
        return
    if issubclass(new_origin, cur_origin):
        _set_inherited_col(acc, cname, new_col, new_origin, new_spec)
        return
    cur_sig = col_definition_signature(acc.cols[cname], acc.specs.get(cname))
    if cur_sig != col_definition_signature(new_col, new_spec):
        label = cls_name or base.__name__
        raise SchemaLintError(
            f"{label}.{cname}: conflicting column declarations inherited from "
            f"{new_origin.__name__} and {cur_origin.__name__}."
        )
    _set_inherited_col(acc, cname, new_col, new_origin, new_spec)


def _inherited_col_names(meta: TableInfo) -> tuple[str, ...]:
    if not meta.abstract and meta.sti_root is None and meta.inheritance is not None:
        return tuple(c for c in meta.column_order if c in meta.base_col_names)
    return meta.column_order


def extract_inherited_meta(bases: tuple[type, ...], *, cls_name: str = "") -> InheritedTableMeta:
    acc = _InheritedColAcc(cols={}, order=[], specs={}, origins={})
    schema: str | None = None
    inh_rls = False
    inh_force = False
    concrete_parent: type[object] | None = None

    for base in reversed(bases):
        meta = try_table_info(base)
        if meta is None or not meta.is_table or base.__name__ == "Table":
            continue
        if not meta.abstract:
            concrete_parent = base
        for cname in _inherited_col_names(meta):
            _merge_inherited_column(cls_name, base, meta, cname, acc)
        if meta.schema is not None:
            schema = meta.schema
        if meta.rls_enabled:
            inh_rls = True
            inh_force = meta.rls_forced
    return InheritedTableMeta(
        cols=acc.cols,
        order=acc.order,
        specs=acc.specs,
        origins=acc.origins,
        schema=schema,
        rls=inh_rls,
        force_rls=inh_force,
        concrete_parent=concrete_parent,
    )


def _iter_base_slots(bases: tuple[type, ...]) -> set[str]:
    taken: set[str] = set()
    for b in bases:
        for c in b.__mro__:
            raw = c.__dict__.get("__slots__", ())
            if isinstance(raw, str):
                taken.add(raw)
            else:
                taken.update(raw)
    return taken


def build_slot_namespace(
    namespace: dict[str, object],
    bases: tuple[type, ...],
    inh_order: list[str],
    *,
    abstract: bool = False,
) -> tuple[dict[str, object], dict[str, _FieldSpec], dict[str, object]]:
    own_specs: dict[str, _FieldSpec] = {}
    clean_ns = dict(namespace)
    for k, v in list(clean_ns.items()):
        if isinstance(v, _FieldSpec):
            own_specs[k] = v
            clean_ns.pop(k)
    own_anns = extract_own_annotations(namespace)
    for k, ann in own_anns.items():
        if k in clean_ns and is_column_annotation(k, ann):
            own_specs[k] = col(default=clean_ns.pop(k))
    if abstract:
        clean_ns.update(__slots__=())
        return clean_ns, own_specs, own_anns
    taken = _iter_base_slots(bases)
    own_cols = [k for k, ann in own_anns.items() if is_column_annotation(k, ann)]
    names = [
        "_pg_supplied_mask",
        "_pg_omitted_mask",
        "_pg_xmin",
        *(f"_col_{k}" for k in (*inh_order, *own_cols)),
    ]
    clean_ns.update(__slots__=tuple(n for n in dict.fromkeys(names) if n not in taken))
    return clean_ns, own_specs, own_anns


_INTERNAL_SCHEMA_MODULES: tuple[str, ...] = ("pgdorm.migrate.",)


def finalize_abstract_table(
    cls: type[object],
    own_anns: dict[str, object],
    own_specs: dict[str, _FieldSpec],
    inh: InheritedTableMeta,
    opts: TableMetaOpts,
) -> None:
    eff_schema = opts.schema if opts.schema is not None else inh.schema
    rls_en = opts.rls if opts.rls is not None else inh.rls
    if opts.force_rls is True and not rls_en:
        raise SchemaLintError(f"{cls.__name__}: `force_rls=True` requires `rls=True`.")
    if eff_schema is not None:
        allow_reserved = cls.__module__.startswith(_INTERNAL_SCHEMA_MODULES)
        validate_schema_name(eff_schema, allow_reserved=allow_reserved)
    tbl_name = to_snake_case(cls.__name__)
    set_table_meta(
        cls,
        replace(table_info(cls), schema=eff_schema, table=tbl_name),
        ("schema", "table"),
    )
    cols, col_order, own_built = build_table_columns(
        cls,
        own_anns,
        own_specs,
        inh.cols,
        inh.order,
        is_read_only=False,
        is_temp=False,
        mode="abstract",
    )
    rls_fc = (
        (opts.force_rls if opts.force_rls is not None else (inh.force_rls if inh.rls else rls_en))
        if rls_en
        else False
    )
    own_eff_specs = {c: own_specs.get(c, _FieldSpec()) for c in own_built}
    set_table_meta(
        cls,
        replace(
            table_info(cls),
            columns=cols,
            column_order=tuple(col_order),
            field_specs={**inh.specs, **own_eff_specs},
            col_origins={**inh.origins, **dict.fromkeys(own_built, cls)},
            rls_enabled=rls_en,
            rls_forced=rls_fc,
        ),
        ("columns", "column_order", "field_specs", "rls_enabled", "rls_forced"),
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
    validate_ident_byte_len(
        cls.__name__,
        "table name",
        tbl_name,
        fix=f"shorten class name '{cls.__name__}' so its snake_case table name fits in 63 bytes",
    )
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
    validate_ident_byte_len(
        cls.__name__,
        "schema name",
        eff_schema,
        fix="shorten the schema name to at most 63 UTF-8 bytes",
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
    set_table_meta(
        cls,
        replace(
            table_info(cls),
            schema=resolved_schema,
            table=tbl_name,
            sti_root=None,
            variant=None,
            variants={},
            variant_own_cols={},
            variant_required_cols={},
        ),
        (
            "schema",
            "table",
            "sti_root",
            "variant",
            "variants",
            "variant_own_cols",
            "variant_required_cols",
        ),
    )

    cols, col_order, own_built = build_table_columns(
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
    set_table_meta(
        cls,
        replace(
            table_info(cls),
            columns=cols,
            column_order=tuple(col_order),
            base_col_names=frozenset(col_order),
            col_bits=col_bits,
            field_specs=merged_specs,
            col_origins={**inh.origins, **dict.fromkeys(own_built, cls)},
            pk_order=tuple(c for c in col_order if cols[c].primary_key),
            inheritance=resolve_discriminator_info(cls, merged_specs),
            generated=resolve_generated_columns(cls, cols, merged_specs),
            preserved_constraints=resolve_preserved_constraints(cls),
        ),
        (
            "columns",
            "column_order",
            "base_col_names",
            "col_bits",
            "field_specs",
            "pk_order",
            "inheritance",
            "generated",
            "preserved_constraints",
        ),
    )
    resolve_constraints(cls, cols, col_order)
    validate_resolved_constraints_and_uniques(cls, cols, col_order)
    validate_primary_key_rules(
        cls, cols, col_order, is_read_only=opts.read_only, is_temp=opts.temp is not None
    )
    _validate_protocol_columns(cls, cols)
    filters = resolve_default_filters(cls)
    set_table_meta(cls, replace(table_info(cls), filters=filters), ("filters",))
    bind_default_filter_hook(cls, filters)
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
    set_table_meta(cls, replace(table_info(cls), field_specs={}), ("field_specs",))


def _reject_sti_variant_hooks(cls: type[object], root: type[object]) -> None:
    root_mro = frozenset(root.__mro__)
    for base in cls.__mro__:
        if base in root_mro:
            continue
        if base.__dict__.get("__policies__") is not None:
            raise SchemaLintError(
                f"STI variant {cls.__name__} cannot define `__policies__`; "
                f"declare RLS policies on STI root {root.__name__} instead."
            )
        if base.__dict__.get("__generated__") is not None:
            raise SchemaLintError(
                f"STI variant {cls.__name__} cannot define `__generated__`; "
                f"declare generated columns on STI root {root.__name__} instead."
            )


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
    parent_meta = table_info(parent)
    root: type[object] = parent_meta.sti_root or parent
    root_meta = table_info(root)
    merged_specs = {**inh.specs, **own_specs}
    raw_gen = [k for k, sp in merged_specs.items() if sp.generated_mode is not None]
    raw_stamps = [k for k, sp in merged_specs.items() if sp.is_created_at or sp.is_updated_at]
    raw_def_sql = [
        k
        for k, sp in merged_specs.items()
        if sp.default_sql is not None or hasattr(sp.default, "sql")
    ]
    validate_sti_variant_setup(
        cls.__name__, root, opts.variant, opts.rls, raw_gen, raw_stamps, raw_def_sql
    )
    _reject_sti_variant_hooks(cls, root)

    set_table_meta(
        cls,
        replace(
            table_info(cls),
            schema=root_meta.schema,
            table=root_meta.table,
            sti_root=root,
            variant=opts.variant,
            inheritance=root_meta.inheritance,
            pk_order=root_meta.pk_order,
        ),
        ("schema", "table", "sti_root", "variant", "inheritance", "pk_order"),
    )

    base_names = root_meta.base_col_names
    cols, col_order, own_built = build_table_columns(
        cls,
        own_anns,
        merged_specs,
        inh.cols,
        inh.order,
        is_read_only=False,
        is_temp=False,
        mode="sti_variant",
    )
    for cname, c in cols.items():
        setattr(cls, cname, c)
    _validate_protocol_columns(cls, cols)
    filters = resolve_default_filters(cls)
    set_table_meta(
        cls,
        replace(
            table_info(cls),
            columns=cols,
            column_order=tuple(col_order),
            col_bits={c: 1 << i for i, c in enumerate(col_order)},
            col_origins={**inh.origins, **dict.fromkeys(own_built, cls)},
            filters=filters,
            rls_enabled=False,
            rls_forced=False,
            resolved_policies=(),
        ),
        (
            "columns",
            "column_order",
            "col_bits",
            "filters",
            "rls_enabled",
            "rls_forced",
            "resolved_policies",
        ),
    )
    bind_default_filter_hook(cls, filters)

    variant_cols = {
        **{cname: cols[cname] for cname in col_order if cname not in base_names},
        **own_built,
    }
    own_required = [
        cname
        for cname, c in variant_cols.items()
        if not c.nullable and c.default is UNSET and c.default_factory is None
    ]
    commit_sti_variant(cls, root, opts.variant, variant_cols, own_required)
    from pgdorm.model._schema._dto_cache import invalidate_dto_caches  # noqa: PLC0415

    invalidate_dto_caches(root)


def build_table_ir_spec(cls: type[object]) -> TableIrSpec:
    cls_meta = table_info(cls)
    if cls_meta.abstract:
        raise TypeError(f"Cannot build IR spec for abstract mixin {cls.__name__}.")
    if cls_meta.read_only:
        raise SchemaLintError(
            f"Cannot generate DDL IR spec for read_only=True table {cls.__name__}."
        )
    root = cls_meta.sti_root or cls
    root_meta = table_info(root)
    tbl_name = root_meta.table
    cols = root_meta.columns
    col_order = root_meta.column_order
    pk_order = root_meta.pk_order
    base_names = root_meta.base_col_names
    is_sti = root_meta.inheritance is not None
    col_specs = tuple(
        ColumnIrSpec(
            name=col.name,
            pg_type=col.pg_type,
            nullable=col.nullable,
            primary_key=col.primary_key,
            identity=col.identity,
            unique=col.unique,
            unique_name=(
                auto_uq_ident(
                    tbl_name,
                    (col.name,),
                    nulls_not_distinct=col.nulls is UniqueNulls.NOT_DISTINCT,
                )
                if col.unique
                else None
            ),
            nulls_not_distinct=col.nulls is UniqueNulls.NOT_DISTINCT,
            default_sql=None if (is_sti and cn not in base_names) else col.default_sql,
            generated_expr_sql=gen.expr_sql if gen is not None else None,
            generated_mode=gen.mode if gen is not None else GeneratedMode.VIRTUAL,
            collation=col.collation,
            comment=col.comment,
        )
        for cn in col_order
        for col in (cols[cn],)
        for gen in (col.generated,)
    )
    all_checks = (*root_meta.resolved_checks, *build_sti_inheritance_checks(root))
    return TableIrSpec(
        schema=root_meta.schema,
        name=tbl_name,
        columns=col_specs,
        pk_order=pk_order,
        pk_name=auto_pk_ident(tbl_name, pk_order) if pk_order else None,
        foreign_keys=root_meta.resolved_fks,
        unique_constraints=root_meta.resolved_uniques,
        indexes=root_meta.resolved_indexes,
        temporal_constraints=root_meta.resolved_temporal,
        excludes=root_meta.resolved_excludes,
        checks=all_checks,
        partition_by=root_meta.partition_by,
        external_partition=root_meta.external_partition is not None,
        temp_mode=root_meta.temp_mode,
        unlogged=root_meta.unlogged,
        storage_params=root_meta.storage_params,
        comment=root_meta.comment,
        preserved_constraints=root_meta.preserved_constraints,
        rls_enabled=root_meta.rls_enabled,
        rls_forced=root_meta.rls_forced,
        policies=root_meta.resolved_policies,
    )
