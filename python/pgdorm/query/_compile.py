from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, assert_never, runtime_checkable

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, RustExpr, qualify_table
from pgdorm.query._compose import LateralJsonb, NestedRecords, SetOp, WithQuery
from pgdorm.query._cti import compile_cti_insert, compile_insert_subtype
from pgdorm.query._joins import (
    CteSource,
    JoinLintError,
    JoinSpec,
    OnJoin,
    ScalarSource,
    TableSource,
    UsingJoin,
)
from pgdorm.query._statements import (
    AllTableCols,
    CurrvalRef,
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Merge,
    MergeClause,
    MergeMatchedDelete,
    MergeMatchedUpdate,
    MergeNotMatchedDoNothing,
    MergeNotMatchedInsert,
    MergeSelectSource,
    MergeUnnestSource,
    OnConflictDoNothing,
    OnConflictDoSelect,
    OnConflictDoUpdate,
    OnConflictSpec,
    Select,
    SelectedCols,
    SelectedExprs,
    Statement,
    UnsafeDmlError,
    Update,
    insert_many,
    quote_ident,
)
from pgdorm.schema import Col, CtiSubtypeInfo, Expr, StiVariantInfo, Table

PoolMode = Literal["direct", "transaction"]
CopyOnError = Literal["stop", "ignore", "set_null"]


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    sql: str
    shape_hash: int
    param_types: tuple[str, ...]
    cacheable: bool
    requires_pg19: bool
    op_tag: str | None = None


@runtime_checkable
class _BoundQueryProto(Protocol):
    def _compile_bound(self, *, search_path: str | None) -> RustCompiledQuery: ...
    @property
    def _bound_hydrate_cls(self) -> type[Table] | None: ...


def compile(
    stmt: Statement[Any]
    | _BoundQueryProto
    | SetOp
    | WithQuery
    | LateralJsonb
    | NestedRecords[Any, Any],
    *,
    search_path: str | None = None,
) -> CompiledQuery:
    """Dry-run compile a typed pgdorm statement without touching PostgreSQL."""
    q = compile_statement(stmt, search_path=search_path)
    return CompiledQuery(
        sql=q.sql,
        shape_hash=q.shape_hash,
        param_types=tuple(q.param_types),
        cacheable=q.cacheable,
        requires_pg19=q.requires_pg19,
        op_tag=q.op_tag,
    )


def _resolve_schema(tbl: type[Table], search_path: str | None) -> str | None:
    if tbl.__pg_temp_mode__ is not None:
        return "pg_temp"
    return tbl.__pg_schema__ or search_path


def compile_type_table_seed(
    tbl: type[Table],
    *,
    search_path: str | None = None,
) -> tuple[str, RustCompiledQuery]:
    pk_name = f"{tbl.__pg_table__}_id"
    pk_col = tbl.__pg_columns__[pk_name]
    schema = tbl.__pg_schema__ or search_path
    compiled = RustCompiledQuery.compile_type_table_seed(
        schema,
        tbl.__pg_table__,
        pk_name,
        pk_col.pg_type,
        list(tbl.__pg_type_seeds__),
    )
    return compiled.sql, compiled


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    for_values: str | None = None,
    default: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    schema = parent.__pg_schema__ or search_path
    return RustCompiledDdl.create_partition(
        schema,
        parent.__pg_table__,
        name,
        for_values=for_values,
        is_default=default,
    )


