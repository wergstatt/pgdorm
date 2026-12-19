from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal, assert_never, overload

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.enums import GroupByKind, JoinKind, OnCommit, PoolMode, TableLockMode, _require_enum
from pgdorm.model import (
    AnyTable,
    ColBase,
    ExprBase,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    Table,
    func,
    unwrap_table_alias,
)
from pgdorm.query._compile_dml import (
    _compile_on_conflict,
    compile_delete,
    compile_insert,
    compile_insert_many,
    compile_merge,
    compile_update,
)
from pgdorm.query._compile_select import (
    compile_select,
    resolve_schema,
)
from pgdorm.query._compile_specs import (
    CteCompileSpec,
    CteCycleSpec,
    CteSearchSpec,
)
from pgdorm.query._compose import (
    Cte,
    SetOp,
    SetOpBase,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    set_op_has_row_lock,
)
from pgdorm.query._dml import (
    Delete,
    Insert,
    InsertMany,
    Merge,
    MergeCteSource,
    MergeSelectSource,
    MergeUnnestSource,
    Update,
    _build_insert_many,
)
from pgdorm.query._insert_select import (
    InsertFromSelect,
    InsertSourceQuery,
    compile_insert_from_select,
)
from pgdorm.query._joins import (
    AsofLateralSpec,
    CteSource,
    CteTarget,
    FuncSource,
    LateralSource,
    NearestLateralSpec,
    TableSource,
)
from pgdorm.query._select import AllTableCols, Select, SelectedCols, select_expr
from pgdorm.query._select_cols import (
    Executable,
    Returning,
    ReturningRefBase,
    SelectedExprs,
    _ReturningMixin,
    _TaggableMixin,
    build_tuple_hydration_target,
    wrap_into_if_flat,
)

_TEXT_RESULT_PG_TYPES: frozenset[str] = frozenset({"tsvector", "tsquery", "jsonpath", "regconfig"})

_SENTINEL = object()


