from collections.abc import Sequence
from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType
from pgdorm.model import ColBase, CtiSubtypeInfo, ExprBase, ParamRefBase, PgValue, Table
from pgdorm.query._by_name import can_default_insert, default_insert_nulls, is_col_omitted
from pgdorm.query._by_name_plan import extract_plan_columns
from pgdorm.query._compile_select import (
    and_filter,
    compile_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compile_specs import (
    InsertCompileSpec,
    InsertManyCompileSpec,
    InsertParam,
    MergeCompileSpec,
    MergeSourceSpec,
    OnConflictWireSpec,
    UpdateCompileSpec,
    UpdateParam,
)
from pgdorm.query._cti import compile_cti_insert
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    OnConflictDoNothing,
    OnConflictDoSelect,
    OnConflictDoUpdate,
    OnConflictSpec,
    Update,
    touched_stamp_columns,
)
from pgdorm.query._lateral import encode_from_tables
from pgdorm.query._merge import (
    Merge,
    MergeClause,
    MergeMatchedDelete,
    MergeMatchedUpdate,
    MergeNotMatchedDoNothing,
    MergeNotMatchedInsert,
    MergeSelectSource,
    MergeUnnestSource,
)
from pgdorm.query._select import CurrvalRef, UnsafeDmlError, UpdateValue

type _InsertParam = InsertParam
type _UpdateParam = UpdateParam
type _OnConflictWire = OnConflictWireSpec
type _MergeSourceWire = MergeSourceSpec


def _encode_set_pairs(
    tbl: type[Table], pairs: Sequence[tuple[str, UpdateValue]]
) -> tuple[list[str], list[_UpdateParam], list[RustPgType | str]]:
    set_cols = [k for k, _ in pairs]
    set_vals: list[_UpdateParam] = []
    set_types: list[RustPgType | str] = []
    for k, v in pairs:
        if isinstance(v, ParamRefBase):
            col = tbl.__pg_columns__[k]
            set_vals.append(RustExpr.param_slot(v.name, v.pg_type or col.rust_pg_type))
            set_types.append("__expr__")
        elif isinstance(v, ExprBase):
            set_vals.append(v._rust)
            set_types.append("__expr__")
        elif isinstance(v, ColBase):
            set_vals.append(v._rust_col())
            set_types.append("__expr__")
        else:
            col = tbl.__pg_columns__[k]
            set_vals.append(col._bind_value(v))
            set_types.append(col.rust_pg_type)
    touched = touched_stamp_columns(tbl)
    set_vals.extend(RustExpr.func("now", []) for _ in touched)
    set_types.extend("__expr__" for _ in touched)
    return [*set_cols, *touched], set_vals, set_types


def _compile_on_conflict(
    tbl: type[Table],
    spec: OnConflictSpec | None,
) -> _OnConflictWire | None:
    match spec:
        case None:
            return None
        case OnConflictDoNothing(target=cols):
            return ("do_nothing", list(cols), None)
        case OnConflictDoUpdate(target=cols, sets=sets, where=where):
            set_cols, set_vals, set_types = _encode_set_pairs(tbl, sets)
            where_rust = where._rust if where is not None else None
            return ("do_update", list(cols), (set_cols, set_vals, set_types, where_rust))
        case OnConflictDoSelect(target=cols, lock=lock):
            return ("do_select", list(cols), lock)
        case _:
            assert_never(spec)