def compile_copy_to(
    source: type[Table] | Select[Any],
    *,
    search_path: str | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    match source:
        case Select():
            compiled = _compile_select(source, search_path=search_path)
            if compiled.param_types:
                raise ValueError(
                    "copy_to_arrow requires a Table or parameter-free Select; "
                    "use db.arrow(stmt) for parameterized queries."
                )
            if not isinstance(source._source, TableSource):
                raise ValueError("copy_to_arrow requires a Table-backed Select")
            tbl = source._source.table
            match source._projection:
                case SelectedCols(cols=cols):
                    col_specs = [
                        (col_name, tbl.__pg_columns__[col_name].pg_type) for _, col_name in cols
                    ]
                case AllTableCols():
                    col_specs = [
                        (name, tbl.__pg_columns__[name].pg_type) for name in tbl.__pg_column_order__
                    ]
                case SelectedExprs():
                    raise ValueError(
                        "copy_to_arrow requires column projections; "
                        "use db.arrow(stmt) for expressions."
                    )
                case _:
                    assert_never(source._projection)
            sql_body = compiled.sql
            return f"COPY ({sql_body}) TO STDOUT (FORMAT binary)", col_specs
        case _:
            tbl = source
            schema = _resolve_schema(tbl, search_path)
            q_table = qualify_table(schema, tbl.__pg_table__)
            col_specs = [
                (name, tbl.__pg_columns__[name].pg_type) for name in tbl.__pg_column_order__
            ]
            cols_sql = ", ".join(quote_ident(n) for n, _ in col_specs)
            return f"COPY {q_table} ({cols_sql}) TO STDOUT (FORMAT binary)", col_specs


def compile_copy_from(
    table: type[Table],
    *,
    columns: Sequence[Col[Any]] | None = None,
    on_error: CopyOnError = "stop",
    search_path: str | None = None,
) -> tuple[str, list[str], bool, bool]:
    schema = _resolve_schema(table, search_path)
    q_table = qualify_table(schema, table.__pg_table__)
    if columns is not None:
        col_objs = list(columns)
    else:
        col_objs = [
            table.__pg_columns__[name]
            for name in table.__pg_column_order__
            if table.__pg_columns__[name].generated is None
            and not table.__pg_columns__[name].identity
            and not table.__pg_columns__[name].server_managed
        ]
    if not col_objs:
        raise ValueError(f"No writable columns selected for COPY INTO {table.__name__}")
    cols_sql = ", ".join(quote_ident(c.name) for c in col_objs)
    col_types = [c.pg_type for c in col_objs]
    match on_error:
        case "stop":
            return (
                f"COPY {q_table} ({cols_sql}) FROM STDIN (FORMAT binary)",
                col_types,
                False,
                False,
            )
        case "ignore":
            return (
                f"COPY {q_table} ({cols_sql}) FROM STDIN (FORMAT text, ON_ERROR ignore)",
                col_types,
                True,
                False,
            )
        case "set_null":
            return (
                f"COPY {q_table} ({cols_sql}) FROM STDIN (FORMAT text, ON_ERROR set_null)",
                col_types,
                True,
                True,
            )
        case _:
            assert_never(on_error)


def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[T],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = "direct",
    index_on: Sequence[Col[Any]] = (),
    analyze: bool = True,
) -> list[RustCompiledQuery]:
    if table.__pg_temp_mode__ is None:
        raise ValueError(f"{table.__name__} must be declared with `temp=True` to use stage()")
    if pool_mode == "transaction" and table.__pg_temp_mode__ == "delete_rows":
        raise ValueError(
            f"{table.__name__} uses `on_commit='delete_rows'`, which is incompatible with "
            "pool_mode='transaction' (PgBouncer can swap backend connections between "
            "transactions). Declare the staging table with `on_commit='drop'` instead."
        )
    init_key = f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ == "delete_rows" else None
    batch = RustCompiledQuery.compile_temp_ddl(table._to_ir_spec(), temp_init_key=init_key)
    if rows:
        batch.append(compile_statement(insert_many(table, rows), search_path=search_path))
    if index_on:
        col_names = [c.name for c in index_on]
        idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
        idx_key = (
            f"temp_idx:{table.__pg_table__}:{idx_name}"
            if table.__pg_temp_mode__ == "delete_rows"
            else None
        )
        batch.append(
            RustCompiledQuery.compile_temp_index(
                table.__pg_table__, idx_name, col_names, temp_init_key=idx_key
            )
        )
    if analyze:
        batch.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return batch


