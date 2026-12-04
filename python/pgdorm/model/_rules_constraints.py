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
    Generated,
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
    collect_inline_fks,
    invoke_table_hook,
    register_constraint_name,
    resolve_col_ref,
    resolve_generated_columns,
    resolve_self_fks,
    validate_partition_by,
    validate_table_fk_type_table,
    validate_unique_nulls,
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

    @classmethod
    def __constraints__(cls) -> Sequence[TableConstraint]: ...

    @classmethod
    def __generated__(cls) -> Sequence[Generated]: ...


class InheritanceTableCls[TableClsT: TableRef](SchemaTableCls, Protocol):
    __pg_frozen__: bool
    __pg_inheritance__: InheritanceInfo[TableClsT]
    __pg_variants__: dict[Enum, TableClsT]
    __pg_variant_own_cols__: dict[Enum, tuple[str, ...]]
    __pg_variant_required_cols__: dict[Enum, tuple[str, ...]]
    __pg_cti_variants__: dict[Enum, TableClsT]


def _register_constraint_name(cls: SchemaTableCls, cname: str, seen: set[str]) -> None:
    register_constraint_name(cls.__name__, cls.__pg_table__, cname, seen)


def _resolve_foreign_key_constraint(
    cls: SchemaTableCls,
    constraint: ForeignKey,
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedForeignKey:
    local_cols = tuple(resolve_ref(r) for r in constraint.local_refs)
    fk_ref_cols = constraint.ref_cols
    if not fk_ref_cols or len(local_cols) != len(fk_ref_cols):
        raise ValueError("ForeignKey requires matching non-empty local and referenced columns")
    for rc in fk_ref_cols:
        if not isinstance(rc, ColBase):
            raise TypeError(
                f"ForeignKey referenced columns must be Col descriptors, got {type(rc).__name__}"
            )
    ref_owner: TableRef = fk_ref_cols[0].owner
    ref_cols = tuple(c.name for c in fk_ref_cols)
    validate_table_fk_type_table(
        cls.__name__, local_cols, constraint.local_refs[0], ref_owner, ref_cols
    )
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
    columns: dict[str, ColBase],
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
        if item.column not in columns:
            raise SchemaLintError(
                f"Index on {cls.__name__!r} references unknown column {item.column!r}"
            )
        return (
            item.column,
            canonical_index_order(
                desc=item.descending, nulls_first=item.nulls_first, nulls_last=item.nulls_last
            ),
        )
    return (resolve_ref(item), IndexOrder.ASC)


def _resolve_index_constraint(
    cls: SchemaTableCls,
    constraint: Index,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
    seen_index_names: set[str],
) -> ResolvedIndex:
    resolved = [_resolve_index_col(cls, r, columns, resolve_ref) for r in constraint.col_refs]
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
    nnd = validate_unique_nulls(
        cls.__name__,
        f"Index({', '.join(col_names)})",
        unique=constraint.unique,
        nullable=any(columns[c].nullable for c in col_names),
        nulls=constraint.nulls,
        guarded=constraint.where_sql is not None,
    )
    return ResolvedIndex(
        name=final_idx_name,
        columns=col_names,
        column_orders=column_orders,
        unique=constraint.unique,
        nulls_not_distinct=nnd,
        where_sql=constraint.where_sql,
    )


def resolve_generated(cls: SchemaTableCls, columns: dict[str, ColBase]) -> None:
    raw = invoke_table_hook(cls, "__generated__", cls.__generated__)
    resolve_generated_columns(cls.__name__, raw, columns)


def _apply_primary_key(
    refs: tuple[ColRefArg, ...],
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
    explicit_pk_order: list[str],
) -> None:
    for ref in refs:
        cname = resolve_ref(ref)
        columns[cname].primary_key = True
        if cname not in explicit_pk_order:
            explicit_pk_order.append(cname)


def resolve_constraints(cls: SchemaTableCls, columns: dict[str, ColBase], order: list[str]) -> None:
    def _resolve_ref(ref: ColRefArg) -> str:
        return resolve_col_ref(cls.__name__, ref, columns)

    resolved_fks = collect_inline_fks(cls.__pg_table__, columns, order)
    resolved_uniques: list[ResolvedUnique] = []
    resolved_temporal: list[ResolvedTemporal] = []
    seen_constraint_names: set[str] = set()
    seen_index_names: set[str] = set()

    for chk in cls.__pg_resolved_checks__:
        if chk.name is not None:  # pragma: no branch
            _register_constraint_name(cls, chk.name, seen_constraint_names)

    resolved_indexes = collect_inline_col_constraints(
        cls.__pg_table__, columns, order, seen_index_names
    )
    explicit_pk_order: list[str] = []
    raw_constraints = invoke_table_hook(cls, "__constraints__", cls.__constraints__)
    for constraint in raw_constraints:
        match constraint:
            case PrimaryKey(col_refs=refs):
                _apply_primary_key(refs, columns, _resolve_ref, explicit_pk_order)
            case Unique(col_refs=refs, nulls=u_nulls):
                ucols = tuple(_resolve_ref(r) for r in refs)
                nnd = validate_unique_nulls(
                    cls.__name__,
                    f"Unique({', '.join(ucols)})",
                    unique=True,
                    nullable=any(columns[c].nullable for c in ucols),
                    nulls=u_nulls,
                )
                uq_name = auto_uq_ident(cls.__pg_table__, ucols)
                _register_constraint_name(cls, uq_name, seen_constraint_names)
                resolved_uniques.append(
                    ResolvedUnique(name=uq_name, columns=ucols, nulls_not_distinct=nnd)
                )
            case Index():
                resolved_indexes.append(
                    _resolve_index_constraint(
                        cls, constraint, columns, _resolve_ref, seen_index_names
                    )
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
            case PartitionBy():
                cls.__pg_partition_by__ = validate_partition_by(
                    cls.__name__, cls.__pg_partition_by__, constraint, columns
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
