"""Index, EXCLUDE, and temporal UNIQUE resolution plus table index inspection."""

from collections.abc import Callable, Mapping, Sequence

from pgdorm._pgdorm import auto_fk_indexes, quote_ident
from pgdorm.enums import IndexMethod, IndexOrder
from pgdorm.model._auto_ident import (
    auto_ex_ident,
    auto_ix_ident,
    auto_temporal_ident,
    expr_slug,
)
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    ColRefArg,
    Exclude,
    Index,
    IndexColArg,
    TemporalUnique,
    _IndexOrder,
    canonical_index_order,
)
from pgdorm.model._expr import ExprBase
from pgdorm.model._ir_specs import (
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
)
from pgdorm.model._rules_columns import (
    SchemaTableCls,
    reject_virtual_generated_cols,
    validate_unique_nulls,
)
from pgdorm.model._types import (
    RANGE_PG_TYPE_NAMES,
    IndexAccessMethod,
    SchemaLintError,
)


def format_index_details(
    columns: Sequence[str],
    *,
    using: str = "btree",
    opclasses: Sequence[str | None] = (),
    include: Sequence[str] = (),
    where_sql: str | None = None,
) -> str:
    parts = [f"columns=({', '.join(columns)})", f"using={using}"]
    if any(oc is not None for oc in opclasses):
        parts.append(f"opclasses={tuple(opclasses)!r}")
    if include:
        parts.append(f"include=({', '.join(include)})")
    if where_sql is not None:
        parts.append(f"where={where_sql!r}")
    return ", ".join(parts)


