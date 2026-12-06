from pgdorm.model import QueryBuildError
from pgdorm.query._compose import Cte, SetOpBase, WriteCte
from pgdorm.query._dml import Delete, Update
from pgdorm.query._insert_select import InsertFromSelect
from pgdorm.query._join_types import CteSource, LateralSource
from pgdorm.query._select import Returning, Select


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
        case Cte() | WriteCte():
            _visit_target(node, bound, seen, order)
        case _:
            return


def collect_unbound_ctes(
    node: object, *, bound: frozenset[str] = frozenset()
) -> tuple[Cte, ...]:
    """Collect referenced read `Cte`s in topological order; reject unbound `WriteCte`s."""
    seen: dict[str, Cte] = {}
    order: list[Cte] = []
    _visit_node(node, bound, seen, order)
    return tuple(order)
