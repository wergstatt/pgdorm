"""Dependency analysis for partial SQL AST coverage of writable CTE (`WriteWithQuery`) pipelines."""

from dataclasses import dataclass

from pgdorm.model import ColNode, ExistsNode, ExprNode, InSubqueryNode, SubqueryNode
from pgdorm.query._ast import (
    Cte,
    CteRef,
    Executable,
    RecursiveCte,
    WithQuery,
    WriteCte,
    WriteWithQuery,
    iter_expr_nodes,
)
from pgdorm.query._compile._compile_cte import collect_unbound_ctes

type AnyCte = Cte | RecursiveCte | WriteCte


@dataclass(frozen=True, kw_only=True, slots=True)
class WriteWithPlan:
    """Partition of a `WriteWithQuery` into probeable parts vs write-dependent parts."""

    probeable_read_ctes: tuple[Cte | RecursiveCte, ...]
    probeable_write_ctes: tuple[WriteCte, ...]
    body_probeable: bool
    dependent_reasons: tuple[str, ...]


def _collect_expr_cte_refs(node: ExprNode, out: set[str], visited: set[int]) -> None:
    if isinstance(node, ColNode):
        if node.table:
            out.add(node.table)
        return
    if isinstance(node, (ExistsNode, InSubqueryNode, SubqueryNode)):
        if isinstance(node, InSubqueryNode):
            _collect_expr_cte_refs(node.left, out, visited)
        if isinstance(node.payload, Executable):
            _collect_stmt_cte_refs(node.payload, out, visited)
        return
    for child in node.children():
        _collect_expr_cte_refs(child, out, visited)


def _collect_stmt_cte_refs(stmt: Executable[object], out: set[str], visited: set[int]) -> None:
    sid = id(stmt)
    if sid in visited:
        return
    visited.add(sid)
    ch = stmt.children()
    for src in ch.sources:
        if isinstance(src, (Cte, RecursiveCte, WriteCte, CteRef)):
            out.add(src.name)
    for sub in ch.stmts:
        _collect_stmt_cte_refs(sub, out, visited)
    for expr in ch.exprs:
        for node in iter_expr_nodes(expr):
            _collect_expr_cte_refs(node, out, visited)


def collect_referenced_cte_names(target: Executable[object] | AnyCte) -> set[str]:
    """Return all CTE names referenced by `target` (excluding `target`'s own definition name)."""
    refs: set[str] = set()
    visited: set[int] = set()
    if isinstance(target, Cte):
        _collect_stmt_cte_refs(target.query, refs, visited)
    elif isinstance(target, RecursiveCte):
        _collect_stmt_cte_refs(target.base, refs, visited)
        _collect_stmt_cte_refs(target.step, refs, visited)
        refs.discard(target.name)
    elif isinstance(target, WriteCte):
        _collect_stmt_cte_refs(target.query, refs, visited)
    else:
        _collect_stmt_cte_refs(target, refs, visited)
    return refs


def normalize_write_with(stmt: Executable[object]) -> WriteWithQuery[object] | None:
    """Return a `WriteWithQuery` if `stmt` contains any explicit or unbound `WriteCte`."""
    if not isinstance(stmt, (WithQuery, WriteWithQuery)):
        return None
    explicit: list[AnyCte] = [c for c in stmt.ctes if isinstance(c, (Cte, RecursiveCte, WriteCte))]
    if not any(isinstance(c, WriteCte) for c in explicit):
        return None
    body = stmt.query
    bound = {c.name for c in explicit}
    hoisted: list[Cte | RecursiveCte] = []
    for c in explicit:
        if isinstance(c, (Cte, WriteCte)):
            collect_unbound_ctes(c.query, bound, hoisted)
        else:
            collect_unbound_ctes(c.base, bound, hoisted)
            collect_unbound_ctes(c.step, bound, hoisted)
    collect_unbound_ctes(body, bound, hoisted)
    all_ctes: list[AnyCte] = [*hoisted, *explicit]
    return WriteWithQuery(ctes=tuple(all_ctes), query=body)


def _first_dep(refs: set[str], cte_order: list[str], tainted: set[str]) -> str | None:
    for name in cte_order:
        if name in tainted and name in refs:
            return name
    return None


def analyze_write_with(stmt: WriteWithQuery[object]) -> WriteWithPlan:
    """Classify CTEs and body of `stmt` into snapshot-probeable vs write-dependent parts."""
    probeable_reads: list[Cte | RecursiveCte] = []
    probeable_writes: list[WriteCte] = []
    reasons: list[str] = []
    tainted: set[str] = set()
    cte_order: list[str] = []

    for cte in stmt.ctes:
        if not isinstance(cte, (Cte, RecursiveCte, WriteCte)):
            continue
        refs = collect_referenced_cte_names(cte)
        dep = _first_dep(refs, cte_order, tainted)
        cte_order.append(cte.name)
        if isinstance(cte, WriteCte):
            tainted.add(cte.name)
            if dep is None:
                probeable_writes.append(cte)
            else:
                reasons.append(f"writable_cte: {cte.name} depends on {dep}")
        elif dep is None:
            probeable_reads.append(cte)
        else:
            tainted.add(cte.name)
            reasons.append(f"writable_cte: {cte.name} depends on {dep}")

    body_refs = collect_referenced_cte_names(stmt.query)
    body_dep = _first_dep(body_refs, cte_order, tainted)
    if body_dep is not None:
        reasons.append(f"writable_cte: main query depends on {body_dep}")
    return WriteWithPlan(
        probeable_read_ctes=tuple(probeable_reads),
        probeable_write_ctes=tuple(probeable_writes),
        body_probeable=body_dep is None,
        dependent_reasons=tuple(reasons),
    )
