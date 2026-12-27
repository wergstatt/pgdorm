"""Single-Table Inheritance (STI) variant registration, rollback safety, and CHECK synthesis."""

from dataclasses import dataclass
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
    DiscriminatedRootInfo,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Index,
    PartitionBy,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    TableConstraint,
    TemporalUnique,
    Unique,
    _resolve_target_owner_and_col,
    _validate_fk_col_type,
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
    inh: DiscriminatedRootInfo | None = getattr(root_cls, "__pg_inheritance__", None)
    variants: dict[Enum, type[object]] = getattr(root_cls, "__pg_variants__", {})
    if inh is None or not variants:
        return ()
    q_disc = quote_ident(inh.discriminator_col)
    own_cols_map: dict[Enum, tuple[str, ...]] = getattr(root_cls, "__pg_variant_own_cols__", {})
    req_cols_map: dict[Enum, tuple[str, ...]] = getattr(
        root_cls, "__pg_variant_required_cols__", {}
    )
    all_variant_cols = list(dict.fromkeys(c for cols_t in own_cols_map.values() for c in cols_t))

    tbl_name = str(getattr(root_cls, "__pg_table__", ""))
    checks: list[ResolvedCheck] = []
    variant_vals: list[int] = []
    for member in variants:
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
    inh: DiscriminatedRootInfo | None = getattr(root, "__pg_inheritance__", None)
    if inh is None:
        raise SchemaLintError(
            f"{cls_name}: parent {root.__name__} must declare a pg.discriminator(...) column "
            "for Single-Table Inheritance."
        )
    if getattr(root, "__pg_frozen__", False):
        raise SchemaLintError(
            f"{cls_name}: cannot register STI variant on already-frozen table {root.__name__}."
        )
    if not isinstance(variant, inh.type_table):
        raise SchemaLintError(
            f"{cls_name}: variant={variant!r} must be a member of {inh.type_table.__name__}."
        )
    if variant in getattr(root, "__pg_variants__", {}):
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
    if existing.owner is root and existing.name in getattr(root, "__pg_base_col_names__", set()):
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
    root_cols: dict[str, ColBase] = getattr(root, "__pg_columns__", {})
    existing = root_cols.get(cname)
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
    lcols = tuple(c.name for c in item.local_refs)
    rcols = tuple(c.name for c in item.ref_cols)
    ref_schema = getattr(ref_owner, "__pg_schema__", None)
    ref_table = str(getattr(ref_owner, "__pg_table__", ""))
    on_del = item.on_delete if isinstance(item.on_delete, OnDelete) else OnDelete.SET_NULL
    return ResolvedForeignKey(
        name=auto_fk_ident(tbl_name, lcols, ref_table, rcols, ref_schema=ref_schema),
        columns=lcols,
        ref_schema=ref_schema,
        ref_table=ref_table,
        ref_columns=rcols,
        on_delete=on_del,
        auto_index=item.auto_index,
        enforced=item.enforced,
    )


def _collect_variant_constraints(
    vcls: type[object], root: type[object], disc_col: str, disc_val: int
) -> tuple[list[ResolvedCheck], list[ResolvedIndex], list[ResolvedForeignKey]]:
    tbl_name = str(getattr(root, "__pg_table__", ""))
    checks: list[ResolvedCheck] = []
    indexes: list[ResolvedIndex] = []
    fks: list[ResolvedForeignKey] = []
    constraints_fn = getattr(vcls, "__constraints__", None)
    raw_constraints = constraints_fn() if callable(constraints_fn) else ()
    for item in raw_constraints:
        if isinstance(item, (TemporalUnique, PartitionBy, ExternalPartition, Exclude)):
            raise SchemaLintError(
                f"STI variant {vcls.__name__} cannot declare {type(item).__name__}."
            )
        if isinstance(item, Check):
            sql = f"{disc_col} <> {disc_val} OR ({item.expr_sql})"
            checks.append(ResolvedCheck(name=auto_ck_ident(tbl_name, sql), expr_sql=sql))
        elif isinstance(item, Unique):
            cnames = tuple(c.name for c in item.col_refs)
            where_sql = f"{disc_col} = {disc_val}"
            ix_name = auto_ix_ident(tbl_name, cnames, where_sql=where_sql, unique=True)
            indexes.append(
                ResolvedIndex(name=ix_name, columns=cnames, unique=True, where_sql=where_sql)
            )
        elif isinstance(item, Index):
            indexes.append(_resolve_variant_index(tbl_name, item, disc_col, disc_val))
        elif isinstance(item, ForeignKey):
            fks.append(_resolve_variant_fk(tbl_name, item))
        elif not isinstance(item, TableConstraint):
            raise TypeError(f"Unsupported constraint {item!r} on STI variant {vcls.__name__}")
    return checks, indexes, fks