def relation_filter(
    tbl: type[Table],
    *,
    qualifier: str | None = None,
    include_user_filters: bool = True,
) -> Expr | None:
    """Return implicit default predicates for `tbl` (STI discriminator + `default_filter`s)."""
    combined: Expr | None = None
    if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
        sti_info = tbl.__pg_inheritance__
        col = tbl.__pg_columns__[sti_info.discriminator_col]
        if qualifier is not None:
            col = col._with_alias(qualifier)
        combined = col == sti_info.variant
    if include_user_filters and tbl.__pg_filters__:
        target: Any = tbl.alias(qualifier) if qualifier is not None else tbl
        for fn in tbl.__pg_filters__:
            combined = _and_filter(combined, fn(target))
    return combined


def _and_filter(base: Expr | None, extra: Expr | None) -> Expr | None:
    if base is None:
        return extra
    if extra is None:
        return base
    return base & extra


def _compile_join_spec(
    j: JoinSpec, *, search_path: str | None, include_user_filters: bool = True
) -> tuple[
    str,
    str | None,
    str,
    str | None,
    list[str] | None,
    list[tuple[str, str, str, str]] | None,
    Any,
]:
    match j.target:
        case TableSource(table=j_tbl, alias=j_alias):
            j_schema = _resolve_schema(j_tbl, search_path)
            j_name = j_tbl.__pg_table__
            rel_f = relation_filter(
                j_tbl, qualifier=j_alias, include_user_filters=include_user_filters
            )
            extra_filter = rel_f._rust if rel_f is not None else None
        case CteSource(name=cte_name):
            j_schema = None
            j_name = cte_name
            j_alias = None
            extra_filter = None
        case _:
            assert_never(j.target)
    match j.predicate:
        case UsingJoin(cols=ucols):
            using_cols: list[str] | None = list(ucols)
            on_pairs: list[tuple[str, str, str, str]] | None = None
        case OnJoin(pairs=opairs):
            using_cols = None
            on_pairs = list(opairs)
        case _:
            assert_never(j.predicate)
    return (j.kind, j_schema, j_name, j_alias, using_cols, on_pairs, extra_filter)


def _compile_select(stmt: Select[Any], *, search_path: str | None) -> RustCompiledQuery:
    if stmt._allow_seq_scan_reason is None:
        for j in stmt._joins:
            if j.lint_warning is not None:
                raise JoinLintError(j.lint_warning)

    use_user_filters = stmt._unfiltered_reason is None
    eff_filter = stmt._filter
    match stmt._source:
        case TableSource(table=tbl, alias=table_alias):
            schema = _resolve_schema(tbl, search_path)
            table_name = tbl.__pg_table__
            eff_filter = _and_filter(
                relation_filter(tbl, qualifier=table_alias, include_user_filters=use_user_filters),
                eff_filter,
            )
        case CteSource(name=cte_name):
            tbl = None
            schema = None
            table_name = cte_name
            table_alias = None
        case ScalarSource():
            tbl = None
            schema = None
            table_name = ""
            table_alias = None
        case _:
            assert_never(stmt._source)

    match stmt._projection:
        case AllTableCols():
            cols: list[tuple[str | None, str]] = (
                [
                    (table_alias or tbl.__pg_columns__[c].owner.__pg_table__, c)
                    for c in tbl.__pg_column_order__
                ]
                if tbl is not None
                else []
            )
            if tbl is not None and tbl.__pg_optimistic_lock__:
                cols.append((table_alias or tbl.__pg_table__, "xmin"))
            select_exprs: list[tuple[Any, str | None]] | None = None
        case SelectedCols(cols=proj_cols):
            cols = list(proj_cols)
            select_exprs = None
        case SelectedExprs(exprs=proj_exprs):
            cols = []
            select_exprs = list(proj_exprs)
        case _:
            assert_never(stmt._projection)

    joins_spec = (
        [
            _compile_join_spec(j, search_path=search_path, include_user_filters=use_user_filters)
            for j in stmt._joins
        ]
        if stmt._joins
        else None
    )
    group_by_spec: list[tuple[str, list[list[Any]]]] | None = (
        [(str(g.kind), [list(s) for s in g.sets]) for g in stmt._group_by]
        if stmt._group_by
        else None
    )
    for_lock_spec = (
        (stmt._for_lock.mode, list(stmt._for_lock.of_tables), stmt._for_lock.wait)
        if stmt._for_lock is not None
        else None
    )
    return RustCompiledQuery.compile_select(
        schema,
        table_name,
        cols,
        joins_spec,
        eff_filter._rust if eff_filter is not None else None,
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None,
        stmt._limit,
        stmt._tag,
        table_alias=table_alias,
        select_exprs=select_exprs,
        group_by=group_by_spec,
        having=stmt._having._rust if stmt._having is not None else None,
        qualify=stmt._qualify._rust if stmt._qualify is not None else None,
        for_lock=for_lock_spec,
        is_cte_ref=isinstance(stmt._source, CteSource),
    )


