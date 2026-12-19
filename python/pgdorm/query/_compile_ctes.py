"""CTE collection, hoisting, subquery walkers, and set-op / WITH compilation."""

from collections.abc import Callable
from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.model import QueryBuildError
from pgdorm.query._compile_select import compile_select
from pgdorm.query._compile_specs import (
    CteCompileSpec,
    CteCycleSpec,
    CteSearchSpec,
)
from pgdorm.query._compose import (
    Cte,
    SetOpBase,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    set_op_has_row_lock,
)
from pgdorm.query._dml import (
    Delete,
    Merge,
    MergeCteSource,
    MergeSelectSource,
    Update,
)
from pgdorm.query._insert_select import (
    InsertFromSelect,
    InsertSourceQuery,
)
from pgdorm.query._joins import (
    CteSource,
    FuncSource,
    LateralSource,
)
from pgdorm.query._select import Select
from pgdorm.query._select_cols import (
    Executable,
    Returning,
    SelectedExprs,
)


def walk_expr_subqueries(expr: object, on_select: Callable[[Select[object]], None]) -> None:
    for sub in getattr(expr, "_subqueries", ()):
        on_select(sub)


def walk_select_subqueries(
    node: Select[object],
    on_select: Callable[[Select[object]], None],
    on_proj: Callable[[object], None],
) -> None:
    for j in node._joins:
        walk_expr_subqueries(getattr(j.predicate, "expr", None), on_select)
    for sj in node._semi_joins:
        walk_expr_subqueries(sj.predicate, on_select)
    for inc in node._includes:
        walk_expr_subqueries(inc.where, on_select)
    for expr in (node._filter, node._having):
        walk_expr_subqueries(expr, on_select)
    if isinstance(node._projection, SelectedExprs):
        for sub in node._projection.subqueries:
            on_proj(sub)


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


def _visit_select(
    node: Select[object],
    bound: frozenset[str],
    seen: dict[str, Cte],
    order: list[Cte],
) -> None:
    def on_sel(sub: Select[object]) -> None:
        _visit_select(sub, bound, seen, order)

    for src in (node._source, *(j.target for j in node._joins)):
        match src:
            case CteSource(target=tgt) if tgt is not None:
                _visit_target(tgt, bound, seen, order)
            case LateralSource(subquery=Select() as sub):
                on_sel(sub)
            case FuncSource(func_expr=fe):
                walk_expr_subqueries(fe, on_sel)
    walk_select_subqueries(node, on_sel, lambda sub: _visit_node(sub, bound, seen, order))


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
            walk_expr_subqueries(flt, lambda sub: _visit_select(sub, bound, seen, order))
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
