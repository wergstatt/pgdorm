"""DML query compilation: INSERT, INSERT MANY, UPDATE, DELETE, and MERGE."""

from collections.abc import Sequence
from dataclasses import replace

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.model import (
    SYSTEM_XID_COLS,
    AnyTable,
    ColBase,
    Expr,
    ExprBase,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    unwrap_table_alias,
)
from pgdorm.query._ast import (
    Delete,
    Insert,
    InsertMany,
    Merge,
    MergeClause,
    MergeCteSource,
    MergeSelectSource,
    MergeUnnestSource,
    OnConflictSpec,
    Truncate,
    Update,
    touched_stamp_columns,
    validate_do_select_returning,
)
from pgdorm.query._clauses import (
    CteTarget,
    CurrvalRef,
    FromTableCompileSpec,
    InsertCompileSpec,
    InsertManyCompileSpec,
    InsertValueSpec,
    MergeAssignSpec,
    MergeClauseCompileSpec,
    MergeCompileSpec,
    MergeSourceCompileSpec,
    OnConflictCompileSpec,
    ReturningRefBase,
    UnnestSource,
    UnsafeDmlError,
    UpdateCompileSpec,
    UpdateSetSpec,
    UpdateValue,
    can_default_insert,
    default_insert_nulls,
    encode_from_tables,
    ensure_not_bare_sti_root,
    extract_plan_columns,
    extract_table_columns,
    is_col_omitted,
)
from pgdorm.query._compile._compile_ddl import resolve_schema
from pgdorm.query._compile._compile_joins import (
    and_filter,
    relation_filter,
)
from pgdorm.query._compile._compile_select import compile_select, compile_table_select


def encode_insert_value(
    c: ColBase,
    val: PgValue | ExprBase | CurrvalRef | ParamRefBase,
    search_path: str | None,
) -> InsertValueSpec:
    match val:
        case CurrvalRef():
            return InsertValueSpec(
                kind="currval",
                currval_schema=val.table.__pg_schema__ or search_path,
                currval_table=val.table.__pg_table__,
                currval_column=val.column,
            )
        case ParamRefBase():
            return InsertValueSpec(kind="param_slot", slot_name=val.name, pg_type=c.rust_pg_type)
        case ExprBase():
            return InsertValueSpec(kind="expr", expr=val._rust_for_search_path(search_path))
        case _:
            return InsertValueSpec(kind="param", value=c._bind_value(val), pg_type=c.rust_pg_type)


def _qualify_returning(
    tbl: type[Table], refs: tuple[ReturningRefBase, ...]
) -> tuple[ReturningRefBase, ...]:
    out: list[ReturningRefBase] = []
    tname = tbl.__pg_table__
    for ref in refs:
        if (
            ref.table is None
            and ref.kind == "col"
            and (ref.column in tbl.__pg_columns__ or ref.column in SYSTEM_XID_COLS)
        ):
            out.append(replace(ref, table=tname))
        else:
            out.append(ref)
    return tuple(out)


def _encode_currval_expr(val: CurrvalRef, search_path: str | None) -> RustExpr:
    return RustExpr.currval(
        val.table.__pg_table__, val.column, val.table.__pg_schema__ or search_path
    )


def _encode_set_pairs(
    tbl: type[Table], pairs: Sequence[tuple[str, UpdateValue]], *, search_path: str | None
) -> list[UpdateSetSpec]:
    sets: list[UpdateSetSpec] = []
    for k, v in pairs:
        match v:
            case CurrvalRef():
                sets.append(UpdateSetSpec(column=k, expr=_encode_currval_expr(v, search_path)))
            case ParamRefBase():
                col = tbl.__pg_columns__[k]
                sets.append(
                    UpdateSetSpec(
                        column=k, expr=RustExpr.param_slot(v.name, v.pg_type or col.rust_pg_type)
                    )
                )
            case ExprBase():
                sets.append(UpdateSetSpec(column=k, expr=v._rust_for_search_path(search_path)))
            case ColBase():
                sets.append(UpdateSetSpec(column=k, expr=v._rust_col()))
            case _:
                col = tbl.__pg_columns__[k]
                sets.append(
                    UpdateSetSpec(column=k, value=col._bind_value(v), pg_type=col.rust_pg_type)
                )
    sets.extend(
        UpdateSetSpec(column=n, expr=RustExpr.func("now", []))
        for n in touched_stamp_columns(tbl, skip={k for k, _ in pairs})
    )
    return sets


