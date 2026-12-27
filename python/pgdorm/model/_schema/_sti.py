"""Single-Table Inheritance (STI) variant registration, rollback safety, and CHECK synthesis."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum

from pgdorm.enums import IndexMethod, OnDelete
from pgdorm.model._expr import (
    SchemaLintError,
    auto_ck_ident,
    auto_fk_ident,
    auto_ix_ident,
    quote_ident,
)
from pgdorm.model._fields import ColBase
from pgdorm.model._rules import (
    Check,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Index,
    PartitionBy,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    TableConstraint,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
    _resolve_target_owner_and_col,
    _validate_fk_col_type,
    set_table_meta,
    table_info,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _VariantMergeAcc:
    tbl_name: str
    disc_col: str
    disc_val: int
    new_root_cols: dict[str, ColBase]
    new_fks: list[ResolvedForeignKey]
    new_logical_fks: list[ResolvedForeignKey]
    new_indexes: list[ResolvedIndex]


def _build_single_variant_check(
    tbl_name: str,
    q_disc: str,
    val: int,
    own_cols: tuple[str, ...],
    req_set: set[str],
    all_variant_cols: list[str],
) -> ResolvedCheck | None:
    own_set = set(own_cols)
    clauses = [f"{quote_ident(c)} IS NOT NULL" for c in own_cols if c in req_set]
    clauses.extend(f"{quote_ident(c)} IS NULL" for c in all_variant_cols if c not in own_set)
    if not clauses:
        return None
    sql = f"{q_disc} <> {val} OR ({' AND '.join(clauses)})"
    return ResolvedCheck(name=auto_ck_ident(tbl_name, sql), expr_sql=sql)


def build_sti_inheritance_checks(root_cls: type[object]) -> tuple[ResolvedCheck, ...]:
    """Synthesize PostgreSQL `CHECK` constraints enforcing STI variant column exclusivity."""
    meta = table_info(root_cls)
    inh = meta.inheritance
    variants = meta.variants
    if inh is None or not variants:
        return ()
    q_disc = quote_ident(inh.discriminator_col)
    own_cols_map = meta.variant_own_cols
    req_cols_map = meta.variant_required_cols
    all_variant_cols = list(dict.fromkeys(c for cols_t in own_cols_map.values() for c in cols_t))

    tbl_name = meta.table
    checks: list[ResolvedCheck] = []
    variant_vals: list[int] = []
    for member in variants:
        assert isinstance(member, Enum)
        val = int(member.value)
        variant_vals.append(val)
        ck = _build_single_variant_check(
            tbl_name,
            q_disc,
            val,
            own_cols_map.get(member, ()),
            set(req_cols_map.get(member, ())),
            all_variant_cols,
        )
        if ck is not None:
            checks.append(ck)
    vals_s = ", ".join(str(v) for v in variant_vals)
    in_sql = f"{q_disc} IN ({vals_s})"
    checks.append(ResolvedCheck(name=auto_ck_ident(tbl_name, in_sql), expr_sql=in_sql))
    return tuple(checks)


def validate_sti_variant_setup(
    cls_name: str,
    root: type[object],
    variant: object,
    rls: bool | None,
    raw_generated: list[str],
    raw_stamps: list[str],
    raw_default_sqls: list[str],
) -> None:
    root_meta = table_info(root)
    inh = root_meta.inheritance
    if inh is None:
        raise SchemaLintError(
            f"{cls_name}: parent {root.__name__} must declare a pg.discriminator(...) column "
            "for Single-Table Inheritance."
        )
    if root_meta.frozen:
        raise SchemaLintError(
            f"{cls_name}: cannot register STI variant on already-frozen table {root.__name__}."
        )
    if not isinstance(variant, inh.type_table):
        raise SchemaLintError(
            f"{cls_name}: variant={variant!r} must be a member of {inh.type_table.__name__}."
        )
    if variant in root_meta.variants:
        raise SchemaLintError(
            f"{cls_name}: Duplicate variant {variant!r} already registered on {root.__name__}."
        )
    if rls:
        raise SchemaLintError(f"STI variant {cls_name} cannot enable RLS directly.")
    if raw_generated:
        raise SchemaLintError(
            f"STI variant {cls_name} cannot use pg.generated() on column(s) {raw_generated}."
        )
    if raw_stamps:
        raise SchemaLintError(
            f"STI variant {cls_name} cannot use pg.created_at()/updated_at() on {raw_stamps}."
        )
    if raw_default_sqls:
        raise SchemaLintError(
            f"STI variant {cls_name} cannot declare server-side SQL default on {raw_default_sqls}."
        )


def _validate_existing_variant_col(
    cls_name: str,
    root: type[object],
    cname: str,
    existing: ColBase,
    vcol: ColBase,
    acc: _VariantMergeAcc,
) -> None:
    if existing.pg_type != vcol.pg_type:
        raise SchemaLintError(
            f"{cls_name}.{cname}: conflicting column type {vcol.pg_type!r} vs "
            f"existing {existing.pg_type!r} on STI root {root.__name__}."
        )
    if existing.owner is root and existing.name in table_info(root).base_col_names:
        return
    if existing.secret != vcol.secret:
        raise SchemaLintError(f"{cls_name}.{cname}: conflicting secret= flag across STI variants.")
    if existing.index != vcol.index:
        raise SchemaLintError(f"{cls_name}.{cname}: conflicting index= flag across STI variants.")
    if existing.fk is not None and vcol.fk is not None:
        lhs = (existing.fk.ref_schema, existing.fk.ref_table, existing.fk.ref_column)
        rhs = (vcol.fk.ref_schema, vcol.fk.ref_table, vcol.fk.ref_column)
        if lhs != rhs:
            raise SchemaLintError(
                f"{cls_name}.{cname}: conflicting foreign key target across STI variants."
            )
    elif existing.fk is None and vcol.fk is not None:
        existing.fk = vcol.fk
        _append_variant_fk(acc, cname, vcol)


def _merge_variant_col_onto_root(
    cls_name: str, root: type[object], cname: str, vcol: ColBase, acc: _VariantMergeAcc
) -> None:
    existing = table_info(root).columns.get(cname)
    if existing is not None:
        _validate_existing_variant_col(cls_name, root, cname, existing, vcol, acc)
        return
    root_col = vcol.for_alias("")
    root_col.table_alias = None
    root_col.owner = root
    root_col.nullable = True
    root_col.unique = False
    acc.new_root_cols[cname] = root_col
    if vcol.fk is not None:
        _append_variant_fk(acc, cname, vcol)
    if vcol.unique:
        where_sql = f"{acc.disc_col} = {acc.disc_val}"
        ix_name = auto_ix_ident(acc.tbl_name, (cname,), where_sql=where_sql, unique=True)
        acc.new_indexes.append(
            ResolvedIndex(name=ix_name, columns=(cname,), unique=True, where_sql=where_sql)
        )
    if vcol.index:
        ix_name = auto_ix_ident(acc.tbl_name, (cname,))
        acc.new_indexes.append(
            ResolvedIndex(name=ix_name, columns=(cname,), using=IndexMethod.BTREE)
        )


def _append_variant_fk(acc: _VariantMergeAcc, cname: str, vcol: ColBase) -> None:
    ref = vcol.fk
    if ref is None:
        return
    if vcol.is_logical_fk:
        acc.new_logical_fks.append(
            ResolvedForeignKey(
                name=None,
                columns=(cname,),
                ref_schema=ref.ref_schema,
                ref_table=ref.ref_table,
                ref_columns=(ref.ref_column,),
                auto_index=ref.auto_index,
            )
        )
        return
    acc.new_fks.append(
        ResolvedForeignKey(
            name=auto_fk_ident(
                acc.tbl_name, (cname,), ref.ref_table, (ref.ref_column,), ref_schema=ref.ref_schema
            ),
            columns=(cname,),
            ref_schema=ref.ref_schema,
            ref_table=ref.ref_table,
            ref_columns=(ref.ref_column,),
            on_delete=ref.on_delete,
            deferrable=ref.deferrable,
            initially_deferred=ref.initially_deferred,
            auto_index=ref.auto_index,
            enforced=ref.enforced,
        )
    )


def _resolve_variant_index(
    tbl_name: str, item: Index, disc_col: str, disc_val: int
) -> ResolvedIndex:
    cnames = tuple(c.name for c in item.col_refs if isinstance(c, ColBase))
    where_sql = item.where_sql
    if item.unique:
        disc_pred = f"{disc_col} = {disc_val}"
        where_sql = f"({disc_pred}) AND ({where_sql})" if where_sql else disc_pred
    ix_name = auto_ix_ident(
        tbl_name, cnames, where_sql=where_sql, unique=item.unique, using=str(item.using)
    )
    using = item.using if isinstance(item.using, IndexMethod) else str(item.using)
    return ResolvedIndex(
        name=ix_name, columns=cnames, unique=item.unique, using=using, where_sql=where_sql
    )


def _resolve_variant_fk(tbl_name: str, item: ForeignKey) -> ResolvedForeignKey:
    ref_owner = item.ref_cols[0].owner
    ref_meta = table_info(ref_owner)
    lcols = tuple(c.name for c in item.local_refs)
    rcols = tuple(c.name for c in item.ref_cols)
    on_del = item.on_delete if isinstance(item.on_delete, OnDelete) else OnDelete.SET_NULL
    return ResolvedForeignKey(
        name=auto_fk_ident(tbl_name, lcols, ref_meta.table, rcols, ref_schema=ref_meta.schema),
        columns=lcols,
        ref_schema=ref_meta.schema,
        ref_table=ref_meta.table,
        ref_columns=rcols,
        on_delete=on_del,
        auto_index=item.auto_index,
        enforced=item.enforced,
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class _VariantConstraintBag:
    tbl_name: str
    disc_col: str
    disc_val: int
    checks: list[ResolvedCheck]
    indexes: list[ResolvedIndex]
    fks: list[ResolvedForeignKey]


def _collect_variant_check(item: Check, bag: _VariantConstraintBag) -> None:
    sql = f"{bag.disc_col} <> {bag.disc_val} OR ({item.expr_sql})"
    bag.checks.append(ResolvedCheck(name=auto_ck_ident(bag.tbl_name, sql), expr_sql=sql))


def _collect_variant_unique(item: Unique, bag: _VariantConstraintBag) -> None:
    cnames = tuple(c.name for c in item.col_refs)
    where_sql = f"{bag.disc_col} = {bag.disc_val}"
    ix_name = auto_ix_ident(bag.tbl_name, cnames, where_sql=where_sql, unique=True)
    bag.indexes.append(
        ResolvedIndex(name=ix_name, columns=cnames, unique=True, where_sql=where_sql)
    )


def _collect_variant_index(item: Index, bag: _VariantConstraintBag) -> None:
    bag.indexes.append(_resolve_variant_index(bag.tbl_name, item, bag.disc_col, bag.disc_val))


def _collect_variant_fk(item: ForeignKey, bag: _VariantConstraintBag) -> None:
    bag.fks.append(_resolve_variant_fk(bag.tbl_name, item))


_FORBIDDEN_STI_CONSTRAINTS: frozenset[type[object]] = frozenset(
    {TemporalUnique, PartitionBy, ExternalPartition, Exclude}
)

_VARIANT_CONSTRAINT_HANDLERS: dict[type[object], Callable[..., None]] = {
    Check: _collect_variant_check,
    Unique: _collect_variant_unique,
    Index: _collect_variant_index,
    ForeignKey: _collect_variant_fk,
    TemporalForeignKey: _collect_variant_fk,
}


def _collect_variant_constraints(
    vcls: type[object], root: type[object], disc_col: str, disc_val: int
) -> tuple[list[ResolvedCheck], list[ResolvedIndex], list[ResolvedForeignKey]]:
    bag = _VariantConstraintBag(
        tbl_name=table_info(root).table,
        disc_col=disc_col,
        disc_val=disc_val,
        checks=[],
        indexes=[],
        fks=[],
    )
    constraints_fn = getattr(vcls, "__constraints__", None)
    raw_constraints = constraints_fn() if callable(constraints_fn) else ()
    for item in raw_constraints:
        item_type = type(item)
        if item_type in _FORBIDDEN_STI_CONSTRAINTS:
            raise SchemaLintError(
                f"STI variant {vcls.__name__} cannot declare {item_type.__name__}."
            )
        handler = _VARIANT_CONSTRAINT_HANDLERS.get(item_type)
        if handler is not None:
            handler(item, bag)
        elif not isinstance(item, TableConstraint):
            raise TypeError(f"Unsupported constraint {item!r} on STI variant {vcls.__name__}")
    return bag.checks, bag.indexes, bag.fks


def _merge_unique_fks(
    existing: tuple[ResolvedForeignKey, ...], incoming: list[ResolvedForeignKey]
) -> tuple[ResolvedForeignKey, ...]:
    merged = list(existing)
    seen = {(fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns) for fk in merged}
    for fk in incoming:
        key = (fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns)
        if key not in seen:
            seen.add(key)
            merged.append(fk)
    return tuple(merged)


def _merge_unique_indexes(
    existing: tuple[ResolvedIndex, ...], incoming: list[ResolvedIndex]
) -> tuple[ResolvedIndex, ...]:
    merged = list(existing)
    seen = {ix.name for ix in merged}
    for ix in incoming:
        if ix.name not in seen:
            seen.add(ix.name)
            merged.append(ix)
    return tuple(merged)


def commit_sti_variant(
    vcls: type[object],
    root: type[object],
    variant: object,
    own_cols: dict[str, ColBase],
    own_required: list[str],
) -> None:
    """Atomically validate and register an STI variant onto `root` (zero partial leakage)."""
    root_meta = table_info(root)
    inh = root_meta.inheritance
    assert inh is not None
    disc_val = int(variant.value) if isinstance(variant, Enum) else int(str(variant))
    acc = _VariantMergeAcc(
        tbl_name=root_meta.table,
        disc_col=inh.discriminator_col,
        disc_val=disc_val,
        new_root_cols={},
        new_fks=[],
        new_logical_fks=[],
        new_indexes=[],
    )
    for cname, vcol in own_cols.items():
        if vcol.fk is not None and vcol.fk.ref_owner is not None:
            ref_owner, ref_col, _ = _resolve_target_owner_and_col(vcol.fk.ref_owner)
            ref_col = table_info(ref_owner).columns.get(vcol.fk.ref_column, ref_col)
            _validate_fk_col_type(root, vcol, ref_owner, ref_col, is_logical=vcol.is_logical_fk)
        _merge_variant_col_onto_root(vcls.__name__, root, cname, vcol, acc)

    v_checks, v_indexes, v_fks = _collect_variant_constraints(
        vcls, root, acc.disc_col, acc.disc_val
    )
    acc.new_fks.extend(v_fks)
    acc.new_indexes.extend(v_indexes)

    root_cols = dict(root_meta.columns)
    root_order = list(root_meta.column_order)
    root_bits = dict(root_meta.col_bits)
    for cname, rcol in acc.new_root_cols.items():
        bit = 1 << len(root_order)
        rcol._bit = bit
        root_cols[cname] = rcol
        root_order.append(cname)
        root_bits[cname] = bit
    base_names = root_meta.base_col_names
    variants_map = {**root_meta.variants, variant: vcls}
    own_map = {
        **root_meta.variant_own_cols,
        variant: tuple(c for c in own_cols if c not in base_names),
    }
    req_map = {
        **root_meta.variant_required_cols,
        variant: tuple(c for c in own_required if c not in base_names),
    }
    new_root_meta = set_table_meta(
        root,
        replace(
            root_meta,
            columns=root_cols,
            column_order=tuple(root_order),
            col_bits=root_bits,
            resolved_fks=_merge_unique_fks(root_meta.resolved_fks, acc.new_fks),
            logical_fks=_merge_unique_fks(root_meta.logical_fks, acc.new_logical_fks),
            resolved_indexes=_merge_unique_indexes(root_meta.resolved_indexes, acc.new_indexes),
            resolved_checks=(*root_meta.resolved_checks, *v_checks),
            variants=variants_map,
            variant_own_cols=own_map,
            variant_required_cols=req_map,
        ),
        (
            "columns",
            "column_order",
            "col_bits",
            "resolved_fks",
            "logical_fks",
            "resolved_indexes",
            "resolved_checks",
            "variants",
            "variant_own_cols",
            "variant_required_cols",
        ),
    )
    for var_cls in variants_map.values():
        set_table_meta(
            var_cls,
            replace(
                table_info(var_cls),
                pk_order=new_root_meta.pk_order,
                inheritance=new_root_meta.inheritance,
                resolved_fks=new_root_meta.resolved_fks,
                logical_fks=new_root_meta.logical_fks,
                resolved_uniques=new_root_meta.resolved_uniques,
                resolved_indexes=new_root_meta.resolved_indexes,
                resolved_temporal=new_root_meta.resolved_temporal,
                resolved_excludes=new_root_meta.resolved_excludes,
                resolved_checks=new_root_meta.resolved_checks,
                partition_by=new_root_meta.partition_by,
                external_partition=new_root_meta.external_partition,
                extensions=new_root_meta.extensions,
                unlogged=new_root_meta.unlogged,
                optimistic_lock=new_root_meta.optimistic_lock,
                read_only=new_root_meta.read_only,
                temp_mode=new_root_meta.temp_mode,
            ),
        )


__all__ = [
    "build_sti_inheritance_checks",
    "commit_sti_variant",
    "validate_sti_variant_setup",
]