def _resolve_index_col(
    cls: SchemaTableCls,
    item: IndexColArg,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> tuple[str, IndexOrder, str | None, str | None]:
    match item:
        case _IndexOrder(col_ref=ref, desc=d, nulls_first=nf, nulls_last=nl, opclass=oc):
            order = canonical_index_order(desc=d, nulls_first=nf, nulls_last=nl)
            if isinstance(ref, ExprBase):
                reject_virtual_generated_cols(
                    cls.__name__, "Index(expr)", ref._rust.referenced_columns(), columns
                )
                sql = ref._rust.to_ddl_sql()
                return (expr_slug(sql), order, sql, oc)
            return (resolve_ref(ref), order, None, oc)
        case ExprBase():
            reject_virtual_generated_cols(
                cls.__name__, "Index(expr)", item._rust.referenced_columns(), columns
            )
            sql = item._rust.to_ddl_sql()
            return (expr_slug(sql), IndexOrder.ASC, sql, None)
        case ColBase():
            return (resolve_ref(item), IndexOrder.ASC, None, None)
        case _:
            raise SchemaLintError(
                f"Index on table {cls.__name__!r} does not accept {type(item).__name__}; "
                "use Col, Expr, or pg.Index.asc/desc/col(...)."
            )


def _resolve_index_include(
    cls: SchemaTableCls,
    include_refs: Sequence[ColRefArg],
    key_cols: tuple[str, ...],
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> tuple[str, ...]:
    if not include_refs:
        return ()
    key_set = set(key_cols)
    seen: set[str] = set()
    out: list[str] = []
    for ref in include_refs:
        name = resolve_ref(ref)
        if name in key_set:
            raise SchemaLintError(
                f"{cls.__name__}.Index({', '.join(key_cols)}): include column {name!r} "
                "overlaps with index key columns."
            )
        if name in seen:
            raise SchemaLintError(
                f"{cls.__name__}.Index({', '.join(key_cols)}): duplicate include column {name!r}."
            )
        seen.add(name)
        out.append(name)
    reject_virtual_generated_cols(
        cls.__name__, f"Index({', '.join(key_cols)}, include=...)", out, columns
    )
    return tuple(out)


def resolve_index_constraint(
    cls: SchemaTableCls,
    constraint: Index,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
    seen_index_names: dict[str, str],
) -> ResolvedIndex:
    resolved = [_resolve_index_col(cls, r, columns, resolve_ref) for r in constraint.col_refs]
    col_names = tuple(c for c, _, _, _ in resolved)
    reject_virtual_generated_cols(
        cls.__name__, f"Index({', '.join(col_names)})", col_names, columns
    )
    reject_virtual_generated_cols(
        cls.__name__, f"Index({', '.join(col_names)}, where=...)", constraint.where_cols, columns
    )
    include_cols = _resolve_index_include(
        cls, constraint.include_refs, col_names, columns, resolve_ref
    )
    orders = tuple(o for _, o, _, _ in resolved)
    exprs_raw = tuple(e for _, _, e, _ in resolved)
    exprs = exprs_raw if any(e is not None for e in exprs_raw) else ()
    opclasses_raw = tuple(oc for _, _, _, oc in resolved)
    opclasses = opclasses_raw if any(oc is not None for oc in opclasses_raw) else ()
    column_orders = orders if any(orders) else ()
    using_val: IndexMethod | str = (
        constraint.using.name
        if isinstance(constraint.using, IndexAccessMethod)
        else constraint.using
    )
    final_idx_name = auto_ix_ident(
        cls.__pg_table__,
        col_names,
        column_orders,
        unique=constraint.unique,
        where_sql=constraint.where_sql,
        using=str(using_val),
        opclasses=opclasses,
    )
    details = format_index_details(
        col_names,
        using=str(using_val),
        opclasses=opclasses,
        include=include_cols,
        where_sql=constraint.where_sql,
    )
    if final_idx_name in seen_index_names:
        raise SchemaLintError(
            f"Duplicate index name {final_idx_name!r} on table {cls.__name__!r} "
            f"({cls.__pg_table__!r}): {details} collides with {seen_index_names[final_idx_name]}."
        )
    seen_index_names[final_idx_name] = details
    nnd = validate_unique_nulls(
        cls.__name__,
        f"Index({', '.join(col_names)})",
        unique=constraint.unique,
        nullable=any(columns[c].nullable for c in col_names if c in columns),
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
        using=using_val,
        opclasses=opclasses,
        include=include_cols,
        exprs=exprs,
        storage_params=constraint.storage_params,
    )


def resolve_temporal_unique(
    cls: SchemaTableCls,
    constraint: TemporalUnique,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedTemporal:
    names = tuple(resolve_ref(ref) for ref in constraint.col_refs)
    reject_virtual_generated_cols(
        cls.__name__, f"TemporalUnique({', '.join(names)})", names, columns
    )
    range_pg_type = columns[names[-1]].pg_type
    if range_pg_type not in RANGE_PG_TYPE_NAMES:
        raise SchemaLintError(
            f"TemporalUnique on {cls.__name__!r} requires a PostgreSQL range type on "
            f"its trailing column {names[-1]!r}, got {range_pg_type!r}."
        )
    return ResolvedTemporal(
        name=auto_temporal_ident(cls.__pg_table__, names[:-1], names[-1], is_pk=False),
        columns=names[:-1],
        range_column=names[-1],
        is_primary_key=False,
    )


def resolve_exclude_constraint(
    cls: SchemaTableCls,
    constraint: Exclude,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedExclude:
    resolved_els = tuple((resolve_ref(col_ref), op) for col_ref, op in constraint.elements)
    reject_virtual_generated_cols(
        cls.__name__,
        f"Exclude({', '.join(c for c, _ in resolved_els)})",
        tuple(c for c, _ in resolved_els),
        columns,
    )
    reject_virtual_generated_cols(
        cls.__name__,
        f"Exclude({', '.join(c for c, _ in resolved_els)}, where=...)",
        constraint.where_cols,
        columns,
    )
    using_val: IndexMethod | str = (
        constraint.using.name
        if isinstance(constraint.using, IndexAccessMethod)
        else constraint.using
    )
    ex_name = auto_ex_ident(cls.__pg_table__, str(using_val), resolved_els, constraint.where_sql)
    return ResolvedExclude(
        name=ex_name,
        using=using_val,
        elements=resolved_els,
        where_sql=constraint.where_sql,
        where_expr=constraint.where_expr,
    )


def leftmost_indexed_cols(
    columns: Mapping[str, ColBase],
    pk_order: Sequence[str],
    uniques: Sequence[ResolvedUnique],
    indexes: Sequence[ResolvedIndex],
    *,
    temporal: Sequence[ResolvedTemporal] = (),
    fks: Sequence[ResolvedForeignKey] = (),
    btree_only_non_partial: bool = False,
) -> set[str]:
    leading: set[str] = set(pk_order[:1])
    leading.update(c.name for c in columns.values() if c.unique)
    leading.update(uq.columns[0] for uq in uniques if uq.columns)
    leading.update(tc.columns[0] if tc.columns else tc.range_column for tc in temporal)
    if btree_only_non_partial:
        leading.update(
            idx.columns[0]
            for idx in indexes
            if idx.columns and idx.where_sql is None and str(idx.using) == "btree"
        )
    else:
        leading.update(
            idx.columns[0]
            for idx in indexes
            if idx.columns and not (idx.exprs and idx.exprs[0] is not None)
        )
    leading.update(rfk.columns[0] for rfk in fks if rfk.auto_index and rfk.columns)
    return leading


def append_logical_fk_auto_indexes(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    pk_order: tuple[str, ...],
    uniques: Sequence[ResolvedUnique],
    indexes: list[ResolvedIndex],
    seen_index_names: dict[str, str],
    logical_fks: Sequence[ResolvedForeignKey],
) -> None:
    if not logical_fks:
        return
    covered = leftmost_indexed_cols(
        columns,
        pk_order,
        uniques,
        indexes,
        btree_only_non_partial=True,
    )
    for lfk in logical_fks:
        col_name = lfk.columns[0]
        if not lfk.auto_index or col_name in covered:
            continue
        where_sql = f"{quote_ident(col_name)} IS NOT NULL" if columns[col_name].nullable else None
        idx_name = auto_ix_ident(cls.__pg_table__, (col_name,), where_sql=where_sql)
        if idx_name in seen_index_names:
            covered.add(col_name)
            continue
        seen_index_names[idx_name] = format_index_details((col_name,), where_sql=where_sql)
        indexes.append(ResolvedIndex(name=idx_name, columns=(col_name,), where_sql=where_sql))
        covered.add(col_name)


def all_table_indexes(cls: SchemaTableCls) -> list[ResolvedIndex]:
    """Return explicit + auto-FK indexes (from Rust `auto_fk_indexes`) for a concrete table."""
    out = list(cls.__pg_resolved_indexes__)
    if not cls.__pg_read_only__ and not cls.__pg_abstract__:
        out.extend(
            ResolvedIndex(name=name, columns=tuple(cols), where_sql=where_sql)
            for name, cols, where_sql in auto_fk_indexes(cls._to_ir_spec())
        )
    return out


def resolve_table_index_entries(cls: SchemaTableCls) -> tuple[tuple[str, str], ...]:
    """Return `(name, details)` pairs for explicit + auto-FK indexes for collision detection."""
    return tuple(
        (
            idx.name,
            format_index_details(
                idx.columns,
                using=str(idx.using),
                opclasses=idx.opclasses,
                include=idx.include,
                where_sql=idx.where_sql,
            ),
        )
        for idx in all_table_indexes(cls)
    )