def _compile_on_conflict(
    tbl: type[Table],
    spec: OnConflictSpec | None,
    *,
    search_path: str | None = None,
) -> OnConflictCompileSpec | None:
    if spec is None:
        return None
    return OnConflictCompileSpec(
        action=spec.action,
        target_columns=list(spec.target),
        sets=(
            _encode_set_pairs(tbl, spec.sets, search_path=search_path)
            if spec.action == "do_update"
            else ()
        ),
        where_expr=(
            spec.where._rust_for_search_path(search_path) if spec.where is not None else None
        ),
        lock=spec.lock,
    )


def _compile_merge_clause(
    tbl: type[Table], clause: MergeClause, *, search_path: str | None
) -> MergeClauseCompileSpec:
    assigns = [
        MergeAssignSpec(target=tc, source_col=v)
        if isinstance(v, str)
        else MergeAssignSpec(
            target=tc,
            expr=_encode_currval_expr(v, search_path)
            if isinstance(v, CurrvalRef)
            else (v._rust_for_search_path(search_path) if isinstance(v, ExprBase) else v),
        )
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
        condition=(
            clause.condition._rust_for_search_path(search_path)
            if clause.condition is not None
            else None
        ),
        assignments=assigns,
        stamp_now_columns=touched,
    )


def compile_insert[T: Table](stmt: Insert[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    validate_do_select_returning(stmt._on_conflict, stmt._returning)
    inst = stmt._instance
    if inst is None:
        if not can_default_insert(tbl):
            raise QueryBuildError("Insert statement has no .values(...) attached")
        # Nullable columns without a default are still required constructor fields.
        inst = tbl(**dict.fromkeys(default_insert_nulls(tbl)))
        ensure_not_bare_sti_root(inst)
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
            on_conflict=_compile_on_conflict(tbl, stmt._on_conflict, search_path=search_path),
            tag=stmt._tag,
        )
    )


def compile_insert_many[T: Table](
    stmt: InsertMany[T], *, search_path: str | None
) -> RustCompiledQuery:
    tbl = stmt._table
    validate_do_select_returning(stmt._on_conflict, stmt._returning)
    if stmt._by_name_plan is not None:
        im_cols, col_arrays, col_defaults = extract_plan_columns(tbl, stmt._by_name_plan)
    elif stmt._instances:
        im_cols, col_arrays, col_defaults = extract_table_columns(tbl, stmt._instances)
    else:
        raise QueryBuildError("insert_many requires at least 1 row")
    col_types: list[RustPgType] = [tbl.__pg_columns__[n].rust_pg_type for n in im_cols]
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
            on_conflict=_compile_on_conflict(tbl, stmt._on_conflict, search_path=search_path),
        )
    )


def _apply_source_filters(
    sources: Sequence[AnyTable | CteTarget | UnnestSource],
    eff_filter: Expr[bool] | None,
    *,
    include_user_filters: bool,
) -> Expr[bool] | None:
    for src in sources:
        if not isinstance(src, (CteTarget, UnnestSource)):
            base, alias = unwrap_table_alias(src)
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


def _prepare_filtered_dml[T: Table](
    op: str,
    tbl: type[Table],
    stmt: Update[T] | Delete[T],
    sources: tuple[AnyTable | CteTarget | UnnestSource, ...],
    *,
    search_path: str | None,
) -> tuple[
    RustExpr | None,
    list[FromTableCompileSpec] | None,
    tuple[ReturningRefBase, ...] | None,
]:
    _require_dml_filter(op, tbl, stmt._filter, stmt._allow_full_table_reason)
    use_user_filters = stmt._unfiltered_reason is None
    eff_filter = and_filter(
        relation_filter(tbl, include_user_filters=use_user_filters), stmt._filter
    )
    eff_filter = _apply_source_filters(sources, eff_filter, include_user_filters=use_user_filters)
    returning = (
        _qualify_returning(tbl, stmt._returning) if sources and stmt._returning else stmt._returning
    )
    return (
        eff_filter._rust_for_search_path(search_path) if eff_filter is not None else None,
        encode_from_tables(
            sources,
            resolve_schema_fn=lambda s: resolve_schema(s, search_path),
            target_table=tbl.__pg_table__,
        ),
        returning or None,
    )