def exists(sub: Select[Any]) -> Expr:
    """Build a typed PostgreSQL `EXISTS (SELECT ...)` predicate (E2)."""
    return Expr(RustExpr.exists(_compile_select(sub, search_path=None), False))


def not_exists(sub: Select[Any]) -> Expr:
    """Build a typed PostgreSQL `NOT EXISTS (SELECT ...)` predicate (E2)."""
    return Expr(RustExpr.exists(_compile_select(sub, search_path=None), True))


def subquery(sub: Select[Any], *, pg_type: str | None = None) -> Expr:
    """Build a typed PostgreSQL scalar subquery `(SELECT ...)` expression (E2)."""
    return Expr(RustExpr.scalar_subquery(_compile_select(sub, search_path=None)), pg_type=pg_type)


def in_subquery(lhs: Col[Any] | Expr, sub: Select[Any]) -> Expr:
    """Build a typed PostgreSQL `lhs IN (SELECT ...)` predicate (E2)."""
    lhs_rust = lhs._rust_col() if isinstance(lhs, Col) else lhs._rust
    return Expr(RustExpr.in_subquery(lhs_rust, _compile_select(sub, search_path=None), False))


def not_in_subquery(lhs: Col[Any] | Expr, sub: Select[Any]) -> Expr:
    """Build a typed PostgreSQL `lhs NOT IN (SELECT ...)` predicate (E2)."""
    lhs_rust = lhs._rust_col() if isinstance(lhs, Col) else lhs._rust
    return Expr(RustExpr.in_subquery(lhs_rust, _compile_select(sub, search_path=None), True))


def _encode_set_pairs(
    tbl: type[Table], pairs: Sequence[tuple[str, Any]]
) -> tuple[list[str], list[Any], list[Any]]:
    set_cols = [k for k, _ in pairs]
    set_vals: list[Any] = []
    set_types: list[Any] = []
    for k, v in pairs:
        if isinstance(v, Expr):
            set_vals.append(v._rust)
            set_types.append("__expr__")
        elif isinstance(v, Col):
            set_vals.append(v._rust_col())
            set_types.append("__expr__")
        else:
            col = tbl.__pg_columns__[k]
            set_vals.append(col._bind_value(v))
            set_types.append(col.rust_pg_type)
    return set_cols, set_vals, set_types


