from collections.abc import Callable, Sequence
from enum import Enum
from typing import Protocol

from pgdorm.enums import IndexOrder, OnCommit, OnDelete
from pgdorm.model._auto_ident import (
    auto_ck_ident,
    auto_fk_ident,
    auto_ix_ident,
    auto_temporal_ident,
    auto_uq_ident,
)
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    Check,
    ColRefArg,
    ForeignKey,
    Index,
    IndexColArg,
    InheritanceInfo,
    PartitionBy,
    PrimaryKey,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    SetNull,
    TableConstraint,
    TemporalPrimaryKey,
    TemporalUnique,
    Unique,
    _IndexOrder,
    canonical_index_order,
)
from pgdorm.model._expr_ops import OrderSpec
from pgdorm.model._rules_inline import (
    collect_inline_col_constraints,
    register_constraint_name,
    resolve_self_fks,
)
from pgdorm.model._types import SchemaLintError, TableRef


class SchemaTableCls(Protocol):
    __name__: str
    __pg_schema__: str | None
    __pg_table__: str
    __pg_temp_mode__: OnCommit | None
    __pg_abstract__: bool
    __pg_read_only__: bool
    __pg_is_type_table__: bool
    __pg_type_enum__: type[Enum] | None
    __pg_type_seeds__: tuple[tuple[Enum, str], ...]
    __pg_columns__: dict[str, ColBase]
    __pg_column_order__: tuple[str, ...]
    __pg_own_columns__: tuple[str, ...]
    __pg_pk_order__: tuple[str, ...]
    __pg_preserved_constraints__: tuple[str, ...]
    __pg_resolved_fks__: tuple[ResolvedForeignKey, ...]
    __pg_resolved_uniques__: tuple[ResolvedUnique, ...]
    __pg_resolved_indexes__: tuple[ResolvedIndex, ...]
    __pg_resolved_temporal__: tuple[ResolvedTemporal, ...]
    __pg_resolved_checks__: list[ResolvedCheck]
    __pg_partition_by__: PartitionBy | None
    __constraints__: Sequence[TableConstraint]


class InheritanceTableCls[TableClsT: TableRef](SchemaTableCls, Protocol):
    __pg_frozen__: bool
    __pg_inheritance__: InheritanceInfo[TableClsT]
    __pg_variants__: dict[Enum, TableClsT]
    __pg_variant_own_cols__: dict[Enum, tuple[str, ...]]
    __pg_variant_required_cols__: dict[Enum, tuple[str, ...]]
    __pg_cti_variants__: dict[Enum, TableClsT]


def _resolve_col_ref(
    cls_name: str,
    ref: ColRefArg,
    columns: dict[str, ColBase],
    spec_id_to_name: dict[int, str],
) -> str:
    match ref:
        case str():
            name = ref
        case ColBase():
            name = ref.name
        case _ if id(ref) in spec_id_to_name:
            name = spec_id_to_name[id(ref)]
        case _:
            raise TypeError(f"Unrecognized column reference in constraint: {ref!r}")
    if name not in columns:
        raise SchemaLintError(f"Constraint on {cls_name!r} references unknown column {name!r}")
    return name


def _register_constraint_name(cls: SchemaTableCls, cname: str, seen: set[str]) -> None:
    register_constraint_name(cls.__name__, cls.__pg_table__, cname, seen)


