"""Table constraint, index, exclude, partition, and extension resolution."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.model._expr import (
    MAX_PG_IDENT_BYTES,
    Extension,
    IndexAccessMethod,
    InfixOpBase,
    SchemaLintError,
    auto_ck_ident,
    auto_ex_ident,
    auto_ix_ident,
    auto_temporal_ident,
    auto_uq_ident,
    is_range_pg_type,
    to_ddl_sql,
)
from pgdorm.model._fields import ColBase
from pgdorm.model._rules._constraints import (
    Check,
    Exclude,
    ForeignKey,
    Index,
    IndexCol,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
)
from pgdorm.model._rules._ext import (
    check_duplicate_names,
    finalize_partition_and_pk,
    inline_index_using,
)
from pgdorm.model._rules._fk_lint import (
    check_col_owner,
    check_nullable_unique,
    derive_auto_fk_indexes,
    merge_extensions,
    reject_virtual_col,
    reject_virtual_in_expr,
    resolve_col_fk,
    resolve_table_fk,
)
from pgdorm.model._rules._ir import (
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
)
from pgdorm.model._rules._partitions import ExternalPartition, PartitionBy, TableConstraint
from pgdorm.model._rules._rbac import Policy
from pgdorm.model._rules._table_info import (
    RESOLVED_CONSTRAINT_SYNC_FIELDS,
    collect_inherited_items,
    set_table_meta,
    table_info,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexKeyParts:
    cols: tuple[str, ...]
    col_objs: tuple[ColBase, ...]
    orders: tuple[IndexOrder, ...]
    opclasses: tuple[str | None, ...]
    exprs: tuple[str | None, ...]


class _ResolveBag:
    __slots__ = (
        "checks",
        "excludes",
        "ext_part",
        "exts",
        "fks",
        "indexes",
        "logical_fks",
        "part_by",
        "temporals",
        "uniques",
    )

    def __init__(self) -> None:
        self.fks: list[ResolvedForeignKey] = []
        self.logical_fks: list[ResolvedForeignKey] = []
        self.uniques: list[ResolvedUnique] = []
        self.indexes: list[ResolvedIndex] = []
        self.temporals: list[ResolvedTemporal] = []
        self.excludes: list[ResolvedExclude] = []
        self.checks: list[ResolvedCheck] = []
        self.exts: list[Extension] = []
        self.part_by: PartitionBy | None = None
        self.ext_part: ExternalPartition | None = None


def _resolve_inline_cols(
    cls: type[object],
    cols: dict[str, ColBase],
    col_order: list[str],
    tbl_name: str,
    bag: _ResolveBag,
) -> None:
    pk_cols = [cols[c] for c in col_order if cols[c].primary_key]
    for cname in col_order:
        col = cols[cname]
        if col.extension is not None:
            bag.exts.append(col.extension)
        if col.pg_type.count("[]") >= 2:
            dims = col.pg_type.count("[]")
            ck_name = f"ck_{tbl_name}_{cname}_ndims"[:MAX_PG_IDENT_BYTES]
            bag.checks.append(
                ResolvedCheck(name=ck_name, expr_sql=f"array_ndims({cname}) = {dims}")
            )
        if col.unique:
            reject_virtual_col(col, context="UNIQUE constraint")
            check_nullable_unique(cls, (col,), col.nulls)
        if col.index:
            reject_virtual_col(col, context="inline index")
            using = inline_index_using(col)
            ix_name = auto_ix_ident(tbl_name, (cname,), using=str(using))
            bag.indexes.append(ResolvedIndex(name=ix_name, columns=(cname,), using=using))
        rfk, lfk = resolve_col_fk(cls, col, cols, pk_cols, tbl_name)
        if rfk is not None:
            bag.fks.append(rfk)
        if lfk is not None:
            bag.logical_fks.append(lfk)


def _extract_index_key_parts(
    cls: type[object], item: Index, cols: dict[str, ColBase]
) -> _IndexKeyParts:
    key_cols: list[str] = []
    key_col_objs: list[ColBase] = []
    orders: list[IndexOrder] = []
    opclasses: list[str | None] = []
    exprs: list[str | None] = []
    for ref in item.col_refs:
        target = ref.target if isinstance(ref, IndexCol) else ref
        order = ref.order if isinstance(ref, IndexCol) else IndexOrder.ASC
        oc = ref.opclass if isinstance(ref, IndexCol) else None
        if isinstance(target, ColBase):
            check_col_owner(cls, target, context="pg.Index")
            reject_virtual_col(cols[target.name], context="Index")
            key_cols.append(target.name)
            key_col_objs.append(cols[target.name])
            exprs.append(None)
        else:
            node = target._as_expr_node()
            reject_virtual_in_expr(node, cols, context="expression Index")
            expr_sql = to_ddl_sql(node)
            key_cols.append(expr_sql)
            exprs.append(expr_sql)
        orders.append(order)
        opclasses.append(oc)
    return _IndexKeyParts(
        cols=tuple(key_cols),
        col_objs=tuple(key_col_objs),
        orders=tuple(orders),
        opclasses=tuple(opclasses),
        exprs=tuple(exprs),
    )


def _validate_resolved_include(
    cls: type[object],
    include_refs: tuple[ColBase, ...],
    cols: dict[str, ColBase],
    key_col_set: set[str],
) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for inc in include_refs:
        check_col_owner(cls, inc, context="pg.Index include=")
        reject_virtual_col(cols[inc.name], context="Index include=")
        if inc.name in key_col_set:
            raise SchemaLintError(
                f"{cls.__name__}: Index include column '{inc.name}' overlaps with index key."
            )
        if inc.name in seen:
            raise SchemaLintError(
                f"{cls.__name__}: duplicate include column '{inc.name}' in pg.Index."
            )
        seen.add(inc.name)
        out.append(inc.name)
    return tuple(out)


def _resolve_index_item(
    cls: type[object],
    item: Index,
    cols: dict[str, ColBase],
    tbl_name: str,
    exts: list[Extension],
) -> ResolvedIndex:
    if isinstance(item.using, IndexAccessMethod) and item.using.extension is not None:
        exts.append(item.using.extension)
    reject_virtual_in_expr(item.where_expr, cols, context="partial Index where=")
    parts = _extract_index_key_parts(cls, item, cols)
    inc_names = _validate_resolved_include(cls, item.include_refs, cols, set(parts.cols))
    nnd = False
    if item.unique and len(parts.col_objs) == len(parts.cols) and parts.col_objs:
        nnd = check_nullable_unique(cls, parts.col_objs, item.nulls, where_expr=item.where_expr)
    has_orders = any(o is not IndexOrder.ASC for o in parts.orders)
    has_ops = any(o is not None for o in parts.opclasses)
    has_exprs = any(e is not None for e in parts.exprs)
    using_val: IndexMethod | str = (
        item.using.name if isinstance(item.using, IndexAccessMethod) else item.using
    )
    ix_name = item.name or auto_ix_ident(
        tbl_name,
        parts.cols,
        where_sql=item.where_sql,
        unique=item.unique,
        using=str(using_val),
        opclasses=parts.opclasses if has_ops else (),
        include=inc_names,
        column_orders=tuple(o.value for o in parts.orders) if has_orders else (),
    )
    return ResolvedIndex(
        name=ix_name,
        columns=parts.cols,
        unique=item.unique,
        nulls_not_distinct=nnd,
        using=using_val,
        where_sql=item.where_sql,
        where_expr=item.where_expr,
        column_orders=parts.orders if has_orders else (),
        opclasses=parts.opclasses if has_ops else (),
        exprs=parts.exprs if has_exprs else (),
        include=inc_names,
        storage_params=item.storage_params,
    )


def _resolve_exclude_item(
    cls: type[object],
    item: Exclude,
    cols: dict[str, ColBase],
    tbl_name: str,
    exts: list[Extension],
) -> ResolvedExclude:
    if isinstance(item.using, IndexAccessMethod) and item.using.extension is not None:
        exts.append(item.using.extension)
    reject_virtual_in_expr(item.where_expr, cols, context="Exclude where=")
    elems: list[tuple[str, str]] = []
    for c, op in item.elements:
        check_col_owner(cls, c, context="pg.Exclude")
        reject_virtual_col(cols[c.name], context="Exclude")
        if isinstance(op, InfixOpBase):
            if op.extension is not None:
                exts.append(op.extension)
            elems.append((c.name, op.symbol))
        else:
            elems.append((c.name, op))
    using_val: IndexMethod | str = (
        item.using.name if isinstance(item.using, IndexAccessMethod) else item.using
    )
    ex_name = item.name or auto_ex_ident(tbl_name, str(using_val), elems, item.where_sql)
    return ResolvedExclude(
        name=ex_name,
        using=using_val,
        elements=tuple(elems),
        where_sql=item.where_sql,
        where_expr=item.where_expr,
    )


def _resolve_unique_item(
    cls: type[object], item: Unique, cols: dict[str, ColBase], tbl_name: str
) -> ResolvedUnique:
    col_objs: list[ColBase] = []
    for c in item.col_refs:
        check_col_owner(cls, c, context="pg.Unique")
        reject_virtual_col(cols[c.name], context="Unique")
        col_objs.append(cols[c.name])
    nnd = check_nullable_unique(cls, col_objs, item.nulls)
    cnames = tuple(c.name for c in col_objs)
    return ResolvedUnique(
        name=item.name or auto_uq_ident(tbl_name, cnames, nulls_not_distinct=nnd),
        columns=cnames,
        nulls_not_distinct=nnd,
    )


def _resolve_temporal_item(
    cls: type[object], item: TemporalUnique, cols: dict[str, ColBase], tbl_name: str
) -> ResolvedTemporal:
    for c in item.col_refs:
        check_col_owner(cls, c, context="pg.TemporalUnique")
        reject_virtual_col(cols[c.name], context="TemporalUnique")
    rcol = item.col_refs[-1].name
    if not is_range_pg_type(cols[rcol].pg_type):
        raise SchemaLintError(
            f"{cls.__name__}: TemporalUnique trailing column '{rcol}' "
            "requires a PostgreSQL range type."
        )
    kcols = tuple(c.name for c in item.col_refs[:-1])
    return ResolvedTemporal(
        name=item.name or auto_temporal_ident(tbl_name, kcols, rcol, is_pk=False),
        columns=kcols,
        range_column=rcol,
        is_primary_key=False,
    )


def _apply_partition_by(
    cls: type[object], item: PartitionBy, cols: dict[str, ColBase], bag: _ResolveBag
) -> None:
    if bag.ext_part is not None:
        raise SchemaLintError(f"{cls.__name__}: cannot combine PartitionBy and ExternalPartition.")
    if bag.part_by is not None:
        raise SchemaLintError(f"{cls.__name__}: duplicate PartitionBy declaration.")
    for c_ref in item.col_refs:
        if c_ref.owner is not cls and not issubclass(cls, c_ref.owner):
            raise SchemaLintError(
                f"{cls.__name__}: PartitionBy references unknown column {c_ref.name!r} "
                f"(belongs to {c_ref.owner.__name__})."
            )
    for cname in item.columns:
        if cname not in cols:
            raise SchemaLintError(
                f"{cls.__name__}: PartitionBy references unknown column {cname!r}."
            )
    if table_info(cls).unlogged:
        raise SchemaLintError(f"{cls.__name__}: unlogged=True cannot be combined with PartitionBy.")
    bag.part_by = item


def _apply_external_partition(
    cls: type[object], item: ExternalPartition, cols: dict[str, ColBase], bag: _ResolveBag
) -> None:
    if bag.part_by is not None or bag.ext_part is not None:
        raise SchemaLintError(
            f"{cls.__name__}: multiple PartitionBy/ExternalPartition declarations are forbidden."
        )
    for cname in item.columns:
        if cname not in cols:
            raise SchemaLintError(
                f"{cls.__name__}: ExternalPartition references unknown column {cname!r}."
            )
    if table_info(cls).unlogged:
        raise SchemaLintError(
            f"{cls.__name__}: unlogged=True cannot be combined with ExternalPartition."
        )
    bag.exts.append(item.extension)
    bag.ext_part = item


def _apply_check_item(
    _cls: type[object], item: Check, _cols: dict[str, ColBase], tbl_name: str, bag: _ResolveBag
) -> None:
    ck_name = item.name or auto_ck_ident(tbl_name, item.expr_sql)
    bag.checks.append(
        ResolvedCheck(name=ck_name, expr_sql=item.expr_sql, enforced=item.enforced, expr=item.expr)
    )


def _apply_unique_item(
    cls: type[object], item: Unique, cols: dict[str, ColBase], tbl_name: str, bag: _ResolveBag
) -> None:
    bag.uniques.append(_resolve_unique_item(cls, item, cols, tbl_name))


def _apply_index_item(
    cls: type[object], item: Index, cols: dict[str, ColBase], tbl_name: str, bag: _ResolveBag
) -> None:
    bag.indexes.append(_resolve_index_item(cls, item, cols, tbl_name, bag.exts))


def _apply_fk_item(
    cls: type[object], item: ForeignKey, cols: dict[str, ColBase], tbl_name: str, bag: _ResolveBag
) -> None:
    bag.fks.append(resolve_table_fk(cls, item, cols, tbl_name))


def _apply_temporal_item(
    cls: type[object],
    item: TemporalUnique,
    cols: dict[str, ColBase],
    tbl_name: str,
    bag: _ResolveBag,
) -> None:
    bag.temporals.append(_resolve_temporal_item(cls, item, cols, tbl_name))


def _apply_exclude_item(
    cls: type[object], item: Exclude, cols: dict[str, ColBase], tbl_name: str, bag: _ResolveBag
) -> None:
    bag.excludes.append(_resolve_exclude_item(cls, item, cols, tbl_name, bag.exts))


def _apply_partition_by_item(
    cls: type[object],
    item: PartitionBy,
    cols: dict[str, ColBase],
    _tbl_name: str,
    bag: _ResolveBag,
) -> None:
    _apply_partition_by(cls, item, cols, bag)


def _apply_external_partition_item(
    cls: type[object],
    item: ExternalPartition,
    cols: dict[str, ColBase],
    _tbl_name: str,
    bag: _ResolveBag,
) -> None:
    _apply_external_partition(cls, item, cols, bag)


_CONSTRAINT_RESOLVERS: dict[type[object], Callable[..., None]] = {
    Check: _apply_check_item,
    Unique: _apply_unique_item,
    Index: _apply_index_item,
    ForeignKey: _apply_fk_item,
    TemporalForeignKey: _apply_fk_item,
    TemporalUnique: _apply_temporal_item,
    Exclude: _apply_exclude_item,
    PartitionBy: _apply_partition_by_item,
    ExternalPartition: _apply_external_partition_item,
}


def _dispatch_constraint(
    cls: type[object],
    item: object,
    cols: dict[str, ColBase],
    tbl_name: str,
    bag: _ResolveBag,
) -> None:
    resolver = _CONSTRAINT_RESOLVERS.get(type(item))
    if resolver is not None:
        resolver(cls, item, cols, tbl_name, bag)


def _check_duplicates(cls: type[object], bag: _ResolveBag) -> None:
    con_names = (
        *(fk.name for fk in bag.fks if fk.name),
        *(u.name for u in bag.uniques),
        *(t.name for t in bag.temporals),
        *(e.name for e in bag.excludes),
        *(c.name for c in bag.checks),
    )
    check_duplicate_names(cls, con_names, bag.indexes)


def _apply_inline_partition_strategies(
    cls: type[object],
    cols: dict[str, ColBase],
    col_order: list[str],
    bag: _ResolveBag,
) -> None:
    inline = [
        (cname, strat)
        for cname in col_order
        if (strat := cols[cname].partition_strategy) is not None
    ]
    if not inline:
        return
    if len(inline) > 1:
        raise SchemaLintError(
            f"{cls.__name__}: multiple inline pg.partition_key(strategy=...) declarations "
            "are forbidden; use pg.PartitionBy(...) in __constraints__() for composite keys."
        )
    cname, strat = inline[0]
    if bag.part_by is not None or bag.ext_part is not None:
        raise SchemaLintError(
            f"{cls.__name__}: cannot combine inline pg.partition_key(strategy=...) "
            "with PartitionBy or ExternalPartition in __constraints__()."
        )
    _apply_partition_by(
        cls,
        PartitionBy(strategy=strat, columns=(cname,), col_refs=(cols[cname],)),
        cols,
        bag,
    )


def _constraint_item_key(item: object) -> object | None:
    return item._dedup_key() if isinstance(item, TableConstraint) else None


def collect_inherited_constraints(
    cls: type[object], *, stop_mro: frozenset[type[object]] = frozenset()
) -> tuple[object, ...]:
    """Collect `__constraints__()` across `cls.__mro__`, deduplicating `super()` calls."""
    return collect_inherited_items(cls, "__constraints__", _constraint_item_key, stop_mro=stop_mro)


def resolve_constraints(cls: type[object], cols: dict[str, ColBase], col_order: list[str]) -> None:
    """Resolve inline FKs/indexes, `__constraints__()`, partitions, auto-FK indexes, extensions."""
    tbl_name = table_info(cls).table
    bag = _ResolveBag()
    _resolve_inline_cols(cls, cols, col_order, tbl_name, bag)
    raw_constraints = collect_inherited_constraints(cls)
    for item in raw_constraints:
        if isinstance(item, Policy):
            raise SchemaLintError(
                f"{cls.__name__}: pg.Policy(...) cannot be returned from `__constraints__`; "
                "declare policies in `@classmethod def __policies__(cls)` instead."
            )
        if not isinstance(item, TableConstraint):
            raise TypeError(
                f"{cls.__name__}.__constraints__() returned unsupported object {item!r}"
            )
        _dispatch_constraint(cls, item, cols, tbl_name, bag)

    _apply_inline_partition_strategies(cls, cols, col_order, bag)
    part_cols = (
        bag.part_by.columns
        if bag.part_by is not None
        else (bag.ext_part.columns if bag.ext_part is not None else ())
    )
    finalize_partition_and_pk(cls, cols, col_order, part_cols)
    _check_duplicates(cls, bag)
    cur_meta = table_info(cls)
    derive_auto_fk_indexes(
        tbl_name, cols, cur_meta.pk_order, (*bag.fks, *bag.logical_fks), bag.uniques, bag.indexes
    )

    set_table_meta(
        cls,
        replace(
            cur_meta,
            resolved_fks=tuple(bag.fks),
            logical_fks=tuple(bag.logical_fks),
            resolved_uniques=tuple(bag.uniques),
            resolved_indexes=tuple(bag.indexes),
            resolved_temporal=tuple(bag.temporals),
            resolved_excludes=tuple(bag.excludes),
            resolved_checks=tuple(bag.checks),
            partition_by=bag.part_by,
            external_partition=bag.ext_part,
            extensions=merge_extensions(bag.exts),
        ),
        RESOLVED_CONSTRAINT_SYNC_FIELDS,
    )