def _visit_target(
    target: object,
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    match target:
        case WriteCte(name=name) if name not in bound:
            raise QueryBuildError(
                f"Writable CTE {name!r} is referenced without being attached; "
                f"wrap the statement in pg.with_({name}, query=...)"
            )
        case Cte(name=name) if name not in bound:
            existing = seen.get(name)
            if existing is not None:
                if existing is not target:
                    raise QueryBuildError(f"Duplicate CTE name {name!r} referenced in query")
                return
            inner_bound = bound | {name}
            _visit_node(target.base, inner_bound, seen, order)
            if target.recursive_step is not None:
                _visit_node(target.recursive_step[1], inner_bound, seen, order)
            seen[name] = target
            order.append(target)


def _visit_expr_subqueries(
    expr: object,
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    for sub in getattr(expr, "_subqueries", ()):
        _visit_select(sub, bound, seen, order)


def _visit_select(
    node: Select[object],
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    for src in (node._source, *(j.target for j in node._joins)):
        match src:
            case CteSource(target=tgt) if tgt is not None:
                _visit_target(tgt, bound, seen, order)
            case LateralSource(subquery=Select() as sub):
                _visit_select(sub, bound, seen, order)
            case FuncSource(func_expr=fe):
                _visit_expr_subqueries(fe, bound, seen, order)
    for j in node._joins:
        _visit_expr_subqueries(getattr(j.predicate, "expr", None), bound, seen, order)
    for sj in node._semi_joins:
        _visit_expr_subqueries(sj.predicate, bound, seen, order)
    for inc in node._includes:
        _visit_expr_subqueries(inc.where, bound, seen, order)
    for expr in (node._filter, node._having):
        _visit_expr_subqueries(expr, bound, seen, order)
    if isinstance(node._projection, SelectedExprs):
        for sub in node._projection.subqueries:
            _visit_node(sub, bound, seen, order)


def _visit_node(
    node: object,
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    match node:
        case Returning(_stmt=inner):
            _visit_node(inner, bound, seen, order)
        case Select():
            _visit_select(node, bound, seen, order)
        case SetOpBase(_left=left, _right=right):
            _visit_node(left, bound, seen, order)
            _visit_node(right, bound, seen, order)
        case Update(_from_tables=srcs, _filter=flt) | Delete(_using_tables=srcs, _filter=flt):
            for src in srcs:
                _visit_target(src, bound, seen, order)
            _visit_expr_subqueries(flt, bound, seen, order)
        case InsertFromSelect(_source=src):
            _visit_node(src, bound, seen, order)
        case Merge(_source=MergeSelectSource(stmt=sub)):
            _visit_select(sub, bound, seen, order)
        case Merge(_source=MergeCteSource(cte=cte_tgt)):
            _visit_target(cte_tgt, bound, seen, order)
        case _:
            return


def collect_unbound_ctes(node: object, *, bound: frozenset[str] = frozenset()) -> tuple[Cte, ...]:
    """Collect referenced read `Cte`s in topological order; reject unbound `WriteCte`s."""
    seen: dict[str, Cte] = {}
    order: list[Cte] = []
    _visit_node(node, bound, seen, order)
    return tuple(order)


def compile_set_op(stmt: SetOpBase, *, search_path: str | None) -> RustCompiledQuery:
    if set_op_has_row_lock(stmt):
        raise QueryBuildError(
            f"Row-level locking (FOR UPDATE/SHARE) is not allowed with {stmt._op}."
        )
    return RustCompiledQuery.compile_set_op(
        stmt._op,
        compile_subquery(stmt._left, search_path=search_path),
        compile_subquery(stmt._right, search_path=search_path),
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
    rs, srch, cyc = c.recursive_step, c.search, c.cycle
    return CteCompileSpec(
        name=c.name,
        columns=list(c.columns),
        recursive=c.recursive,
        materialized=c.materialized,
        base=compile_subquery(c.base, search_path=search_path),
        recursive_step=(rs[0], compile_subquery(rs[1], search_path=search_path)) if rs else None,
        search=CteSearchSpec(order=srch[0], by_columns=list(srch[1]), set_column=srch[2])
        if srch
        else None,
        cycle=CteCycleSpec(columns=list(cyc[0]), set_column=cyc[1], using_column=cyc[2])
        if cyc
        else None,
    )


def _collect_extra_ctes(stmt: WithQuery[object] | WriteWithQuery[object]) -> tuple[Cte, ...]:
    explicit = frozenset(c.name for c in stmt._ctes)
    roots: list[object] = [stmt._main, *(c.base for c in stmt._ctes)]
    roots.extend(c.recursive_step[1] for c in stmt._ctes if isinstance(c, Cte) and c.recursive_step)
    seen: dict[str, Cte] = {}
    for root in roots:
        for h in collect_unbound_ctes(root, bound=explicit):
            seen.setdefault(h.name, h)
    return tuple(seen.values())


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
    cte_specs = [
        _compile_cte_spec(c, search_path=search_path, compile_body=body_fn)
        for c in (*extra, *stmt._ctes)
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


type HydrationTarget = type[object] | None


@dataclass(frozen=True, kw_only=True, slots=True)
class CompiledQuery:
    sql: str
    shape_hash: int
    param_types: tuple[str, ...]
    cacheable: bool
    requires_pg19: bool
    op_tag: str | None = None
    params: tuple[PgValue, ...] = ()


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
        # typing-boundary: RustCompiledQuery.params yields PgValue scalars/collections
        params=q.params,  # ty: ignore[invalid-argument-type]
        cacheable=q.cacheable,
        requires_pg19=q.requires_pg19,
        op_tag=q.op_tag,
    )


def _validate_stage_args(
    table: type[Table], pool_mode: PoolMode, by_name: bool, exclude: Sequence[ColBase | str]
) -> None:
    _require_enum(pool_mode, PoolMode, param="pool_mode")
    if table.__pg_temp_mode__ is None:
        raise QueryBuildError(f"{table.__name__} must be declared with `temp=True` to use stage()")
    if pool_mode is PoolMode.TRANSACTION and table.__pg_temp_mode__ is OnCommit.DELETE_ROWS:
        raise QueryBuildError(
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
            raise QueryBuildError("Transaction.lock(timeout=...) must be > 0ms")
        return f"{ms}ms"
    text = timeout.strip()
    if not text:
        raise QueryBuildError(
            "Transaction.lock(timeout=...) must be a non-empty PostgreSQL duration"
        )
    return text


def _resolve_lock_targets(
    tables: Sequence[type[Table]], search_path: str | None
) -> list[tuple[str | None, str]]:
    if not tables:
        raise QueryBuildError("Transaction.lock() requires at least one pg.Table class")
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
        raise QueryBuildError("Transaction.lock() cannot combine timeout= with nowait=True")
    if timeout is None and not nowait:
        raise QueryBuildError(
            "Transaction.lock() requires either timeout=... or nowait=True "
            "(unbounded lock waits are disallowed)"
        )
    if mode is TableLockMode.ACCESS_EXCLUSIVE and (reason is None or not reason.strip()):
        raise QueryBuildError(
            "TableLockMode.ACCESS_EXCLUSIVE requires a non-empty reason=... explaining why "
            "blocking all readers and writers is necessary"
        )
    lock_q = RustCompiledQuery.compile_lock_table(targets, mode, nowait=nowait)
    if timeout is None:
        return [lock_q]
    set_q = compile_statement(
        select_expr(func("set_config", "lock_timeout", _normalize_lock_timeout(timeout), True)),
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


def _compile_stage_index(
    table: type[Table], index_on: Sequence[ColBase], init_key: str | None
) -> RustCompiledQuery:
    col_names = [c.name for c in index_on]
    idx_name = f"idx_{table.__pg_table__}_{'_'.join(col_names)}"
    idx_key = f"temp_idx:{table.__pg_table__}:{idx_name}" if init_key is not None else None
    return RustCompiledQuery.compile_temp_index(
        table.__pg_table__, idx_name, col_names, temp_init_key=idx_key
    )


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
        batch.append(
            compile_statement(
                _build_insert_many(table, rows, by_name=by_name, exclude=exclude),
                search_path=search_path,
            )
        )
    if index_on:
        batch.append(_compile_stage_index(table, index_on, init_key))
    if analyze:
        batch.append(RustCompiledQuery.compile_temp_analyze(table.__pg_table__))
    return batch


_DML_CLASSES = (Insert, InsertFromSelect, InsertMany, Update, Delete, Merge)


def _same_hydration_target(left: HydrationTarget, right: HydrationTarget) -> bool:
    if left is None or right is None:
        return False
    if left == right:
        return True
    for attr in ("__pg_tuple_post__", "__pg_into_plan__"):
        lv = getattr(left, attr, None)
        if lv is not None and lv == getattr(right, attr, None):
            return True
    return False


def _select_tables_map(stmt: Select[object], tbl: AnyTable | None) -> dict[str, AnyTable]:
    by_tbl: dict[str, AnyTable] = {}
    if tbl is not None:
        by_tbl[tbl.__pg_table__] = tbl
        if isinstance(stmt._source, TableSource) and stmt._source.alias is not None:
            by_tbl[stmt._source.alias] = tbl
    for j in stmt._joins:
        if isinstance(j.target, TableSource):
            by_tbl[j.target.alias or j.target.table.__pg_table__] = j.target.table
            by_tbl[j.target.table.__pg_table__] = j.target.table
    return by_tbl


def _resolve_expr_col_ref(
    by_tbl: dict[str, AnyTable], tbl: AnyTable | None, ref: tuple[str | None, str] | None
) -> ColBase | None:
    if ref is None:
        return None
    ref_tbl = by_tbl.get(ref[0]) if ref[0] is not None else tbl
    return ref_tbl.__pg_columns__.get(ref[1]) if ref_tbl is not None else None


def _exprs_projected_col_pairs(
    stmt: Select[object], tbl: AnyTable | None, proj: SelectedExprs
) -> list[tuple[str | None, ColBase | None]]:
    by_tbl = _select_tables_map(stmt, tbl)
    return [
        (cname, col_desc or _resolve_expr_col_ref(by_tbl, tbl, col_ref))
        for (cname, _), col_desc, col_ref in zip(
            proj.meta, proj.col_descs, proj.col_refs, strict=True
        )
    ]


def _select_projected_col_pairs(stmt: Select[object]) -> list[tuple[str | None, ColBase | None]]:
    tbl = stmt._source.table if isinstance(stmt._source, TableSource) else None
    match stmt._projection:
        case AllTableCols():
            return (
                [(n, tbl.__pg_columns__[n]) for n in tbl.__pg_column_order__]
                if tbl is not None
                else []
            )
        case SelectedCols(cols=sel_cols, col_descs=descs):
            return [(cname, col) for (_, cname), col in zip(sel_cols, descs, strict=True)]
        case SelectedExprs() as proj:
            return _exprs_projected_col_pairs(stmt, tbl, proj)
        case _:
            assert_never(stmt._projection)


def _returning_col_name(ref: ReturningRefBase) -> str | None:
    if ref.alias is not None:
        return ref.alias
    if ref.kind == "expr":
        return None
    if ref.kind == "merge_action":
        return "merge_action"
    return ref.column


def _dml_returning_col_pairs(
    stmt: _ReturningMixin[Table],
) -> list[tuple[str | None, ColBase | None]]:
    if not stmt._returning_cols:
        return []
    return [
        (_returning_col_name(ref), col)
        for ref, col in zip(stmt._returning, stmt._returning_cols, strict=True)
    ]


def _stmt_projected_col_pairs(
    target: Executable[object] | _TaggableMixin | SetOpBase,
) -> list[tuple[str | None, ColBase | None]]:
    match target:
        case Returning(_stmt=inner):
            return _stmt_projected_col_pairs(inner)
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            return _stmt_projected_col_pairs(main)
        case SetOpBase(_left=left):
            return _stmt_projected_col_pairs(left)
        case Select():
            return _select_projected_col_pairs(target)
        case _ if isinstance(target, _DML_CLASSES):
            return _dml_returning_col_pairs(target)
        case _:  # pragma: no cover - unreachable for supported statements
            return []


def _wrap_into_if_flat(
    into_cls: type[object], source_stmt: Executable[object] | _TaggableMixin | SetOpBase
) -> type[object]:
    if hasattr(into_cls, "__pg_nested_plan__"):
        return into_cls
    col_map: dict[str, ColBase | None] = {
        name: col for name, col in _stmt_projected_col_pairs(source_stmt) if name is not None
    }
    return wrap_into_if_flat(into_cls, col_map)


def _tuple_hydration_target(
    target: Executable[object] | _TaggableMixin | SetOpBase,
) -> HydrationTarget:
    pairs = _stmt_projected_col_pairs(target)
    if not pairs:
        return None
    return build_tuple_hydration_target([col for _, col in pairs])


def hydration_target(stmt: Executable[object] | SetOpBase) -> HydrationTarget:
    """Pure function returning the hydration target class or `None`."""
    bound_cls: object = getattr(stmt, "_bound_hydrate_cls", _SENTINEL)
    if bound_cls is None or isinstance(bound_cls, type):
        return bound_cls
    if isinstance(stmt, Returning):
        if stmt._into is not None:
            return _wrap_into_if_flat(stmt._into, stmt._stmt)
        target: Executable[object] | _TaggableMixin | SetOpBase = stmt._stmt
    else:
        target = stmt
    if isinstance(into := getattr(target, "_into", None), type):
        return _wrap_into_if_flat(into, target)
    out: HydrationTarget
    match target:
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = tbl
        case SetOpBase(_left=left, _right=right):
            left_h = hydration_target(left)
            out = left_h if _same_hydration_target(left_h, hydration_target(right)) else None
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            out = hydration_target(main)
        case Select():
            out = _tuple_hydration_target(target)
        case _ if isinstance(target, _DML_CLASSES):
            out = target._table if target._hydrate_table else _tuple_hydration_target(target)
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
    by_tbl = _select_tables_map(stmt, tbl)
    return [
        (by_tbl.get(t, tbl) if t is not None else tbl).__pg_columns__.get(cname)
        for t, cname in sel_cols
    ]


def _is_text_result_pg_type(pg_type: str) -> bool:
    return pg_type.startswith("custom:") or pg_type.rstrip("[]") in _TEXT_RESULT_PG_TYPES


def _result_pg_types_for_stmt(
    stmt: Executable[object] | _TaggableMixin | SetOpBase,
) -> list[str | None] | None:
    out: list[str | None] | None
    match stmt:
        case Returning(_stmt=inner):
            out = _result_pg_types_for_stmt(inner)
        case WithQuery(_main=main) | WriteWithQuery(_main=main):
            out = _result_pg_types_for_stmt(main)
        case SetOpBase(_left=left):
            out = _result_pg_types_for_stmt(left)
        case Select(_source=TableSource(table=tbl), _projection=AllTableCols()):
            out = [c.pg_type if c is not None else None for c in _table_all_cols(tbl)]
        case Select(_source=TableSource(table=tbl), _projection=SelectedCols(cols=sel_cols)):
            out = [
                c.pg_type if c is not None else None
                for c in _selected_result_cols(stmt, tbl, sel_cols)
            ]
        case Select(_projection=SelectedCols(pg_types=pg_types)):
            out = list(pg_types)
        case Select(_projection=SelectedExprs(meta=meta)) if meta:
            out = [pg_ty for _, pg_ty in meta]
        case Insert() | InsertFromSelect() | InsertMany() | Update() | Delete() | Merge():
            out = _dml_result_pg_types(stmt)
        case _:
            out = None
    return out


def _dml_result_pg_types[T: Table](stmt: _ReturningMixin[T]) -> list[str | None] | None:
    if stmt._hydrate_table:
        return [c.pg_type if c is not None else None for c in _table_all_cols(stmt._table)]
    if not stmt._returning:
        return None
    cols = stmt._table.__pg_columns__
    return [
        r.pg_type
        if r.kind in ("expr", "source_col")
        else (
            "text"
            if r.kind == "merge_action"
            else (c.pg_type if (c := cols.get(r.column)) else None)
        )
        for r in stmt._returning
    ]


def _result_formats_for_stmt(stmt: Executable[object] | _TaggableMixin) -> list[int] | None:
    pg_types = _result_pg_types_for_stmt(stmt)
    if pg_types is not None and any(t is not None and _is_text_result_pg_type(t) for t in pg_types):
        return [0 if t is not None and _is_text_result_pg_type(t) else 1 for t in pg_types]
    return None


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
        case Insert():
            out = compile_insert(inner, search_path=sp)
        case InsertFromSelect():
            out = compile_insert_from_select(
                inner,
                schema=resolve_schema(inner._table, sp),
                compile_source=lambda q: compile_insert_source(
                    q, search_path=sp, hoist=hoist_insert_source
                ),
                compile_on_conflict=lambda tbl, spec: _compile_on_conflict(
                    tbl, spec, search_path=sp
                ),
            )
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
    if isinstance(inner, (Select, SetOp, Update, Delete, Merge)) and (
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
    compiled = _compile_inner(inner, search_path)
    if (formats := _result_formats_for_stmt(inner)) is not None:
        compiled = compiled.with_result_formats(formats)
    return compiled.with_statement_timeout(timeout_ms) if timeout_ms is not None else compiled


_RANGE_PG_TYPES: frozenset[str] = frozenset(
    {
        "daterange",
        "int4range",
        "int8range",
        "numrange",
        "tsrange",
        "tstzrange",
        "datemultirange",
        "int4multirange",
        "int8multirange",
        "nummultirange",
        "tsmultirange",
        "tstzmultirange",
    }
)


class _SchemaColAcc:
    __slots__ = ("not_null", "ranges", "tables")

    def __init__(self) -> None:
        self.not_null: dict[str, tuple[str, ...]] = {}
        self.ranges: dict[str, tuple[str, ...]] = {}
        self.tables: dict[str, type[Table]] = {}


def table_not_null_cols(tbl: AnyTable) -> tuple[str, ...]:
    """Return ordered NOT NULL column names for `tbl`, with primary key columns first."""
    base, _ = unwrap_table_alias(tbl)
    pks = [n for n in base.__pg_column_order__ if base.__pg_columns__[n].primary_key]
    rest = [
        n
        for n in base.__pg_column_order__
        if not base.__pg_columns__[n].primary_key and not base.__pg_columns__[n].nullable
    ]
    return (*pks, *rest)


def table_range_cols(tbl: AnyTable) -> tuple[str, ...]:
    """Return ordered PostgreSQL range/multirange column names for `tbl`."""
    base, _ = unwrap_table_alias(tbl)
    return tuple(
        n
        for n in base.__pg_column_order__
        if base.__pg_columns__[n].pg_type.removeprefix("custom:") in _RANGE_PG_TYPES
    )


def _record_table_not_null(
    out: _SchemaColAcc,
    tbl: AnyTable,
    *,
    alias: str | None = None,
) -> None:
    base, tbl_alias = unwrap_table_alias(tbl)
    cols = table_not_null_cols(base)
    rcols = table_range_cols(base)
    out.not_null.setdefault(base.__pg_table__, cols)
    out.ranges.setdefault(base.__pg_table__, rcols)
    if issubclass(base, Table):
        out.tables.setdefault(base.__pg_table__, base)
    if base.__pg_schema__ is not None:
        qual = f"{base.__pg_schema__}.{base.__pg_table__}"
        out.not_null.setdefault(qual, cols)
        out.ranges.setdefault(qual, rcols)
        if issubclass(base, Table):
            out.tables.setdefault(qual, base)
    eff_alias = alias or tbl_alias
    if eff_alias is not None:
        out.not_null.setdefault(eff_alias, cols)
        out.ranges.setdefault(eff_alias, rcols)


def _source_qualifier(src: object) -> str | None:
    if isinstance(src, TableSource):
        return src.alias or src.table.__pg_table__
    if isinstance(src, CteSource):
        return src.name
    return None


def _outer_join_nullable_quals(node: Select[object]) -> set[str]:
    nullable: set[str] = set()
    seen: list[str] = []
    if (root_q := _source_qualifier(node._source)) is not None:
        seen.append(root_q)
    for j in node._joins:
        if j.kind in (JoinKind.RIGHT, JoinKind.FULL):
            nullable.update(seen)
        q = _source_qualifier(j.target)
        if q is not None:
            if j.kind in (JoinKind.LEFT, JoinKind.FULL):
                nullable.add(q)
            seen.append(q)
    return nullable


def _lookup_qual_not_null(out: _SchemaColAcc, qual: str, cte_quals: set[str]) -> tuple[str, ...]:
    if qual in cte_quals:
        return out.not_null.get(f"cte:{qual}", ())
    return out.not_null.get(qual, ())


def _is_non_null_rust_lit(arg: RustExpr) -> bool:
    if arg.referenced_columns() or arg.referenced_tables() or arg.referenced_functions():
        return False
    try:
        sql = arg.to_ddl_sql()
    except ValueError:
        return False
    return sql != "NULL" and not sql.startswith("CAST(NULL ")


def _expr_item_is_not_null(
    item: ColBase | ExprBase,
    nullable_quals: set[str],
    cte_quals: set[str],
    out: _SchemaColAcc,
) -> bool:
    if isinstance(item, ColBase):
        return item.qualifier not in nullable_quals and not item.nullable
    if item._col_ref is not None:
        qual, cname = item._col_ref
        return (
            qual is not None
            and qual not in nullable_quals
            and cname in _lookup_qual_not_null(out, qual, cte_quals)
        )
    if item._func is not None:
        fn = item._func.name.rsplit(".", 1)[-1].lower()
        if fn == "count":
            return True
        if fn == "coalesce":
            return any(_is_non_null_rust_lit(arg) for arg in item._func.args)
        return False
    return not item._is_null_lit and _is_non_null_rust_lit(item._rust)


def _all_table_projected_not_null(
    src: object, nullable_quals: set[str], out: _SchemaColAcc
) -> list[tuple[str | None, bool]]:
    if isinstance(src, TableSource):
        root_q = src.alias or src.table.__pg_table__
        nn = set(table_not_null_cols(src.table)) if root_q not in nullable_quals else set()
        cols: list[tuple[str | None, bool]] = [(n, n in nn) for n in src.table.__pg_column_order__]
        if src.table.__pg_optimistic_lock__:
            cols.append(("xmin", root_q not in nullable_quals))
        return cols
    if isinstance(src, CteSource) and src.target is not None:
        nn = (
            set(out.not_null.get(f"cte:{src.name}", ()))
            if src.name not in nullable_quals
            else set()
        )
        return [(n, n in nn) for n in getattr(src.target, "_projected_cols", ())]
    return []


def _selected_cols_not_null(
    node: Select[object],
    proj: SelectedCols,
    nullable_quals: set[str],
    cte_quals: set[str],
    out: _SchemaColAcc,
) -> list[tuple[str | None, bool]]:
    root_q = _source_qualifier(node._source)
    res: list[tuple[str | None, bool]] = []
    for idx, (qual, cname) in enumerate(proj.cols):
        desc = proj.col_descs[idx] if idx < len(proj.col_descs) else None
        eff_q = desc.qualifier if desc is not None else (qual or root_q)
        is_nn = (
            eff_q is not None
            and eff_q not in nullable_quals
            and (
                not desc.nullable
                if desc is not None
                else cname in _lookup_qual_not_null(out, eff_q, cte_quals)
            )
        )
        res.append((cname, is_nn))
    return res


def _is_count_expr(item: ColBase | ExprBase) -> bool:
    return (
        isinstance(item, ExprBase)
        and item._func is not None
        and item._func.name.rsplit(".", 1)[-1].lower() == "count"
    )


def _select_projected_not_null(
    node: Select[object], out: _SchemaColAcc
) -> list[tuple[str | None, bool]]:
    if any(g.kind is not GroupByKind.EXPR for g in node._group_by):
        if isinstance(node._projection, SelectedExprs):
            return [
                (cname, _is_count_expr(it))
                for (cname, _), it in zip(
                    node._projection.meta, node._projection.raw_items, strict=True
                )
            ]
        return []
    nullable_quals = _outer_join_nullable_quals(node)
    cte_quals = {
        src.name
        for src in (node._source, *(j.target for j in node._joins))
        if isinstance(src, CteSource)
    }
    match node._projection:
        case AllTableCols():
            return _all_table_projected_not_null(node._source, nullable_quals, out)
        case SelectedCols() as proj:
            return _selected_cols_not_null(node, proj, nullable_quals, cte_quals, out)
        case SelectedExprs(meta=meta, raw_items=raw_items):
            return [
                (cname, _expr_item_is_not_null(it, nullable_quals, cte_quals, out))
                for (cname, _), it in zip(meta, raw_items, strict=True)
            ]
        case _:
            assert_never(node._projection)


def _query_projected_not_null(
    node: Select[object] | SetOpBase, out: _SchemaColAcc
) -> list[tuple[str | None, bool]]:
    if isinstance(node, Select):
        return _select_projected_not_null(node, out)
    left = _query_projected_not_null(node._left, out)
    right = _query_projected_not_null(node._right, out)
    if len(left) != len(right):
        return []
    return [(lname, lnn and rnn) for (lname, lnn), (_, rnn) in zip(left, right, strict=True)]


def _intersect_recursive_not_null(
    cte_key: str,
    names: tuple[str | None, ...],
    nn_flags: list[bool],
    step_query: Select[object],
    out: _SchemaColAcc,
) -> list[bool]:
    while True:
        out.not_null[cte_key] = tuple(
            name for name, nn in zip(names, nn_flags, strict=False) if name is not None and nn
        )
        step_proj = _query_projected_not_null(step_query, out)
        next_flags = (
            [b and s for b, (_, s) in zip(nn_flags, step_proj, strict=True)]
            if len(step_proj) == len(nn_flags)
            else [False] * len(nn_flags)
        )
        if next_flags == nn_flags:
            return nn_flags
        nn_flags = next_flags


def _record_cte_not_null(cte_obj: Cte, out: _SchemaColAcc) -> None:
    base_proj = _query_projected_not_null(cte_obj.base, out)
    if not base_proj:
        return
    names: tuple[str | None, ...] = cte_obj.columns or tuple(name for name, _ in base_proj)
    nn_flags = [nn for _, nn in base_proj]
    cte_key = f"cte:{cte_obj.name}"
    if cte_obj.recursive_step is not None:
        nn_flags = _intersect_recursive_not_null(
            cte_key, names, nn_flags, cte_obj.recursive_step[1], out
        )
    final_cols = tuple(
        name for name, nn in zip(names, nn_flags, strict=False) if name is not None and nn
    )
    if final_cols:
        out.not_null[cte_key] = final_cols
    else:
        out.not_null.pop(cte_key, None)


def _collect_cte_not_null(cte_obj: Cte | WriteCte, out: _SchemaColAcc, seen: set[int]) -> None:
    if id(cte_obj) in seen:
        return
    seen.add(id(cte_obj))
    _collect_stmt_not_null(cte_obj.base, out, seen)
    if isinstance(cte_obj, Cte):
        if cte_obj.recursive_step is not None:
            _collect_stmt_not_null(cte_obj.recursive_step[1], out, seen)
        _record_cte_not_null(cte_obj, out)


def _collect_source_not_null(src: object, out: _SchemaColAcc, seen: set[int]) -> None:
    match src:
        case TableSource(table=tbl, alias=alias):
            _record_table_not_null(out, tbl, alias=alias)
        case CteSource(target=Cte() as cte_obj):
            _collect_cte_not_null(cte_obj, out, seen)
        case LateralSource(subquery=Select() as sub):
            _collect_select_not_null(sub, out, seen)
        case LateralSource(subquery=AsofLateralSpec(target=tgt) | NearestLateralSpec(target=tgt)):
            _record_table_not_null(out, tgt.table, alias=tgt.alias)
        case FuncSource(func_expr=fe):
            _collect_expr_subqueries_not_null(fe, out, seen)


def _collect_expr_subqueries_not_null(expr: object, out: _SchemaColAcc, seen: set[int]) -> None:
    for sub in getattr(expr, "_subqueries", ()):
        _collect_select_not_null(sub, out, seen)


def _collect_select_not_null(node: Select[object], out: _SchemaColAcc, seen: set[int]) -> None:
    _collect_source_not_null(node._source, out, seen)
    for j in node._joins:
        _collect_source_not_null(j.target, out, seen)
        _collect_expr_subqueries_not_null(getattr(j.predicate, "expr", None), out, seen)
    for sj in node._semi_joins:
        _record_table_not_null(out, sj.target.table, alias=sj.target.alias)
        _collect_expr_subqueries_not_null(sj.predicate, out, seen)
    for inc in node._includes:
        _record_table_not_null(out, inc.child.table, alias=inc.child.alias)
        if inc.through is not None:
            _record_table_not_null(out, inc.through.table, alias=inc.through.alias)
        _collect_expr_subqueries_not_null(inc.where, out, seen)
    for expr in (node._filter, node._having):
        _collect_expr_subqueries_not_null(expr, out, seen)
    if isinstance(node._projection, SelectedExprs):
        for sub in node._projection.subqueries:
            _collect_stmt_not_null(sub, out, seen)


def _collect_dml_sources_not_null(
    srcs: Sequence[AnyTable | CteTarget], out: _SchemaColAcc, seen: set[int]
) -> None:
    for src in srcs:
        if isinstance(src, Cte):
            _collect_cte_not_null(src, out, seen)
        elif hasattr(src, "__pg_table__"):
            # typing-boundary: __pg_table__ sentinel narrows Table or TableAlias to AnyTable
            _record_table_not_null(out, src)  # ty: ignore[invalid-argument-type]


def _collect_merge_not_null(node: Merge[Table, Table], out: _SchemaColAcc, seen: set[int]) -> None:
    _record_table_not_null(out, node._table)
    src = node._source
    if isinstance(src, MergeUnnestSource):
        _record_table_not_null(out, src.table)
    elif isinstance(src, MergeSelectSource):
        _collect_select_not_null(src.stmt, out, seen)
    elif isinstance(src, MergeCteSource):
        if isinstance(src.cte, (Cte, WriteCte)):
            _collect_cte_not_null(src.cte, out, seen)
    elif src is not None:
        _record_table_not_null(out, src)


def _collect_stmt_not_null(node: object, out: _SchemaColAcc, seen: set[int]) -> None:
    match node:
        case Returning(_stmt=inner):
            _collect_stmt_not_null(inner, out, seen)
        case Select():
            _collect_select_not_null(node, out, seen)
        case SetOpBase(_left=left, _right=right):
            _collect_stmt_not_null(left, out, seen)
            _collect_stmt_not_null(right, out, seen)
        case WithQuery(_ctes=ctes, _main=main) | WriteWithQuery(_ctes=ctes, _main=main):
            for c in ctes:
                _collect_cte_not_null(c, out, seen)
            _collect_stmt_not_null(main, out, seen)
        case Insert(_table=tbl) | InsertMany(_table=tbl):
            _record_table_not_null(out, tbl)
        case InsertFromSelect(_table=tbl, _source=src):
            _record_table_not_null(out, tbl)
            _collect_stmt_not_null(src, out, seen)
        case (
            Update(_table=tbl, _from_tables=srcs, _filter=flt)
            | Delete(_table=tbl, _using_tables=srcs, _filter=flt)
        ):
            _record_table_not_null(out, tbl)
            _collect_dml_sources_not_null(srcs, out, seen)
            _collect_expr_subqueries_not_null(flt, out, seen)
        case Merge():
            _collect_merge_not_null(node, out, seen)
        case _:
            return


def extract_coverage_meta(
    stmt: Executable[object],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
    dict[str, type[Table]],
]:
    """Lazily collect `(not_null_cols, range_cols, tables_by_key)` for SQL coverage."""
    inner: object = getattr(stmt, "_cov_stmt", stmt)
    acc = _SchemaColAcc()
    _collect_stmt_not_null(inner, acc, set())
    return tuple(acc.not_null.items()), tuple(acc.ranges.items()), acc.tables


def extract_coverage_cols(
    stmt: Executable[object],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[tuple[str, tuple[str, ...]], ...],
]:
    """Lazily collect `(not_null_cols, range_cols)` table mappings for SQL coverage."""
    not_null, ranges, _ = extract_coverage_meta(stmt)
    return not_null, ranges


def extract_not_null_cols(stmt: Executable[object]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Lazily collect `(table_or_alias, not_null_cols)` pairs with PK columns first."""
    not_null, _ = extract_coverage_cols(stmt)
    return not_null


def extract_unprobeable_ack_reason(stmt: Executable[object] | None) -> str | None:
    """Return the trimmed `.allow_unprobeable(reason=...)` annotation on `stmt`, if any."""
    if stmt is None:
        return None
    inner: object = getattr(stmt, "_cov_stmt", stmt)
    if isinstance(inner, Returning):
        inner = inner._stmt
    reason: str | None = getattr(inner, "_allow_unprobeable_reason", None)
    return reason
