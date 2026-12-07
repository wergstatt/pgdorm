from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal, Protocol, assert_never, overload, runtime_checkable

from pgdorm._pgdorm import RustCompiledQuery, RustExpr, RustPgType, qualify_table, quote_ident
from pgdorm.enums import CopyOnError, OnCommit, PoolMode, TableLockMode, _require_enum
from pgdorm.model import AnyTable, ColBase, Expr, QueryBuildError, StiVariantInfo, Table
from pgdorm.query._compile_dml import (
    _compile_on_conflict,
    compile_delete,
    compile_insert,
    compile_insert_many,
    compile_merge,
    compile_update,
)
from pgdorm.query._compile_select import (
    and_filter,
    compile_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compile_specs import (
    CteCompileSpec,
    CteCycleSpec,
    CteSearchSpec,
    LateralJsonbCompileSpec,
)
from pgdorm.query._compose import (
    Cte,
    LateralJsonb,
    SetOp,
    SetOpBase,
    WithQuery,
    WriteCte,
    WriteWithQuery,
)
from pgdorm.query._cti import compile_insert_subtype
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    InsertSubtype,
    Merge,
    Update,
    _build_insert_many,
)
from pgdorm.query._insert_select import (
    InsertFromSelect,
    InsertSourceQuery,
    compile_insert_from_select,
)
from pgdorm.query._joins import CteSource, LateralSource, TableSource
from pgdorm.query._select import AllTableCols, QueryRow, Select, SelectedCols, select_expr
from pgdorm.query._select_cols import Executable, Returning, SelectedExprs, _TaggableMixin