def _compile_on_conflict(
    tbl: type[Table],
    spec: OnConflictSpec | None,
) -> tuple[str, list[str], Any] | None:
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
    clause: MergeClause,
) -> tuple[bool, str, list[tuple[str, str]]]:
    match clause:
        case MergeMatchedUpdate(sets=sets):
            return (True, "update", list(sets))
        case MergeMatchedDelete():
            return (True, "delete", [])
        case MergeNotMatchedInsert(columns=cols):
            return (False, "insert", list(cols))
        case MergeNotMatchedDoNothing():
            return (False, "do_nothing", [])
        case _:
            assert_never(clause)


def _is_col_omitted(inst: Table, col_idx: int, c: Col[Any], val: Any) -> bool:
    if (inst._pg_omitted_mask >> col_idx) & 1:
        return True
    return (
        val is None
        and not c.nullable
        and (c.identity or c.default_sql is not None or c.server_managed)
    )


def _compile_insert(stmt: Insert[Any, Any], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if isinstance(tbl.__pg_inheritance__, CtiSubtypeInfo):
        return compile_cti_insert(stmt, search_path=search_path)
    inst = stmt._instance
    if inst is None:
        raise ValueError("Insert statement has no .values(...) attached")
    schema = _resolve_schema(tbl, search_path)
    ins_cols: list[str] = []
    vals: list[Any] = []
    types: list[Any] = []
    for col_idx, name in enumerate(tbl.__pg_column_order__):
        c = tbl.__pg_columns__[name]
        if c.generated is not None:
            continue
        val = getattr(inst, c.slot_name)
        if isinstance(val, CurrvalRef):
            ref_schema = val.table.__pg_schema__ or search_path
            ins_cols.append(c.name)
            vals.append((ref_schema, val.table.__pg_table__, val.column))
            types.append("__currval__")
            continue
        if _is_col_omitted(inst, col_idx, c, val):
            continue
        ins_cols.append(c.name)
        vals.append(c._bind_value(val))
        types.append(c.rust_pg_type)
    returning = [(r.kind, r.column) for r in stmt._returning]
    on_conflict = _compile_on_conflict(tbl, stmt._on_conflict)
    return RustCompiledQuery.compile_insert(
        schema, tbl.__pg_table__, ins_cols, vals, types, returning, on_conflict, stmt._tag
    )


def _compile_insert_many(
    stmt: InsertMany[Any, Any], *, search_path: str | None
) -> RustCompiledQuery:
    if not stmt._instances:
        raise ValueError("insert_many requires at least 1 row")
    tbl = stmt._table
    schema = _resolve_schema(tbl, search_path)
    im_cols: list[str] = []
    col_types: list[Any] = []
    col_arrays: list[list[Any]] = []
    col_defaults: list[tuple[list[bool], str | None] | None] = []
    has_mixed_default = False
    for col_idx, name in enumerate(tbl.__pg_column_order__):
        c = tbl.__pg_columns__[name]
        if c.generated is not None:
            continue
        col_vals = [getattr(inst, c.slot_name) for inst in stmt._instances]
        omitted = [
            _is_col_omitted(inst, col_idx, c, v)
            for inst, v in zip(stmt._instances, col_vals, strict=True)
        ]
        if all(omitted):
            continue
        im_cols.append(c.name)
        col_types.append(c.rust_pg_type)
        col_arrays.append([c._bind_value(v) for v in col_vals])
        if any(omitted):
            has_mixed_default = True
            if c.default_sql is not None:
                def_expr: str | None = c.default_sql
            else:
                def_expr = None
            col_defaults.append(([not flag for flag in omitted], def_expr))
        else:
            col_defaults.append(None)
    returning = [(r.kind, r.column) for r in stmt._returning]
    on_conflict = _compile_on_conflict(tbl, stmt._on_conflict)
    return RustCompiledQuery.compile_insert_many(
        schema,
        tbl.__pg_table__,
        im_cols,
        col_types,
        col_arrays,
        returning,
        stmt._tag,
        col_defaults if has_mixed_default else None,
        on_conflict,
    )


def _compile_update(stmt: Update[Any, Any], *, search_path: str | None) -> RustCompiledQuery:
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
    eff_filter = _and_filter(
        relation_filter(tbl, include_user_filters=(stmt._unfiltered_reason is None)), stmt._filter
    )
    returning = [(r.kind, r.column) for r in stmt._returning]
    return RustCompiledQuery.compile_update(
        _resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        set_cols,
        set_vals,
        set_types,
        eff_filter._rust if eff_filter is not None else None,
        returning,
        stmt._tag,
    )


def _compile_delete(stmt: Delete[Any, Any], *, search_path: str | None) -> RustCompiledQuery:
    tbl = stmt._table
    if stmt._filter is None and stmt._allow_full_table_reason is None:
        raise UnsafeDmlError(
            f"Refusing to compile DELETE on {tbl.__pg_table__!r} without a .where(...) "
            "predicate. Add .where(...) or call .allow_full_table(reason=...) if a "
            "full-table delete is intended."
        )
    eff_filter = _and_filter(
        relation_filter(tbl, include_user_filters=(stmt._unfiltered_reason is None)), stmt._filter
    )
    returning = [(r.kind, r.column) for r in stmt._returning]
    return RustCompiledQuery.compile_delete(
        _resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        eff_filter._rust if eff_filter is not None else None,
        returning,
        stmt._tag,
    )


def _compile_merge(stmt: Merge[Any, Any, Any], *, search_path: str | None) -> RustCompiledQuery:
    if stmt._source is None:
        raise ValueError("Merge statement requires .using(SourceTable)")
    if not stmt._on:
        raise ValueError("Merge statement requires .on(...) join columns")
    tbl = stmt._table
    match stmt._source:
        case MergeUnnestSource(table=src_tbl, rows=rows):
            src_cols: list[str] = []
            src_types: list[Any] = []
            src_arrays: list[list[Any]] = []
            for col_idx, name in enumerate(src_tbl.__pg_column_order__):
                c = src_tbl.__pg_columns__[name]
                if c.generated is not None:
                    continue
                col_vals = [getattr(r, c.slot_name) for r in rows]
                if all(
                    _is_col_omitted(r, col_idx, c, v) for r, v in zip(rows, col_vals, strict=True)
                ):
                    continue
                src_cols.append(c.name)
                src_types.append(c.rust_pg_type)
                src_arrays.append([c._bind_value(v) for v in col_vals])
            source_spec: tuple[str, Any] = ("unnest", (src_cols, src_types, src_arrays))
        case MergeSelectSource(stmt=sub_sel):
            source_spec = ("select", _compile_select(sub_sel, search_path=search_path))
        case src_tbl:
            src_is_temp = src_tbl.__pg_temp_mode__ is not None
            src_schema = None if src_is_temp else (src_tbl.__pg_schema__ or search_path)
            source_spec = ("table", (src_schema, src_tbl.__pg_table__, src_is_temp))
    clauses = [_compile_merge_clause(c) for c in stmt._clauses]
    returning = [(r.kind, r.column) for r in stmt._returning]
    target_rel_f = relation_filter(
        tbl, qualifier="t", include_user_filters=(stmt._unfiltered_reason is None)
    )
    return RustCompiledQuery.compile_merge(
        _resolve_schema(tbl, search_path),
        tbl.__pg_table__,
        source_spec,
        list(stmt._on),
        clauses,
        returning,
        target_filter=target_rel_f._rust if target_rel_f is not None else None,
        tag=stmt._tag,
    )


def _compile_set_op(stmt: SetOp, *, search_path: str | None) -> RustCompiledQuery:
    left_q = _compile_subquery(stmt._left, search_path=search_path)
    right_q = _compile_subquery(stmt._right, search_path=search_path)
    order_spec = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None
    )
    return RustCompiledQuery.compile_set_op(
        stmt._op,
        left_q,
        right_q,
        order_by=order_spec,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def _compile_subquery(q: Select[Any] | SetOp, *, search_path: str | None) -> RustCompiledQuery:
    match q:
        case Select():
            return _compile_select(q, search_path=search_path)
        case SetOp():
            return _compile_set_op(q, search_path=search_path)
        case _:
            assert_never(q)


def _compile_with_query(stmt: WithQuery, *, search_path: str | None) -> RustCompiledQuery:
    cte_specs: list[Any] = []
    for c in stmt._ctes:
        base_q = _compile_subquery(c.base, search_path=search_path)
        rec_step = (
            (c.recursive_step[0], _compile_subquery(c.recursive_step[1], search_path=search_path))
            if c.recursive_step is not None
            else None
        )
        search_spec = (
            (c.search[0], list(c.search[1]), c.search[2]) if c.search is not None else None
        )
        cycle_spec = (list(c.cycle[0]), c.cycle[1], c.cycle[2]) if c.cycle is not None else None
        cte_specs.append(
            (
                c.name,
                list(c.columns),
                c.recursive,
                c.materialized,
                base_q,
                rec_step,
                search_spec,
                cycle_spec,
            )
        )
    main_q = _compile_subquery(stmt._main, search_path=search_path)
    return RustCompiledQuery.compile_with_ctes(cte_specs, main_q, tag=stmt._tag)


def _compile_lateral_jsonb(stmt: LateralJsonb, *, search_path: str | None) -> RustCompiledQuery:
    p_schema = _resolve_schema(stmt._parent, search_path)
    c_schema = _resolve_schema(stmt._child, search_path)
    child_order = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._child_order_by]
        if stmt._child_order_by
        else None
    )
    order_by = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None
    )
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = _and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_lateral_jsonb(
        p_schema,
        stmt._parent.__pg_table__,
        [c.name for c in stmt._parent_cols],
        stmt._parent_key.name,
        c_schema,
        stmt._child.__pg_table__,
        stmt._child_fk.name,
        list(stmt._json_fields),
        stmt._alias,
        child_order_by=child_order,
        parent_filter=eff_parent_filter._rust if eff_parent_filter is not None else None,
        child_filter=eff_child_filter._rust if eff_child_filter is not None else None,
        order_by=order_by,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def _compile_nested_records(
    stmt: NestedRecords[Any, Any], *, search_path: str | None
) -> RustCompiledQuery:
    p_schema = _resolve_schema(stmt._parent, search_path)
    c_schema = _resolve_schema(stmt._child, search_path)
    parent_cols = list(stmt._parent.__pg_column_order__)
    if stmt._parent.__pg_optimistic_lock__:
        parent_cols.append("xmin")
    child_cols = list(stmt._child.__pg_column_order__)
    if stmt._child.__pg_optimistic_lock__:
        child_cols.append("xmin")
    child_order = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._child_order_by]
        if stmt._child_order_by
        else None
    )
    order_by = (
        [(o.table, o.column, o.descending, o.nulls_last) for o in stmt._order_by]
        if stmt._order_by
        else None
    )
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = _and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_nested_records(
        p_schema,
        stmt._parent.__pg_table__,
        parent_cols,
        stmt._parent_key.name,
        c_schema,
        stmt._child.__pg_table__,
        child_cols,
        stmt._child_fk.name,
        stmt._alias,
        child_order_by=child_order,
        parent_filter=eff_parent_filter._rust if eff_parent_filter is not None else None,
        child_filter=eff_child_filter._rust if eff_child_filter is not None else None,
        order_by=order_by,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def hydration_target(
    stmt: Statement[Any]
    | _BoundQueryProto
    | SetOp
    | WithQuery
    | LateralJsonb
    | NestedRecords[Any, Any],
) -> type[Table] | tuple[type[Table], type[Table]] | None:
    """Pure function returning the hydration target class (or `(Parent, Child)` pair) or `None`."""
    if isinstance(stmt, _BoundQueryProto):
        return stmt._bound_hydrate_cls
    match stmt:
        case NestedRecords():
            return (stmt._parent, stmt._child)
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            return tbl
        case Select() | SetOp() | WithQuery() | LateralJsonb():
            return None
        case Insert() | InsertMany() | InsertSubtype() | Update() | Delete() | Merge():
            return stmt._table if stmt._hydrate_table else None
        case _:
            assert_never(stmt)


def _result_formats_for_stmt(
    stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb | NestedRecords[Any, Any],
) -> list[int] | None:
    cols: list[Col[Any] | None] | None = None
    match stmt:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            cols = [tbl.__pg_columns__[n] for n in tbl.__pg_column_order__]
            if tbl.__pg_optimistic_lock__:
                cols.append(None)
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            by_tbl: dict[str, type[Table]] = {tbl.__pg_table__: tbl}
            for j in stmt._joins:
                if isinstance(j.target, TableSource):
                    by_tbl[j.target.table.__pg_table__] = j.target.table
            cols = [
                by_tbl[t].__pg_columns__.get(cname)
                if t is not None and t in by_tbl
                else tbl.__pg_columns__.get(cname)
                for t, cname in sel_cols
            ]
        case Insert() | InsertMany() | InsertSubtype() | Update() | Delete():
            if stmt._hydrate_table:
                cols = [stmt._table.__pg_columns__[n] for n in stmt._table.__pg_column_order__]
                if stmt._table.__pg_optimistic_lock__:
                    cols.append(None)
            elif stmt._returning:
                cols = [stmt._table.__pg_columns__.get(r.column) for r in stmt._returning]
        case _:
            return None
    if cols is not None and any(c is not None and c.pg_type.startswith("custom:") for c in cols):
        return [0 if c is not None and c.pg_type.startswith("custom:") else 1 for c in cols]
    return None


def _attach_custom_result_formats(
    stmt: Statement[Any] | SetOp | WithQuery | LateralJsonb | NestedRecords[Any, Any],
    compiled: RustCompiledQuery,
) -> RustCompiledQuery:
    formats = _result_formats_for_stmt(stmt)
    if formats is not None:
        return compiled.with_result_formats(formats)
    return compiled


def compile_statement(
    stmt: Statement[Any]
    | _BoundQueryProto
    | SetOp
    | WithQuery
    | LateralJsonb
    | NestedRecords[Any, Any],
    *,
    search_path: str | None = None,
) -> RustCompiledQuery:
    if isinstance(stmt, _BoundQueryProto):
        return stmt._compile_bound(search_path=search_path)
    match stmt:
        case Select():
            compiled = _compile_select(stmt, search_path=search_path)
        case SetOp():
            compiled = _compile_set_op(stmt, search_path=search_path)
        case WithQuery():
            compiled = _compile_with_query(stmt, search_path=search_path)
        case LateralJsonb():
            compiled = _compile_lateral_jsonb(stmt, search_path=search_path)
        case NestedRecords():
            compiled = _compile_nested_records(stmt, search_path=search_path)
        case Insert():
            compiled = _compile_insert(stmt, search_path=search_path)
        case InsertSubtype():
            compiled = compile_insert_subtype(stmt, search_path=search_path)
        case InsertMany():
            compiled = _compile_insert_many(stmt, search_path=search_path)
        case Update():
            compiled = _compile_update(stmt, search_path=search_path)
        case Delete():
            compiled = _compile_delete(stmt, search_path=search_path)
        case Merge():
            compiled = _compile_merge(stmt, search_path=search_path)
        case _:
            assert_never(stmt)
    compiled = _attach_custom_result_formats(stmt, compiled)
    timeout_ms: int | None = getattr(stmt, "_timeout_ms", None)
    if timeout_ms is not None:
        compiled = compiled.with_statement_timeout(timeout_ms)
    return compiled