def commit_sti_variant(
    vcls: type[object],
    root: type[object],
    variant: object,
    own_cols: dict[str, ColBase],
    own_required: list[str],
) -> None:
    """Atomically validate and register an STI variant onto `root` (zero partial leakage)."""
    inh: DiscriminatedRootInfo = getattr(root, "__pg_inheritance__")  # noqa: B009
    disc_val = int(variant.value) if isinstance(variant, Enum) else int(str(variant))
    acc = _VariantMergeAcc(
        tbl_name=str(getattr(root, "__pg_table__", "")),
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
            ref_cols: dict[str, ColBase] = getattr(ref_owner, "__pg_columns__", {})
            ref_col = ref_cols.get(vcol.fk.ref_column, ref_col)
            _validate_fk_col_type(root, vcol, ref_owner, ref_col, is_logical=vcol.is_logical_fk)
        _merge_variant_col_onto_root(vcls.__name__, root, cname, vcol, acc)

    v_checks, v_indexes, v_fks = _collect_variant_constraints(
        vcls, root, acc.disc_col, acc.disc_val
    )
    acc.new_fks.extend(v_fks)
    acc.new_indexes.extend(v_indexes)

    root_cols: dict[str, ColBase] = getattr(root, "__pg_columns__", {})
    root_order: list[str] = list(getattr(root, "__pg_column_order__", ()))
    root_bits: dict[str, int] = getattr(root, "__pg_col_bits__", {})
    for cname, rcol in acc.new_root_cols.items():
        bit = 1 << len(root_order)
        rcol._bit = bit
        root_cols[cname] = rcol
        root_order.append(cname)
        root_bits[cname] = bit
    type.__setattr__(root, "__pg_column_order__", tuple(root_order))
    _dedup_append_fks(root, "__pg_resolved_fks__", acc.new_fks)
    _dedup_append_fks(root, "__pg_logical_fks__", acc.new_logical_fks)
    _dedup_append_indexes(root, acc.new_indexes)
    if v_checks:
        prev_ck = tuple(getattr(root, "__pg_resolved_checks__", ()))
        type.__setattr__(root, "__pg_resolved_checks__", (*prev_ck, *v_checks))

    base_names: set[str] = getattr(root, "__pg_base_col_names__", set())
    variants_map: dict[object, type[object]] = getattr(root, "__pg_variants__", {})
    own_map: dict[object, tuple[str, ...]] = getattr(root, "__pg_variant_own_cols__", {})
    req_map: dict[object, tuple[str, ...]] = getattr(root, "__pg_variant_required_cols__", {})
    variants_map[variant] = vcls
    own_map[variant] = tuple(c for c in own_cols if c not in base_names)
    req_map[variant] = tuple(c for c in own_required if c not in base_names)


def _dedup_append_fks(root: type[object], attr: str, incoming: list[ResolvedForeignKey]) -> None:
    existing: list[ResolvedForeignKey] = list(getattr(root, attr, ()))
    seen = {(fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns) for fk in existing}
    for fk in incoming:
        key = (fk.columns, fk.ref_schema, fk.ref_table, fk.ref_columns)
        if key not in seen:
            seen.add(key)
            existing.append(fk)
    setattr(root, attr, tuple(existing))


def _dedup_append_indexes(root: type[object], incoming: list[ResolvedIndex]) -> None:
    existing: list[ResolvedIndex] = list(getattr(root, "__pg_resolved_indexes__", ()))
    seen = {ix.name for ix in existing}
    for ix in incoming:
        if ix.name not in seen:
            seen.add(ix.name)
            existing.append(ix)
    type.__setattr__(root, "__pg_resolved_indexes__", tuple(existing))


__all__ = [
    "build_sti_inheritance_checks",
    "commit_sti_variant",
    "validate_sti_variant_setup",
]