def _resolve_foreign_key_constraint(
    cls: SchemaTableCls,
    constraint: ForeignKey,
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedForeignKey:
    local_cols = tuple(resolve_ref(r) for r in constraint.local_refs)
    fk_ref_cols = constraint.ref_cols
    if not fk_ref_cols:
        raise ValueError("ForeignKey requires referenced columns")
    if len(local_cols) != len(fk_ref_cols):
        raise ValueError("ForeignKey local and referenced column counts must match")
    first_ref = fk_ref_cols[0]
    if isinstance(first_ref, ColBase):
        ref_owner: TableRef = first_ref.owner
        ref_cols = tuple(c.name if isinstance(c, ColBase) else resolve_ref(c) for c in fk_ref_cols)
    else:
        ref_owner = cls
        ref_cols = tuple(resolve_ref(r) for r in fk_ref_cols)
    match constraint.on_delete:
        case SetNull(col_refs=sn_refs):
            on_del: OnDelete | None = OnDelete.SET_NULL
            on_del_cols: tuple[str, ...] = tuple(resolve_ref(r) for r in sn_refs)
        case _:
            on_del = constraint.on_delete
            on_del_cols = ()
    return ResolvedForeignKey(
        name=auto_fk_ident(cls.__pg_table__, local_cols, ref_owner.__pg_table__, ref_cols),
        columns=local_cols,
        ref_schema=ref_owner.__pg_schema__,
        ref_table=ref_owner.__pg_table__,
        ref_columns=ref_cols,
        on_delete=on_del,
        on_delete_columns=on_del_cols,
        auto_index=constraint.auto_index,
        deferrable=constraint.deferrable,
        initially_deferred=constraint.initially_deferred,
    )


def _resolve_index_col(
    cls: SchemaTableCls,
    item: IndexColArg,
    resolve_ref: Callable[[ColRefArg], str],
) -> tuple[str, IndexOrder]:
    if isinstance(item, _IndexOrder):
        return (
            resolve_ref(item.col_ref),
            canonical_index_order(
                desc=item.desc, nulls_first=item.nulls_first, nulls_last=item.nulls_last
            ),
        )
    if isinstance(item, OrderSpec):
        if not item.column:
            raise SchemaLintError(
                f"Index on table {cls.__name__!r} only accepts column references in OrderSpec."
            )
        return (
            resolve_ref(item.column),
            canonical_index_order(
                desc=item.descending, nulls_first=item.nulls_first, nulls_last=item.nulls_last
            ),
        )
    return (resolve_ref(item), IndexOrder.ASC)


def _resolve_index_constraint(
    cls: SchemaTableCls,
    constraint: Index,
    resolve_ref: Callable[[ColRefArg], str],
    seen_index_names: set[str],
) -> ResolvedIndex:
    resolved = [_resolve_index_col(cls, r, resolve_ref) for r in constraint.col_refs]
    col_names = tuple(c for c, _ in resolved)
    orders = tuple(o for _, o in resolved)
    column_orders = orders if any(orders) else ()
    final_idx_name = auto_ix_ident(
        cls.__pg_table__,
        col_names,
        column_orders,
        unique=constraint.unique,
        where_sql=constraint.where_sql,
    )
    if final_idx_name in seen_index_names:
        raise SchemaLintError(
            f"Duplicate index name {final_idx_name!r} on table {cls.__name__!r} "
            f"({cls.__pg_table__!r})."
        )
    seen_index_names.add(final_idx_name)
    return ResolvedIndex(
        name=final_idx_name,
        columns=col_names,
        column_orders=column_orders,
        unique=constraint.unique,
        where_sql=constraint.where_sql,
    )


def _collect_inline_fks(
    table_name: str, columns: dict[str, ColBase], order: list[str]
) -> list[ResolvedForeignKey]:
    return [
        ResolvedForeignKey(
            name=auto_fk_ident(table_name, (c.name,), c.fk.ref_table, (c.fk.ref_column,)),
            columns=(c.name,),
            ref_schema=c.fk.ref_schema,
            ref_table=c.fk.ref_table,
            ref_columns=(c.fk.ref_column,),
            on_delete=c.fk.on_delete,
            auto_index=c.fk.auto_index,
            deferrable=c.fk.deferrable,
            initially_deferred=c.fk.initially_deferred,
        )
        for col_name in order
        if (c := columns[col_name]).fk is not None
    ]


def resolve_constraints(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    order: list[str],
    spec_id_to_name: dict[int, str],
) -> None:
    def _resolve_ref(ref: ColRefArg) -> str:
        return _resolve_col_ref(cls.__name__, ref, columns, spec_id_to_name)

    resolved_fks = _collect_inline_fks(cls.__pg_table__, columns, order)
    resolved_uniques: list[ResolvedUnique] = []
    resolved_temporal: list[ResolvedTemporal] = []
    seen_constraint_names: set[str] = set()
    seen_index_names: set[str] = set()

    for chk in cls.__pg_resolved_checks__:
        if chk.name is not None:  # pragma: no branch
            _register_constraint_name(cls, chk.name, seen_constraint_names)

    resolved_indexes = collect_inline_col_constraints(
        cls.__name__,
        cls.__pg_table__,
        columns,
        order,
        cls.__pg_resolved_checks__,
        seen_constraint_names,
        seen_index_names,
    )

    explicit_pk_order: list[str] = []
    raw_constraints: Sequence[TableConstraint] = cls.__dict__.get("__constraints__", ())
    for constraint in raw_constraints:
        match constraint:
            case PrimaryKey(col_refs=refs):
                for ref in refs:
                    cname = _resolve_ref(ref)
                    columns[cname].primary_key = True
                    if cname not in explicit_pk_order:
                        explicit_pk_order.append(cname)
            case Unique(col_refs=refs):
                ucols = tuple(_resolve_ref(r) for r in refs)
                uq_name = auto_uq_ident(cls.__pg_table__, ucols)
                _register_constraint_name(cls, uq_name, seen_constraint_names)
                resolved_uniques.append(ResolvedUnique(name=uq_name, columns=ucols))
            case Index():
                resolved_indexes.append(
                    _resolve_index_constraint(cls, constraint, _resolve_ref, seen_index_names)
                )
            case Check(expr_sql=expr_sql):
                chk_name = auto_ck_ident(cls.__pg_table__, expr_sql)
                _register_constraint_name(cls, chk_name, seen_constraint_names)
                cls.__pg_resolved_checks__.append(ResolvedCheck(name=chk_name, expr_sql=expr_sql))
            case ForeignKey():
                rfk = _resolve_foreign_key_constraint(cls, constraint, _resolve_ref)
                assert rfk.name is not None
                _register_constraint_name(cls, rfk.name, seen_constraint_names)
                resolved_fks.append(rfk)
            case TemporalPrimaryKey(col_refs=refs) | TemporalUnique(col_refs=refs):
                names = tuple(_resolve_ref(ref) for ref in refs)
                is_pk = isinstance(constraint, TemporalPrimaryKey)
                t_name = auto_temporal_ident(cls.__pg_table__, names[:-1], names[-1], is_pk=is_pk)
                _register_constraint_name(cls, t_name, seen_constraint_names)
                resolved_temporal.append(
                    ResolvedTemporal(
                        name=t_name,
                        columns=names[:-1],
                        range_column=names[-1],
                        is_primary_key=is_pk,
                    )
                )
            case _:
                raise TypeError(f"Unsupported constraint: {constraint!r}")

    pk_order = (
        tuple(explicit_pk_order)
        if explicit_pk_order
        else tuple(n for n in order if columns[n].primary_key)
    )
    resolved_fks.extend(
        resolve_self_fks(
            cls.__name__,
            cls.__pg_table__,
            cls.__pg_schema__,
            columns,
            order,
            pk_order,
            seen_constraint_names,
        )
    )
    cls.__pg_pk_order__ = pk_order
    cls.__pg_resolved_fks__ = tuple(resolved_fks)
    cls.__pg_resolved_uniques__ = tuple(resolved_uniques)
    cls.__pg_resolved_indexes__ = tuple(resolved_indexes)
    cls.__pg_resolved_temporal__ = tuple(resolved_temporal)


def _is_leftmost_prefix(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    return len(needle) <= len(haystack) and haystack[: len(needle)] == needle


def resolve_table_index_names(cls: SchemaTableCls) -> tuple[str, ...]:
    """Return explicit + uncovered auto-FK index names for schema-wide collision detection."""
    names: list[str] = [idx.name for idx in cls.__pg_resolved_indexes__]
    covered: list[tuple[str, ...]] = []
    pk_cols = tuple(n for n in cls.__pg_own_columns__ if cls.__pg_columns__[n].primary_key)
    if pk_cols:
        covered.append(pk_cols)
    covered.extend((n,) for n in cls.__pg_own_columns__ if cls.__pg_columns__[n].unique)
    covered.extend(uq.columns for uq in cls.__pg_resolved_uniques__)
    covered.extend(idx.columns for idx in cls.__pg_resolved_indexes__ if idx.where_sql is None)

    added_fk_prefixes: list[tuple[str, ...]] = []
    for fk in cls.__pg_resolved_fks__:
        if not fk.auto_index or not fk.columns:
            continue
        if any(_is_leftmost_prefix(fk.columns, c) for c in (*covered, *added_fk_prefixes)):
            continue
        col0 = fk.columns[0]
        where_sql = (
            f'"{col0.replace('"', '""')}" IS NOT NULL'
            if len(fk.columns) == 1 and cls.__pg_columns__[col0].nullable
            else None
        )
        names.append(auto_ix_ident(cls.__pg_table__, fk.columns, where_sql=where_sql))
        added_fk_prefixes.append(fk.columns)
    return tuple(names)