def _compile_merge_clause(
    tbl: type[Table], clause: MergeClause
) -> tuple[bool, str, list[tuple[str, str]]]:
    match clause:
        case MergeMatchedUpdate(sets=sets):
            touched = [(n, "now()") for n in touched_stamp_columns(tbl, skip=dict(sets))]
            return (True, "update", [*sets, *touched])
        case MergeMatchedDelete():
            return (True, "delete", [])
        case MergeNotMatchedInsert(columns=cols):
            return (False, "insert", list(cols))
        case MergeNotMatchedDoNothing():
            return (False, "do_nothing", [])
        case _:
            assert_never(clause)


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
    vals: list[_InsertParam] = []
    types: list[RustPgType | str] = []
    for col_idx, name in enumerate(tbl.__pg_column_order__):
        c = tbl.__pg_columns__[name]
        if c.generated is not None:
            continue
        val: PgValue | CurrvalRef | ParamRefBase = getattr(inst, c.slot_name)
        if isinstance(val, CurrvalRef):
            ref_schema = val.table.__pg_schema__ or search_path
            ins_cols.append(c.name)
            vals.append((ref_schema, val.table.__pg_table__, val.column))
            types.append("__currval__")
            continue
        if isinstance(val, ParamRefBase):
            ins_cols.append(c.name)
            vals.append((val.name, c.rust_pg_type))
            types.append("__param_slot__")
            continue
        if is_col_omitted(inst, col_idx, c, val):
            continue
        ins_cols.append(c.name)
        vals.append(c._bind_value(val))
        types.append(c.rust_pg_type)
    on_conflict = _compile_on_conflict(tbl, stmt._on_conflict)
    return RustCompiledQuery.compile_insert(
        InsertCompileSpec(
            schema=schema,
            table=tbl.__pg_table__,
            columns=ins_cols,
            values=vals,
            value_types=types,
            returning=stmt._returning,
            on_conflict=on_conflict,
            tag=stmt._tag,
        )
    )


def _compile_insert_many_columns(
    tbl: type[Table], instances: tuple[Table, ...]
) -> tuple[
    list[str],
    list[RustPgType | str],
    list[list[PgValue]],
    list[tuple[list[bool], str | None] | None] | None,
]:
    im_cols: list[str] = []
    col_types: list[RustPgType | str] = []
    col_arrays: list[list[PgValue]] = []
    col_defaults: list[tuple[list[bool], str | None] | None] = []
    has_mixed_default = False
    for col_idx, name in enumerate(tbl.__pg_column_order__):
        c = tbl.__pg_columns__[name]
        if c.generated is not None:
            continue
        col_vals: list[PgValue] = [getattr(inst, c.slot_name) for inst in instances]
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
        col_types: list[RustPgType | str] = [tbl.__pg_columns__[n].rust_pg_type for n in im_cols]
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
    set_cols = [k for k, _ in stmt._sets]
    if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo):
        parent_name = tbl.__pg_inheritance__.parent.__name__
        own = set(tbl.__pg_own_columns__)
        parent_cols = [k for k in set_cols if k not in own]
        if parent_cols:
            raise ValueError(
                f"Columns {parent_cols!r} are owned by parent table "
                f"{parent_name!r}; update them via pg.update({parent_name}) instead."
            )
        bad_ret = [r.column for r in stmt._returning if r.column not in own]
        if bad_ret:
            raise ValueError(
                f"UPDATE {tbl.__name__} RETURNING cannot include parent columns {bad_ret!r}; "
                "return subtype columns or re-select the subtype."
            )
    set_cols, set_vals, set_types = _encode_set_pairs(tbl, stmt._sets)
    eff_filter = and_filter(
        relation_filter(tbl, include_user_filters=(stmt._unfiltered_reason is None)), stmt._filter
    )
    return RustCompiledQuery.compile_update(
        UpdateCompileSpec(
            schema=resolve_schema(tbl, search_path),
            table=tbl.__pg_table__,
            set_columns=set_cols,
            set_values=set_vals,
            set_types=set_types,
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
            src_types: list[RustPgType | str] = []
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
            source_spec: _MergeSourceWire = ("unnest", (src_cols, src_types, src_arrays))
        case MergeSelectSource(stmt=sub_sel):
            source_spec = ("select", compile_select(sub_sel, search_path=search_path))
        case src_tbl:
            src_is_temp = src_tbl.__pg_temp_mode__ is not None
            src_schema = None if src_is_temp else (src_tbl.__pg_schema__ or search_path)
            source_spec = ("table", (src_schema, src_tbl.__pg_table__, src_is_temp))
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