def compile_update[T: Table](stmt: Update[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if not stmt._sets:
        raise QueryBuildError("Update statement requires at least one .set(...) field")
    sets = _encode_set_pairs(tbl, stmt._sets, search_path=search_path)
    flt, from_tables, returning = _prepare_filtered_dml(
        "UPDATE", tbl, stmt, stmt._from_tables, search_path=search_path
    )
    return RustCompiledQuery.compile_update(
        UpdateCompileSpec(
            schema=resolve_schema(tbl, search_path),
            table=tbl.__pg_table__,
            sets=sets,
            from_tables=from_tables,
            filter=flt,
            returning=returning,
            tag=stmt._tag,
            origin=getattr(stmt, "_origin", None),
        )
    )


def compile_truncate[T: Table](stmt: Truncate[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    return RustCompiledQuery.compile_truncate(
        resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        op_tag=stmt._tag,
    )


def compile_delete[T: Table](stmt: Delete[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    flt, using_tables, returning = _prepare_filtered_dml(
        "DELETE", tbl, stmt, stmt._using_tables, search_path=search_path
    )
    return RustCompiledQuery.compile_delete(
        resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        flt,
        returning,
        stmt._tag,
        using_tables=using_tables,
    )


def _validate_merge_clauses(
    tbl: type[Table], clauses: tuple[MergeClause, ...], allow_reason: str | None
) -> None:
    if not clauses:
        raise QueryBuildError("Merge statement requires at least one WHEN clause")
    for clause in clauses:
        if (
            clause.kind == "not_matched_by_source"
            and clause.action in ("delete", "update")
            and clause.condition is None
            and allow_reason is None
        ):
            raise UnsafeDmlError(
                f"Refusing to compile MERGE WHEN NOT MATCHED BY SOURCE {clause.action.upper()} "
                f"on {tbl.__pg_table__!r} without a where= predicate. Add where=... or call "
                ".allow_full_table(reason=...) if modifying all unmatched target rows is intended."
            )


def compile_merge[TargetT: Table, SourceT: Table](
    stmt: Merge[TargetT, SourceT], *, search_path: str | None
) -> RustCompiledQuery:
    if stmt._source is None:
        raise QueryBuildError("Merge statement requires .using(SourceTable)")
    if not stmt._on and not stmt._on_never:
        raise QueryBuildError("Merge statement requires .on(...) join columns or .on_never()")
    tbl = stmt._table
    _validate_merge_clauses(tbl, stmt._clauses, stmt._allow_full_table_reason)
    use_user_filters = stmt._unfiltered_reason is None
    match stmt._source:
        case MergeUnnestSource(table=src_tbl, rows=rows):
            src_cols, src_arrays, src_defaults = extract_table_columns(src_tbl, rows)
            source_spec = MergeSourceCompileSpec(
                kind="unnest",
                table=src_tbl.__pg_table__,
                columns=src_cols,
                column_types=[src_tbl.__pg_columns__[n].rust_pg_type for n in src_cols],
                column_arrays=src_arrays,
                column_defaults=src_defaults,
            )
        case MergeSelectSource(stmt=sub_sel):
            source_spec = MergeSourceCompileSpec(
                kind="select", select_query=compile_select(sub_sel, search_path=search_path)
            )
        case MergeCteSource(cte=cte_tgt):
            source_spec = MergeSourceCompileSpec(kind="cte", table=cte_tgt.name)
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
    clauses = [
        _compile_merge_clause(stmt._table, c, search_path=search_path) for c in stmt._clauses
    ]
    target_rel_f = relation_filter(tbl, qualifier="t", include_user_filters=use_user_filters)
    return RustCompiledQuery.compile_merge(
        MergeCompileSpec(
            target_schema=resolve_schema(tbl, search_path),
            target_table=tbl.__pg_table__,
            source=source_spec,
            on_pairs=list(stmt._on),
            on_never=stmt._on_never,
            clauses=clauses,
            returning=stmt._returning,
            target_filter=(
                target_rel_f._rust_for_search_path(search_path)
                if target_rel_f is not None
                else None
            ),
            tag=stmt._tag,
        )
    )