def _visit_target(
    target: object,
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    if isinstance(target, WriteCte):
        if target.name not in bound:
            raise QueryBuildError(
                f"Writable CTE {target.name!r} is referenced without being attached; "
                f"wrap the statement in pg.with_({target.name}, query=...)"
            )
        return
    if not isinstance(target, Cte) or target.name in bound:
        return
    existing = seen.get(target.name)
    if existing is not None:
        if existing is not target:
            raise QueryBuildError(f"Duplicate CTE name {target.name!r} referenced in query")
        return
    inner_bound = bound | {target.name}
    _visit_node(target.base, inner_bound, seen, order)
    if target.recursive_step is not None:
        _visit_node(target.recursive_step[1], inner_bound, seen, order)
    seen[target.name] = target
    order.append(target)


def _visit_select(
    node: Select[object],
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    if isinstance(node._source, CteSource) and node._source.target is not None:
        _visit_target(node._source.target, bound, seen, order)
    for j in node._joins:
        if isinstance(j.target, CteSource) and j.target.target is not None:
            _visit_target(j.target.target, bound, seen, order)
        elif isinstance(j.target, LateralSource) and isinstance(j.target.subquery, Select):
            _visit_select(j.target.subquery, bound, seen, order)


def _visit_node(
    node: object,
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    match node:
        case Returning():
            _visit_node(node._stmt, bound, seen, order)
        case Select():
            _visit_select(node, bound, seen, order)
        case SetOpBase():
            _visit_node(node._left, bound, seen, order)
            _visit_node(node._right, bound, seen, order)
        case Update():
            for src in node._from_tables:
                _visit_target(src, bound, seen, order)
        case Delete():
            for src in node._using_tables:
                _visit_target(src, bound, seen, order)
        case InsertFromSelect():
            _visit_node(node._source, bound, seen, order)
        case _:
            return


def collect_unbound_ctes(node: object, *, bound: frozenset[str] = frozenset()) -> tuple[Cte, ...]:
    """Collect referenced read `Cte`s in topological order; reject unbound `WriteCte`s."""
    seen: dict[str, Cte] = {}
    order: list[Cte] = []
    _visit_node(node, bound, seen, order)
    return tuple(order)


def compile_copy_to(
    source: type[Table] | Select[QueryRow],
    *,
    search_path: str | None = None,
) -> tuple[str, list[tuple[str, RustPgType]]]:
    match source:
        case Select():
            compiled = compile_select(source, search_path=search_path)
            if compiled.param_types:
                raise ValueError(
                    "copy_to_arrow requires a Table or parameter-free Select; "
                    "use db.arrow(stmt) for parameterized queries."
                )
            if not isinstance(source._source, TableSource):
                raise ValueError("copy_to_arrow requires a Table-backed Select")  # noqa: TRY004
            tbl = source._source.table
            match source._projection:
                case SelectedCols(cols=cols):
                    col_specs = [
                        (col_name, tbl.__pg_columns__[col_name].rust_pg_type)
                        for _, col_name in cols
                    ]
                case AllTableCols():
                    col_specs = [
                        (name, tbl.__pg_columns__[name].rust_pg_type)
                        for name in tbl.__pg_column_order__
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
            schema = resolve_schema(tbl, search_path)
            q_table = qualify_table(schema, tbl.__pg_table__)
            col_specs = [
                (name, tbl.__pg_columns__[name].rust_pg_type) for name in tbl.__pg_column_order__
            ]
            cols_sql = ", ".join(quote_ident(n) for n, _ in col_specs)
            return f"COPY {q_table} ({cols_sql}) TO STDOUT (FORMAT binary)", col_specs


def compile_copy_from(
    table: type[Table],
    *,
    columns: Sequence[ColBase] | None = None,
    on_error: CopyOnError = CopyOnError.STOP,
    search_path: str | None = None,
) -> tuple[str, list[RustPgType], bool, bool]:
    _require_enum(on_error, CopyOnError, param="on_error")
    schema = resolve_schema(table, search_path)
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
    col_types = [c.rust_pg_type for c in col_objs]
    match on_error:
        case CopyOnError.STOP:
            opts, is_text, is_sn = "FORMAT binary", False, False
        case CopyOnError.IGNORE:
            opts, is_text, is_sn = "FORMAT text, ON_ERROR ignore", True, False
        case CopyOnError.SET_NULL:
            opts, is_text, is_sn = "FORMAT text, ON_ERROR set_null", True, True
        case _:
            assert_never(on_error)
    return f"COPY {q_table} ({cols_sql}) FROM STDIN ({opts})", col_types, is_text, is_sn


def compile_set_op(stmt: SetOpBase, *, search_path: str | None) -> RustCompiledQuery:
    left_q = compile_subquery(stmt._left, search_path=search_path)
    right_q = compile_subquery(stmt._right, search_path=search_path)
    return RustCompiledQuery.compile_set_op(
        stmt._op,
        left_q,
        right_q,
        order_by=stmt._order_by or None,
        limit=stmt._limit,
        tag=stmt._tag,
    )


def compile_subquery(
    q: Select[object] | SetOpBase, *, search_path: str | None
) -> RustCompiledQuery:
    match q:
        case Select():
            return compile_select(q, search_path=search_path)
        case SetOpBase():
            return compile_set_op(q, search_path=search_path)
        case _:
            assert_never(q)


def _compile_cte_spec(
    c: Cte | WriteCte,
    *,
    search_path: str | None,
    compile_body: Callable[[Executable[object] | SetOpBase], RustCompiledQuery],
) -> CteCompileSpec:
    if isinstance(c, WriteCte):
        return CteCompileSpec(
            name=c.name,
            columns=list(c.columns),
            materialized=c.materialized,
            base=compile_body(c.base),
        )
    return CteCompileSpec(
        name=c.name,
        columns=list(c.columns),
        recursive=c.recursive,
        materialized=c.materialized,
        base=compile_subquery(c.base, search_path=search_path),
        recursive_step=(
            (c.recursive_step[0], compile_subquery(c.recursive_step[1], search_path=search_path))
            if c.recursive_step is not None
            else None
        ),
        search=(
            CteSearchSpec(order=c.search[0], by_columns=list(c.search[1]), set_column=c.search[2])
            if c.search is not None
            else None
        ),
        cycle=(
            CteCycleSpec(columns=list(c.cycle[0]), set_column=c.cycle[1], using_column=c.cycle[2])
            if c.cycle is not None
            else None
        ),
    )


def _collect_extra_ctes(
    stmt: WithQuery[object] | WriteWithQuery[object],
) -> tuple[Cte, ...]:
    explicit = frozenset(c.name for c in stmt._ctes)
    extra: list[Cte] = []
    seen_extra: set[str] = set()
    roots: list[object] = []
    for c in stmt._ctes:
        roots.append(c.base)
        if isinstance(c, Cte) and c.recursive_step is not None:
            roots.append(c.recursive_step[1])
    roots.append(stmt._main)
    for root in roots:
        for h in collect_unbound_ctes(root, bound=explicit):
            if h.name not in seen_extra:
                seen_extra.add(h.name)
                extra.append(h)
    return tuple(extra)


def compile_with_query[RetT](
    stmt: WithQuery[RetT] | WriteWithQuery[RetT],
    *,
    search_path: str | None,
    compile_body: Callable[[Executable[object] | SetOpBase], RustCompiledQuery] | None = None,
) -> RustCompiledQuery:
    extra = _collect_extra_ctes(stmt)
    body_fn = compile_body or (
        lambda q: (
            compile_subquery(q, search_path=search_path)
            if isinstance(q, (Select, SetOpBase))
            else (_ for _ in ()).throw(TypeError(f"Unsupported CTE body: {type(q).__name__}"))
        )
    )
    all_ctes: tuple[Cte | WriteCte, ...] = (*extra, *stmt._ctes)
    cte_specs = [
        _compile_cte_spec(c, search_path=search_path, compile_body=body_fn) for c in all_ctes
    ]
    return RustCompiledQuery.compile_with_ctes(cte_specs, body_fn(stmt._main), tag=stmt._tag)


def compile_insert_source(
    q: InsertSourceQuery, *, search_path: str | None, hoist: bool = True
) -> RustCompiledQuery:
    if isinstance(q, WithQuery):
        return compile_with_query(q, search_path=search_path)
    if hoist and (hoisted := collect_unbound_ctes(q)):
        return compile_with_query(WithQuery(_ctes=hoisted, _main=q), search_path=search_path)
    return compile_subquery(q, search_path=search_path)


def compile_lateral_jsonb(stmt: LateralJsonb, *, search_path: str | None) -> RustCompiledQuery:
    use_user_filters = stmt._unfiltered_reason is None
    eff_parent_filter = and_filter(
        relation_filter(stmt._parent, include_user_filters=use_user_filters),
        stmt._filter,
    )
    eff_child_filter = relation_filter(
        stmt._child, qualifier="_c", include_user_filters=use_user_filters
    )
    return RustCompiledQuery.compile_lateral_jsonb(
        LateralJsonbCompileSpec(
            parent_schema=resolve_schema(stmt._parent, search_path),
            parent_table=stmt._parent.__pg_table__,
            parent_cols=[c.name for c in stmt._parent_cols],
            parent_key=stmt._parent_key.name,
            child_schema=resolve_schema(stmt._child, search_path),
            child_table=stmt._child.__pg_table__,
            child_fk=stmt._child_fk.name,
            json_fields=list(stmt._json_fields),
            alias=stmt._alias,
            child_order_by=stmt._child_order_by or None,
            parent_filter=eff_parent_filter._rust if eff_parent_filter is not None else None,
            child_filter=eff_child_filter._rust if eff_child_filter is not None else None,
            order_by=stmt._order_by or None,
            limit=stmt._limit,
            tag=stmt._tag,
            use_json=stmt._use_json,
        )
    )


type HydrationTarget = type[object] | None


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
    def _bound_hydrate_cls(self) -> HydrationTarget: ...


def compile(
    stmt: Executable[object],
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


def _validate_stage_args(
    table: type[Table], pool_mode: PoolMode, by_name: bool, exclude: Sequence[ColBase | str]
) -> None:
    _require_enum(pool_mode, PoolMode, param="pool_mode")
    if table.__pg_temp_mode__ is None:
        raise ValueError(f"{table.__name__} must be declared with `temp=True` to use stage()")
    if pool_mode is PoolMode.TRANSACTION and table.__pg_temp_mode__ is OnCommit.DELETE_ROWS:
        raise ValueError(
            f"{table.__name__} uses `on_commit=OnCommit.DELETE_ROWS`, which is incompatible with "
            "pool_mode=PoolMode.TRANSACTION (PgBouncer can swap backend connections between "
            "transactions). Declare the staging table with `on_commit=OnCommit.DROP` instead."
        )
    if not by_name and exclude:
        raise QueryBuildError("stage(exclude=...) requires by_name=True")
    if isinstance(exclude, str):
        raise QueryBuildError("stage(exclude=...) expects a sequence, not a bare str")


def _normalize_lock_timeout(timeout: str | timedelta) -> str:
    if isinstance(timeout, timedelta):
        ms = int(timeout.total_seconds() * 1000)
        if ms <= 0:
            raise ValueError("Transaction.lock(timeout=...) must be > 0ms")
        return f"{ms}ms"
    text = timeout.strip()
    if not text:
        raise ValueError("Transaction.lock(timeout=...) must be a non-empty PostgreSQL duration")
    return text


def _resolve_lock_targets(
    tables: Sequence[type[Table]], search_path: str | None
) -> list[tuple[str | None, str]]:
    if not tables:
        raise ValueError("Transaction.lock() requires at least one pg.Table class")
    targets: list[tuple[str | None, str]] = []
    for tbl in tables:
        if not (isinstance(tbl, type) and issubclass(tbl, Table)) or tbl.__pg_abstract__:
            raise TypeError(f"Transaction.lock() expects concrete pg.Table classes, got {tbl!r}")
        root = (
            tbl.__pg_inheritance__.root
            if isinstance(tbl.__pg_inheritance__, StiVariantInfo)
            else tbl
        )
        targets.append((resolve_schema(root, search_path), root.__pg_table__))
    return targets


def compile_lock_table_batch(
    tables: Sequence[type[Table]],
    *,
    mode: TableLockMode,
    timeout: str | timedelta | None = None,
    nowait: bool = False,
    reason: str | None = None,
    search_path: str | None = None,
) -> list[RustCompiledQuery]:
    """Validate and compile 1-RTT `set_config('lock_timeout', ..., true)` + `LOCK TABLE`."""
    _require_enum(mode, TableLockMode, param="mode")
    targets = _resolve_lock_targets(tables, search_path)
    if timeout is not None and nowait:
        raise ValueError("Transaction.lock() cannot combine timeout= with nowait=True")
    if timeout is None and not nowait:
        raise ValueError(
            "Transaction.lock() requires either timeout=... or nowait=True "
            "(unbounded lock waits are disallowed)"
        )
    if mode is TableLockMode.ACCESS_EXCLUSIVE and (reason is None or not reason.strip()):
        raise ValueError(
            "TableLockMode.ACCESS_EXCLUSIVE requires a non-empty reason=... explaining why "
            "blocking all readers and writers is necessary"
        )
    lock_q = RustCompiledQuery.compile_lock_table(targets, mode, nowait=nowait)
    if timeout is None:
        return [lock_q]
    timeout_str = _normalize_lock_timeout(timeout)
    set_q = compile_statement(
        select_expr(
            Expr(
                RustExpr.func(
                    "set_config",
                    [
                        RustExpr.param("lock_timeout", "text"),
                        RustExpr.param(timeout_str, "text"),
                        RustExpr.param(True, "bool"),
                    ],
                )
            )
        ),
        search_path=search_path,
    )
    return [set_q, lock_q]


@overload
def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[T],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: Literal[False] = False,
) -> list[RustCompiledQuery]: ...


@overload
def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: bool,
    exclude: Sequence[ColBase | str] = (),
) -> list[RustCompiledQuery]: ...


def compile_stage_batch[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    search_path: str | None = None,
    pool_mode: PoolMode = PoolMode.DIRECT,
    index_on: Sequence[ColBase] = (),
    analyze: bool = True,
    by_name: bool = False,
    exclude: Sequence[ColBase | str] = (),
) -> list[RustCompiledQuery]:
    _validate_stage_args(table, pool_mode, by_name, exclude)
    init_key = (
        f"temp:{table.__pg_table__}" if table.__pg_temp_mode__ is OnCommit.DELETE_ROWS else None
    )
    batch = RustCompiledQuery.compile_temp_ddl(table._to_ir_spec(), temp_init_key=init_key)
    if rows:
        stmt = _build_insert_many(table, rows, by_name=by_name, exclude=exclude)
        batch.append(compile_statement(stmt, search_path=search_path))
    if index_on:
        col_names = [c.name for c in index_on]
        idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
        idx_key = f"temp_idx:{table.__pg_table__}:{idx_name}" if init_key is not None else None
        batch.append(
            RustCompiledQuery.compile_temp_index(
                table.__pg_table__, idx_name, col_names, temp_init_key=idx_key
            )
        )
    if analyze:
        batch.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return batch


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class or `None`."""
    if isinstance(stmt, _BoundQueryProto):
        return stmt._bound_hydrate_cls
    if isinstance(stmt, Returning) and stmt._into is not None:
        return stmt._into
    target: Executable[object] | _TaggableMixin | SetOpBase = (
        stmt._stmt if isinstance(stmt, Returning) else stmt
    )
    out: HydrationTarget
    match target:
        case Select() if target._into is not None:
            out = target._into
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = tbl
        case SetOpBase() if target._into is not None:
            out = target._into
        case SetOpBase():
            left_h = hydration_target(target._left)
            right_h = hydration_target(target._right)
            out = left_h if left_h is not None and left_h == right_h else None
        case WithQuery() | WriteWithQuery() if target._into is not None:
            out = target._into
        case WithQuery() | WriteWithQuery():
            out = hydration_target(target._main)
        case Select() | LateralJsonb():
            out = None
        case (
            Insert()
            | InsertFromSelect()
            | InsertMany()
            | InsertSubtype()
            | Update()
            | Delete()
            | Merge()
        ):
            out = target._table if target._hydrate_table else None
        case _:
            raise TypeError(f"Unsupported statement type: {type(target).__name__}")
    return out


def _table_all_cols(tbl: AnyTable) -> list[ColBase | None]:
    cols: list[ColBase | None] = [tbl.__pg_columns__[n] for n in tbl.__pg_column_order__]
    if tbl.__pg_optimistic_lock__:
        cols.append(None)
    return cols


def _selected_result_cols(
    stmt: Select[object], tbl: AnyTable, sel_cols: tuple[tuple[str | None, str], ...]
) -> list[ColBase | None]:
    by_tbl: dict[str, AnyTable] = {tbl.__pg_table__: tbl}
    for j in stmt._joins:
        if isinstance(j.target, TableSource):
            by_tbl[j.target.table.__pg_table__] = j.target.table
    return [
        by_tbl[t].__pg_columns__.get(cname)
        if t is not None and t in by_tbl
        else tbl.__pg_columns__.get(cname)
        for t, cname in sel_cols
    ]


def _dml_result_cols[T: Table](
    stmt: Insert[T]
    | InsertFromSelect[T]
    | InsertMany[T]
    | InsertSubtype[T]
    | Update[T]
    | Delete[T],
) -> list[ColBase | None] | None:
    if stmt._hydrate_table:
        return _table_all_cols(stmt._table)
    if stmt._returning:
        return [stmt._table.__pg_columns__.get(r.column) for r in stmt._returning]
    return None


def _result_formats_for_stmt(stmt: Executable[object] | _TaggableMixin) -> list[int] | None:
    cols: list[ColBase | None] | None = None
    match stmt:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            cols = _table_all_cols(tbl)
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            cols = _selected_result_cols(stmt, tbl, sel_cols)
        case Insert() | InsertFromSelect() | InsertMany() | InsertSubtype() | Update() | Delete():
            cols = _dml_result_cols(stmt)
        case _:
            return None
    if cols is not None and any(c is not None and _is_text_result_pg_type(c.pg_type) for c in cols):
        return [0 if c is not None and _is_text_result_pg_type(c.pg_type) else 1 for c in cols]
    return None


def _is_text_result_pg_type(pg_type: str) -> bool:
    return pg_type.startswith("custom:") or pg_type in {
        "tsvector",
        "tsquery",
        "jsonpath",
        "regconfig",
    }


def _attach_custom_result_formats(
    stmt: Executable[object] | _TaggableMixin,
    compiled: RustCompiledQuery,
) -> RustCompiledQuery:
    formats = _result_formats_for_stmt(stmt)
    if formats is not None:
        return compiled.with_result_formats(formats)
    return compiled


def _compile_raw(
    inner: Executable[object] | _TaggableMixin, sp: str | None, *, hoist_insert_source: bool = True
) -> RustCompiledQuery:
    out: RustCompiledQuery
    match inner:
        case Select():
            out = compile_select(inner, search_path=sp)
        case SetOp():
            out = compile_set_op(inner, search_path=sp)
        case WithQuery() | WriteWithQuery():
            out = compile_with_query(
                inner,
                search_path=sp,
                compile_body=lambda q: (
                    compile_set_op(q, search_path=sp)
                    if isinstance(q, SetOpBase)
                    else _compile_raw(
                        q._stmt if isinstance(q, Returning) else q,
                        sp,
                        hoist_insert_source=False,
                    )
                ),
            )
        case LateralJsonb():
            out = compile_lateral_jsonb(inner, search_path=sp)
        case Insert():
            out = compile_insert(inner, search_path=sp)
        case InsertFromSelect():
            out = compile_insert_from_select(
                inner,
                schema=resolve_schema(inner._table, sp),
                compile_source=lambda q: compile_insert_source(
                    q, search_path=sp, hoist=hoist_insert_source
                ),
                compile_on_conflict=_compile_on_conflict,
            )
        case InsertSubtype():
            out = compile_insert_subtype(inner, search_path=sp)
        case InsertMany():
            out = compile_insert_many(inner, search_path=sp)
        case Update():
            out = compile_update(inner, search_path=sp)
        case Delete():
            out = compile_delete(inner, search_path=sp)
        case Merge():
            out = compile_merge(inner, search_path=sp)
        case _:
            raise TypeError(f"Unsupported statement type: {type(inner).__name__}")
    return out


def _compile_inner(inner: Executable[object] | _TaggableMixin, sp: str | None) -> RustCompiledQuery:
    if isinstance(inner, (Select, SetOp, Update, Delete)) and (
        hoisted := collect_unbound_ctes(inner)
    ):
        untagged = replace(inner, _tag=None)
        wrapped: WithQuery[object] | WriteWithQuery[object] = (
            WithQuery(_ctes=hoisted, _main=untagged, _tag=inner._tag)
            if isinstance(untagged, (Select, SetOp))
            else WriteWithQuery(_ctes=hoisted, _main=untagged, _tag=inner._tag)
        )
        return _compile_raw(wrapped, sp)
    return _compile_raw(inner, sp)


def compile_statement(
    stmt: Executable[object], *, search_path: str | None = None
) -> RustCompiledQuery:
    # perf: direct getattr avoids @runtime_checkable Protocol MRO walk on every compile
    compile_bound = getattr(stmt, "_compile_bound", None)
    if compile_bound is not None:
        return compile_bound(search_path=search_path)
    timeout_ms: int | None = getattr(stmt, "_timeout_ms", None)
    inner: Executable[object] | _TaggableMixin = stmt._stmt if isinstance(stmt, Returning) else stmt
    compiled = _attach_custom_result_formats(inner, _compile_inner(inner, search_path))
    return compiled.with_statement_timeout(timeout_ms) if timeout_ms is not None else compiled
