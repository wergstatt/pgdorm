"""Joined-table (CTI) subtype writes: ancestors join by primary key, and DELETE removes the root.

`UPDATE cleaning_task ... FROM task WHERE task.task_id = cleaning_task.task_id` lets filters and
RETURNING reach inherited columns. Deleting a subtype deletes its root row (`USING` the subtype),
so `ON DELETE CASCADE` removes every level and no orphaned ancestor row keeps a stale variant.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.model import (
    ColBase,
    CtiSubtypeInfo,
    Expr,
    ExprBase,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._by_name import (
    can_default_insert,
    default_insert_nulls,
    extract_plan_columns,
    extract_table_columns,
    is_col_omitted,
)
from pgdorm.query._compile_select import (
    and_filter,
    compile_select,
    compile_table_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compile_specs import (
    InsertCompileSpec,
    InsertManyCompileSpec,
    MergeAssignSpec,
    MergeClauseCompileSpec,
    MergeCompileSpec,
    MergeSourceCompileSpec,
    OnConflictCompileSpec,
    UpdateCompileSpec,
    UpdateSetSpec,
)
from pgdorm.query._cti import compile_cti_insert, compile_cti_insert_many, encode_insert_value
from pgdorm.query._cti_scope import column_qualifier, cti_ancestors, pairs_expr
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    Merge,
    MergeClause,
    MergeSelectSource,
    MergeUnnestSource,
    Update,
    touched_stamp_columns,
)
from pgdorm.query._insert_select import OnConflictSpec
from pgdorm.query._lateral import encode_from_tables
from pgdorm.query._select_cols import CurrvalRef, ReturningRefBase, UnsafeDmlError, UpdateValue


@dataclass(frozen=True, kw_only=True, slots=True)
class CtiDmlScope:
    target: type[Table]
    joined: tuple[type[Table], ...]
    links: Expr[bool]
    returning: tuple[ReturningRefBase, ...]


def _qualify_returning(
    tbl: type[Table], target: type[Table], refs: tuple[ReturningRefBase, ...]
) -> tuple[ReturningRefBase, ...]:
    out: list[ReturningRefBase] = []
    for ref in refs:
        if ref.table is not None:
            out.append(ref)
            continue
        in_tbl = ref.column in tbl.__pg_columns__
        owner = column_qualifier(tbl, None, ref.column) if in_tbl else tbl.__pg_table__
        if ref.kind == "col":
            out.append(replace(ref, table=owner) if in_tbl or ref.column == "xmin" else ref)
        elif owner != target.__pg_table__:
            raise QueryBuildError(
                f"RETURNING {ref.kind.upper()}.{ref.column} must name a column of "
                f"{target.__pg_table__!r}, the table this statement writes"
            )
        else:
            out.append(ref)
    return tuple(out)


def cti_dml_scope(
    tbl: type[Table], returning: tuple[ReturningRefBase, ...], *, delete: bool
) -> CtiDmlScope | None:
    """FROM/USING tables, primary-key links and qualified RETURNING for a subtype write."""
    levels = cti_ancestors(tbl)
    if not levels:
        return None
    sub_table = tbl.__pg_table__
    links = pairs_expr(tuple((sub_table, pk, anc.__pg_table__, pk) for anc, pk in levels))
    ancestors = tuple(anc for anc, _ in levels)
    target = ancestors[-1] if delete else tbl
    return CtiDmlScope(
        target=target,
        joined=(tbl, *ancestors[:-1]) if delete else ancestors,
        links=links,
        returning=_qualify_returning(tbl, target, returning),
    )


def cti_update[T: Table](
    stmt: Update[T], where: Expr[bool] | None
) -> tuple[Update[T], Expr[bool] | None]:
    tbl = stmt._table
    if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo):
        parent_name = tbl.__pg_inheritance__.parent.__name__
        own = set(tbl.__pg_own_columns__)
        parent_cols = [k for k, _ in stmt._sets if k not in own]
        if parent_cols:
            raise ValueError(
                f"Columns {parent_cols!r} are owned by parent table "
                f"{parent_name!r}; update them via pg.update({parent_name}) instead."
            )
    cti = cti_dml_scope(tbl, stmt._returning, delete=False)
    if cti is None:
        return stmt, where
    stmt = replace(stmt, _from_tables=(*cti.joined, *stmt._from_tables), _returning=cti.returning)
    return stmt, and_filter(cti.links, where)


def cti_delete[T: Table](
    stmt: Delete[T], where: Expr[bool] | None
) -> tuple[Delete[T], Expr[bool] | None, type[Table]]:
    cti = cti_dml_scope(stmt._table, stmt._returning, delete=True)
    if cti is None:
        return stmt, where, stmt._table
    stmt = replace(stmt, _using_tables=(*cti.joined, *stmt._using_tables), _returning=cti.returning)
    return stmt, and_filter(cti.links, where), cti.target


def _encode_set_pairs(
    tbl: type[Table], pairs: Sequence[tuple[str, UpdateValue]]
) -> list[UpdateSetSpec]:
    sets: list[UpdateSetSpec] = []
    for k, v in pairs:
        match v:
            case ParamRefBase():
                col = tbl.__pg_columns__[k]
                sets.append(
                    UpdateSetSpec(
                        column=k, expr=RustExpr.param_slot(v.name, v.pg_type or col.rust_pg_type)
                    )
                )
            case ExprBase():
                sets.append(UpdateSetSpec(column=k, expr=v._rust))
            case ColBase():
                sets.append(UpdateSetSpec(column=k, expr=v._rust_col()))
            case _:
                col = tbl.__pg_columns__[k]
                sets.append(
                    UpdateSetSpec(column=k, value=col._bind_value(v), pg_type=col.rust_pg_type)
                )
    sets.extend(
        UpdateSetSpec(column=n, expr=RustExpr.func("now", [])) for n in touched_stamp_columns(tbl)
    )
    return sets


def _compile_on_conflict(
    tbl: type[Table],
    spec: OnConflictSpec | None,
) -> OnConflictCompileSpec | None:
    if spec is None:
        return None
    return OnConflictCompileSpec(
        action=spec.action,
        target_columns=list(spec.target),
        sets=_encode_set_pairs(tbl, spec.sets) if spec.action == "do_update" else (),
        where_expr=spec.where._rust if spec.where is not None else None,
        lock=spec.lock,
    )


def _compile_merge_clause(tbl: type[Table], clause: MergeClause) -> MergeClauseCompileSpec:
    assigns = [
        MergeAssignSpec(target=tc, source_col=v)
        if isinstance(v, str)
        else MergeAssignSpec(target=tc, expr=v)
        for tc, v in clause.pairs
    ]
    touched = (
        list(touched_stamp_columns(tbl, skip={tc for tc, _ in clause.pairs}))
        if clause.action == "update"
        else []
    )
    return MergeClauseCompileSpec(
        kind=clause.kind,
        action=clause.action,
        condition=clause.condition,
        assignments=assigns,
        stamp_now_columns=touched,
    )


def compile_insert[T: Table](stmt: Insert[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo):
        return compile_cti_insert(stmt, search_path=search_path)
    inst = stmt._instance
    if inst is None:
        if not can_default_insert(tbl):
            raise ValueError("Insert statement has no .values(...) attached")
        # Nullable columns without a default are still required constructor fields.
        inst = tbl(**dict.fromkeys(default_insert_nulls(tbl)))
    ins_cols, vals = [], []
    for col_idx, name in enumerate(tbl.__pg_column_order__):
        c = tbl.__pg_columns__[name]
        if c.generated is not None:
            continue
        val: PgValue | ExprBase | CurrvalRef | ParamRefBase = getattr(inst, c.slot_name)
        if not isinstance(val, (CurrvalRef, ParamRefBase, ExprBase)) and is_col_omitted(
            inst, col_idx, c, val
        ):
            continue
        ins_cols.append(c.name)
        vals.append(encode_insert_value(c, val, search_path))
    return RustCompiledQuery.compile_insert(
        InsertCompileSpec(
            schema=resolve_schema(tbl, search_path),
            table=tbl.__pg_table__,
            columns=ins_cols,
            values=vals,
            returning=stmt._returning,
            on_conflict=_compile_on_conflict(tbl, stmt._on_conflict),
            tag=stmt._tag,
        )
    )


def compile_insert_many[T: Table](
    stmt: InsertMany[T], *, search_path: str | None
) -> RustCompiledQuery:
    tbl = stmt._table
    if stmt._by_name_plan is not None:
        im_cols, col_arrays, col_defaults = extract_plan_columns(tbl, stmt._by_name_plan)
    elif stmt._instances:
        im_cols, col_arrays, col_defaults = extract_table_columns(tbl, stmt._instances)
    else:
        raise ValueError("insert_many requires at least 1 row")
    col_types: list[RustPgType] = [tbl.__pg_columns__[n].rust_pg_type for n in im_cols]
    if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo):
        return compile_cti_insert_many(
            stmt, im_cols, col_types, col_arrays, search_path=search_path
        )
    return RustCompiledQuery.compile_insert_many(
        InsertManyCompileSpec(
            schema=resolve_schema(tbl, search_path),
            table=tbl.__pg_table__,
            columns=im_cols,
            column_types=col_types,
            column_arrays=col_arrays,
            returning=stmt._returning,
            tag=stmt._tag,
            column_defaults=col_defaults,
            on_conflict=_compile_on_conflict(tbl, stmt._on_conflict),
        )
    )


def _apply_source_filters(
    sources: Sequence[object],
    eff_filter: Expr[bool] | None,
    *,
    include_user_filters: bool,
) -> Expr[bool] | None:
    for src in sources:
        if not getattr(src, "__pg_is_cte__", False):
            # typing-boundary: non-CTE FROM/USING source is AnyTable
            base, alias = unwrap_table_alias(src)  # ty: ignore[invalid-argument-type]
            eff_filter = and_filter(
                eff_filter,
                relation_filter(base, qualifier=alias, include_user_filters=include_user_filters),
            )
    return eff_filter


def _require_dml_filter(
    op: str, tbl: type[Table], flt: Expr[bool] | None, allow_reason: str | None
) -> None:
    if flt is None and allow_reason is None:
        raise UnsafeDmlError(
            f"Refusing to compile {op} on {tbl.__pg_table__!r} without a .where(...) "
            "predicate. Add .where(...) or call .allow_full_table(reason=...) if a "
            f"full-table {op.lower()} is intended."
        )


def compile_update[T: Table](stmt: Update[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if not stmt._sets:
        raise ValueError("Update statement requires at least one .set(...) field")
    _require_dml_filter("UPDATE", tbl, stmt._filter, stmt._allow_full_table_reason)
    use_user_filters = stmt._unfiltered_reason is None
    sets = _encode_set_pairs(tbl, stmt._sets)
    eff_filter = and_filter(
        relation_filter(tbl, include_user_filters=use_user_filters), stmt._filter
    )
    eff_filter = _apply_source_filters(
        stmt._from_tables, eff_filter, include_user_filters=use_user_filters
    )
    stmt, eff_filter = cti_update(stmt, eff_filter)
    returning = (
        _qualify_returning(tbl, tbl, stmt._returning)
        if stmt._from_tables and stmt._returning
        else stmt._returning
    )
    return RustCompiledQuery.compile_update(
        UpdateCompileSpec(
            schema=resolve_schema(tbl, search_path),
            table=tbl.__pg_table__,
            sets=sets,
            from_tables=encode_from_tables(
                stmt._from_tables, resolve_schema_fn=lambda s: resolve_schema(s, search_path)
            ),
            filter=eff_filter._rust if eff_filter is not None else None,
            returning=returning or None,
            tag=stmt._tag,
        )
    )


def compile_delete[T: Table](stmt: Delete[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    _require_dml_filter("DELETE", tbl, stmt._filter, stmt._allow_full_table_reason)
    use_user_filters = stmt._unfiltered_reason is None
    eff_filter = and_filter(
        relation_filter(tbl, include_user_filters=use_user_filters), stmt._filter
    )
    eff_filter = _apply_source_filters(
        stmt._using_tables, eff_filter, include_user_filters=use_user_filters
    )
    stmt, eff_filter, tbl = cti_delete(stmt, eff_filter)
    returning = (
        _qualify_returning(tbl, tbl, stmt._returning)
        if stmt._using_tables and stmt._returning
        else stmt._returning
    )
    return RustCompiledQuery.compile_delete(
        resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        eff_filter._rust if eff_filter is not None else None,
        returning or None,
        stmt._tag,
        using_tables=encode_from_tables(
            stmt._using_tables, resolve_schema_fn=lambda s: resolve_schema(s, search_path)
        ),
    )


def compile_merge[TargetT: Table, SourceT: Table](
    stmt: Merge[TargetT, SourceT], *, search_path: str | None
) -> RustCompiledQuery:
    if stmt._source is None:
        raise ValueError("Merge statement requires .using(SourceTable)")
    if not stmt._on:
        raise ValueError("Merge statement requires .on(...) join columns")
    tbl = stmt._table
    use_user_filters = stmt._unfiltered_reason is None
    match stmt._source:
        case MergeUnnestSource(table=src_tbl, rows=rows):
            src_cols, src_arrays, _ = extract_table_columns(src_tbl, rows)
            source_spec = MergeSourceCompileSpec(
                kind="unnest",
                table=src_tbl.__pg_table__,
                columns=src_cols,
                column_types=[src_tbl.__pg_columns__[n].rust_pg_type for n in src_cols],
                column_arrays=src_arrays,
            )
        case MergeSelectSource(stmt=sub_sel):
            source_spec = MergeSourceCompileSpec(
                kind="select", select_query=compile_select(sub_sel, search_path=search_path)
            )
        case src_tbl:
            if relation_filter(src_tbl, include_user_filters=use_user_filters) is not None:
                source_spec = MergeSourceCompileSpec(
                    kind="select",
                    select_query=compile_table_select(
                        src_tbl,
                        search_path=search_path,
                        unfiltered_reason=stmt._unfiltered_reason,
                    ),
                )
            else:
                src_is_temp = src_tbl.__pg_temp_mode__ is not None
                src_schema = None if src_is_temp else (src_tbl.__pg_schema__ or search_path)
                source_spec = MergeSourceCompileSpec(
                    kind="table", schema=src_schema, table=src_tbl.__pg_table__, is_temp=src_is_temp
                )
    clauses = [_compile_merge_clause(stmt._table, c) for c in stmt._clauses]
    target_rel_f = relation_filter(tbl, qualifier="t", include_user_filters=use_user_filters)
    return RustCompiledQuery.compile_merge(
        MergeCompileSpec(
            target_schema=resolve_schema(tbl, search_path),
            target_table=tbl.__pg_table__,
            source=source_spec,
            on_pairs=list(stmt._on),
            clauses=clauses,
            returning=stmt._returning,
            target_filter=target_rel_f._rust if target_rel_f is not None else None,
            tag=stmt._tag,
        )
    )
