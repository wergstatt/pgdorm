"""Joined-table (CTI) subtype writes: ancestors join by primary key, and DELETE removes the root.

`UPDATE cleaning_task ... FROM task WHERE task.task_id = cleaning_task.task_id` lets filters and
RETURNING reach inherited columns. Deleting a subtype deletes its root row (`USING` the subtype),
so `ON DELETE CASCADE` removes every level and no orphaned ancestor row keeps a stale variant.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import assert_never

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
)
from pgdorm.query._by_name import (
    can_default_insert,
    default_insert_nulls,
    extract_plan_columns,
    is_col_omitted,
    reject_insert_many_expr,
)
from pgdorm.query._compile_select import (
    and_filter,
    compile_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compile_specs import (
    InsertCompileSpec,
    InsertManyCompileSpec,
    InsertValueSpec,
    MergeAssignSpec,
    MergeClauseCompileSpec,
    MergeCompileSpec,
    MergeSourceCompileSpec,
    OnConflictCompileSpec,
    UpdateCompileSpec,
    UpdateSetSpec,
)
from pgdorm.query._cti import compile_cti_insert
from pgdorm.query._cti_scope import column_qualifier
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    Merge,
    MergeClause,
    MergeMatchedDelete,
    MergeMatchedUpdate,
    MergeNotMatchedDoNothing,
    MergeNotMatchedInsert,
    MergeSelectSource,
    MergeUnnestSource,
    Update,
    touched_stamp_columns,
)
from pgdorm.query._insert_select import (
    OnConflictDoNothing,
    OnConflictDoSelect,
    OnConflictDoUpdate,
    OnConflictSpec,
)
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
        owner = (
            column_qualifier(tbl, None, ref.column)
            if ref.column in tbl.__pg_columns__
            else tbl.__pg_table__
        )
        if ref.kind == "col":
            out.append(replace(ref, table=owner))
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
    levels: list[tuple[type[Table], str]] = []
    cur = tbl
    while isinstance(cur.__pg_inheritance__, CtiSubtypeInfo):
        info = cur.__pg_inheritance__
        levels.append((info.parent, info.pk_name))
        cur = info.parent
    if not levels:
        return None
    sub_table = tbl.__pg_table__
    links = [
        Expr[bool](
            RustExpr.binary(
                RustExpr.column(pk, anc.__pg_table__), "=", RustExpr.column(pk, sub_table)
            )
        )
        for anc, pk in levels
    ]
    acc = links[0]
    for link in links[1:]:
        acc = acc & link
    ancestors = tuple(anc for anc, _ in levels)
    target = ancestors[-1] if delete else tbl
    return CtiDmlScope(
        target=target,
        joined=(tbl, *ancestors[:-1]) if delete else ancestors,
        links=acc,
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
        if isinstance(v, ParamRefBase):
            col = tbl.__pg_columns__[k]
            sets.append(
                UpdateSetSpec(
                    column=k, expr=RustExpr.param_slot(v.name, v.pg_type or col.rust_pg_type)
                )
            )
        elif isinstance(v, ExprBase):
            sets.append(UpdateSetSpec(column=k, expr=v._rust))
        elif isinstance(v, ColBase):
            sets.append(UpdateSetSpec(column=k, expr=v._rust_col()))
        else:
            col = tbl.__pg_columns__[k]
            sets.append(UpdateSetSpec(column=k, value=col._bind_value(v), pg_type=col.rust_pg_type))
    sets.extend(
        UpdateSetSpec(column=n, expr=RustExpr.func("now", [])) for n in touched_stamp_columns(tbl)
    )
    return sets


def _compile_on_conflict(
    tbl: type[Table],
    spec: OnConflictSpec | None,
) -> OnConflictCompileSpec | None:
    match spec:
        case None:
            return None
        case OnConflictDoNothing(target=cols):
            return OnConflictCompileSpec(action="do_nothing", target_columns=list(cols))
        case OnConflictDoUpdate(target=cols, sets=sets, where=where):
            return OnConflictCompileSpec(
                action="do_update",
                target_columns=list(cols),
                sets=_encode_set_pairs(tbl, sets),
                where_expr=where._rust if where is not None else None,
            )
        case OnConflictDoSelect(target=cols, lock=lock):
            return OnConflictCompileSpec(action="do_select", target_columns=list(cols), lock=lock)
        case _:
            assert_never(spec)


def _to_merge_assigns(pairs: Sequence[tuple[str, str | RustExpr]]) -> list[MergeAssignSpec]:
    return [
        MergeAssignSpec(target=tcol, source_col=val)
        if isinstance(val, str)
        else MergeAssignSpec(target=tcol, expr=val)
        for tcol, val in pairs
    ]


def _compile_merge_clause(tbl: type[Table], clause: MergeClause) -> MergeClauseCompileSpec:
    match clause:
        case MergeMatchedUpdate(sets=sets):
            touched = list(touched_stamp_columns(tbl, skip={tcol for tcol, _ in sets}))
            return MergeClauseCompileSpec(
                matched=True,
                action="update",
                assignments=_to_merge_assigns(sets),
                stamp_now_columns=touched,
            )
        case MergeMatchedDelete():
            return MergeClauseCompileSpec(matched=True, action="delete")
        case MergeNotMatchedInsert(columns=cols):
            return MergeClauseCompileSpec(
                matched=False, action="insert", assignments=_to_merge_assigns(cols)
            )
        case MergeNotMatchedDoNothing():
            return MergeClauseCompileSpec(matched=False, action="do_nothing")
        case _:
            assert_never(clause)


def _encode_insert_value(
    c: ColBase,
    val: PgValue | ExprBase | CurrvalRef | ParamRefBase,
    search_path: str | None,
) -> InsertValueSpec:
    if isinstance(val, CurrvalRef):
        return InsertValueSpec(
            kind="currval",
            currval_schema=val.table.__pg_schema__ or search_path,
            currval_table=val.table.__pg_table__,
            currval_column=val.column,
        )
    if isinstance(val, ParamRefBase):
        return InsertValueSpec(kind="param_slot", slot_name=val.name, pg_type=c.rust_pg_type)
    if isinstance(val, ExprBase):
        return InsertValueSpec(kind="expr", expr=val._rust)
    return InsertValueSpec(kind="param", value=c._bind_value(val), pg_type=c.rust_pg_type)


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
    schema = resolve_schema(tbl, search_path)
    ins_cols: list[str] = []
    vals: list[InsertValueSpec] = []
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
        vals.append(_encode_insert_value(c, val, search_path))
    on_conflict = _compile_on_conflict(tbl, stmt._on_conflict)
    return RustCompiledQuery.compile_insert(
        InsertCompileSpec(
            schema=schema,
            table=tbl.__pg_table__,
            columns=ins_cols,
            values=vals,
            returning=stmt._returning,
            on_conflict=on_conflict,
            tag=stmt._tag,
        )
    )


def _compile_insert_many_columns(
    tbl: type[Table], instances: tuple[Table, ...]
) -> tuple[
    list[str],
    list[RustPgType],
    list[list[PgValue]],
    list[tuple[list[bool], str | None] | None] | None,
]:
    im_cols: list[str] = []
    col_types: list[RustPgType] = []
    col_arrays: list[list[PgValue]] = []
    col_defaults: list[tuple[list[bool], str | None] | None] = []
    has_mixed_default = False
    for col_idx, name in enumerate(tbl.__pg_column_order__):
        c = tbl.__pg_columns__[name]
        if c.generated is not None:
            continue
        col_vals: list[PgValue] = [getattr(inst, c.slot_name) for inst in instances]
        reject_insert_many_expr(tbl.__name__, c.name, col_vals)
        omitted = [
            is_col_omitted(inst, col_idx, c, v) for inst, v in zip(instances, col_vals, strict=True)
        ]
        if all(omitted):
            continue
        im_cols.append(c.name)
        col_types.append(c.rust_pg_type)
        col_arrays.append(
            col_vals if c.type_decorator is None else [c._bind_value(v) for v in col_vals]
        )
        if any(omitted):
            has_mixed_default = True
            col_defaults.append(([not flag for flag in omitted], c.default_sql))
        else:
            col_defaults.append(None)
    return im_cols, col_types, col_arrays, col_defaults if has_mixed_default else None


def compile_insert_many[T: Table](
    stmt: InsertMany[T], *, search_path: str | None
) -> RustCompiledQuery:
    tbl = stmt._table
    if stmt._by_name_plan is not None:
        im_cols, col_arrays, col_defaults = extract_plan_columns(tbl, stmt._by_name_plan)
        col_types: list[RustPgType] = [tbl.__pg_columns__[n].rust_pg_type for n in im_cols]
    elif stmt._instances:
        im_cols, col_types, col_arrays, col_defaults = _compile_insert_many_columns(
            tbl, stmt._instances
        )
    else:
        raise ValueError("insert_many requires at least 1 row")
    on_conflict = _compile_on_conflict(tbl, stmt._on_conflict)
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
            on_conflict=on_conflict,
        )
    )


def compile_update[T: Table](stmt: Update[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if not stmt._sets:
        raise ValueError("Update statement requires at least one .set(...) field")
    if stmt._filter is None and stmt._allow_full_table_reason is None:
        raise UnsafeDmlError(
            f"Refusing to compile UPDATE on {tbl.__pg_table__!r} without a .where(...) "
            "predicate. Add .where(...) or call .allow_full_table(reason=...) if a "
            "full-table update is intended."
        )
    sets = _encode_set_pairs(tbl, stmt._sets)
    eff_filter = and_filter(
        relation_filter(tbl, include_user_filters=(stmt._unfiltered_reason is None)), stmt._filter
    )
    stmt, eff_filter = cti_update(stmt, eff_filter)
    return RustCompiledQuery.compile_update(
        UpdateCompileSpec(
            schema=resolve_schema(tbl, search_path),
            table=tbl.__pg_table__,
            sets=sets,
            from_tables=encode_from_tables(
                stmt._from_tables, resolve_schema_fn=lambda s: resolve_schema(s, search_path)
            ),
            filter=eff_filter._rust if eff_filter is not None else None,
            returning=stmt._returning or None,
            tag=stmt._tag,
        )
    )


def compile_delete[T: Table](stmt: Delete[T], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if stmt._filter is None and stmt._allow_full_table_reason is None:
        raise UnsafeDmlError(
            f"Refusing to compile DELETE on {tbl.__pg_table__!r} without a .where(...) "
            "predicate. Add .where(...) or call .allow_full_table(reason=...) if a "
            "full-table delete is intended."
        )
    eff_filter = and_filter(
        relation_filter(tbl, include_user_filters=(stmt._unfiltered_reason is None)), stmt._filter
    )
    stmt, eff_filter, tbl = cti_delete(stmt, eff_filter)
    return RustCompiledQuery.compile_delete(
        resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        eff_filter._rust if eff_filter is not None else None,
        stmt._returning or None,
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
    match stmt._source:
        case MergeUnnestSource(table=src_tbl, rows=rows):
            src_cols: list[str] = []
            src_types: list[RustPgType] = []
            src_arrays: list[list[PgValue]] = []
            for col_idx, name in enumerate(src_tbl.__pg_column_order__):
                c = src_tbl.__pg_columns__[name]
                if c.generated is not None:
                    continue
                col_vals: list[PgValue] = [getattr(r, c.slot_name) for r in rows]
                if all(
                    is_col_omitted(r, col_idx, c, v) for r, v in zip(rows, col_vals, strict=True)
                ):
                    continue
                src_cols.append(c.name)
                src_types.append(c.rust_pg_type)
                src_arrays.append([c._bind_value(v) for v in col_vals])
            source_spec = MergeSourceCompileSpec(
                kind="unnest",
                table=src_tbl.__pg_table__,
                columns=src_cols,
                column_types=src_types,
                column_arrays=src_arrays,
            )
        case MergeSelectSource(stmt=sub_sel):
            source_spec = MergeSourceCompileSpec(
                kind="select", select_query=compile_select(sub_sel, search_path=search_path)
            )
        case src_tbl:
            src_is_temp = src_tbl.__pg_temp_mode__ is not None
            src_schema = None if src_is_temp else (src_tbl.__pg_schema__ or search_path)
            source_spec = MergeSourceCompileSpec(
                kind="table", schema=src_schema, table=src_tbl.__pg_table__, is_temp=src_is_temp
            )
    clauses = [_compile_merge_clause(stmt._table, c) for c in stmt._clauses]
    target_rel_f = relation_filter(
        tbl, qualifier="t", include_user_filters=(stmt._unfiltered_reason is None)
    )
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
