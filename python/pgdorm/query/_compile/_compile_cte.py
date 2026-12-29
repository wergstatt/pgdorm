"""CTE hoisting, CTE SQL rendering, and `SetOp` compiler helpers."""

from collections.abc import Callable, Sequence
from functools import lru_cache

from pgdorm.enums import SetOpKind
from pgdorm.model import AliasedExpr, ColBase, ExprBase, NamedExpr, QueryBuildError
from pgdorm.query._ast import (
    Cte,
    RecursiveCte,
    Select,
    SetOp,
    WithQuery,
    WriteCte,
    WriteWithQuery,
)
from pgdorm.query._compile._ddl_validate import quote_ident
from pgdorm.query._compile._sql_fmt import format_cte_block
from pgdorm.query._compile._writer import SqlWriter, format_inline_lit

_SETOP_KW: dict[SetOpKind, str] = {
    SetOpKind.UNION: "UNION",
    SetOpKind.UNION_ALL: "UNION ALL",
    SetOpKind.INTERSECT: "INTERSECT",
    SetOpKind.INTERSECT_ALL: "INTERSECT ALL",
    SetOpKind.EXCEPT: "EXCEPT",
    SetOpKind.EXCEPT_ALL: "EXCEPT ALL",
}


def _contains_row_lock(q: object) -> bool:
    if isinstance(q, Select):
        return q.row_lock is not None
    if isinstance(q, SetOp):
        return _contains_row_lock(q.left) or _contains_row_lock(q.right)
    if isinstance(q, (WithQuery, WriteWithQuery)):
        return _contains_row_lock(q.query)
    return False  # pragma: no cover  # defensive: non-query fallback


def collect_unbound_ctes(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    *,
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte] | None = None,
) -> None:
    """Recursively discover unbound read/recursive CTEs referenced inside a statement."""
    by_name: dict[str, Cte | WriteCte | RecursiveCte] = (
        seen_by_name if seen_by_name is not None else {c.name: c for c in out}
    )
    _walk_for_ctes(obj, bound_names, out, set(), by_name)


def _walk_for_ctes(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    if obj is None or isinstance(obj, (str, bytes, int, float, bool)):
        return
    oid = id(obj)
    if oid in seen_ids:
        return
    seen_ids.add(oid)
    if isinstance(obj, WriteCte):
        if obj.name not in bound_names:
            raise QueryBuildError(
                f"Writable CTE '{obj.name}' must be explicitly bound with "
                f"pg.with_({obj.name}, query=...)"
            )
        return
    if isinstance(obj, (Cte, RecursiveCte)):
        _record_unbound_cte(obj, bound_names, out, seen_ids, seen_by_name)
        return
    _walk_children_for_ctes(obj, bound_names, out, seen_ids, seen_by_name)


def _record_unbound_cte(
    obj: Cte | RecursiveCte,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    existing = seen_by_name.get(obj.name)
    if existing is not None and existing is not obj:
        raise QueryBuildError(f"Duplicate CTE name '{obj.name}'")
    if obj.name in bound_names:
        return
    if isinstance(obj, Cte):
        _walk_for_ctes(obj.query, bound_names, out, seen_ids, seen_by_name)
    else:
        _walk_for_ctes(obj.base, bound_names, out, seen_ids, seen_by_name)
        _walk_for_ctes(obj.step, bound_names, out, seen_ids, seen_by_name)
    bound_names.add(obj.name)
    seen_by_name[obj.name] = obj
    out.append(obj)


def _walk_children_for_ctes(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    if isinstance(obj, (AliasedExpr, ExprBase)):
        _walk_for_ctes(obj.node, bound_names, out, seen_ids, seen_by_name)
        return
    if isinstance(obj, (tuple, list)):
        for it in obj:
            _walk_for_ctes(it, bound_names, out, seen_ids, seen_by_name)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            _walk_for_ctes(v, bound_names, out, seen_ids, seen_by_name)
        return
    _walk_slot_attrs_mro(obj, bound_names, out, seen_ids, seen_by_name)


_SKIP_SLOTS = frozenset(
    {
        "__weakref__",
        "__dict__",
        "table",
        "into_target",
        "include_slots",
        "rows",
        "source_rows",
        "col_arrays",
    }
)


@lru_cache(maxsize=256)
def _slot_attrs_for_type(cls: type[object]) -> tuple[str, ...]:
    attrs: list[str] = []
    seen: set[str] = set()
    for base in cls.__mro__:
        slots = getattr(base, "__slots__", ())
        names = (slots,) if isinstance(slots, str) else slots
        for attr in names:
            if attr not in _SKIP_SLOTS and attr not in seen:
                seen.add(attr)
                attrs.append(attr)
    return tuple(attrs)


def _walk_slot_attrs_mro(
    obj: object,
    bound_names: set[str],
    out: list[Cte | RecursiveCte],
    seen_ids: set[int],
    seen_by_name: dict[str, Cte | WriteCte | RecursiveCte],
) -> None:
    for attr in _slot_attrs_for_type(type(obj)):
        val = getattr(obj, attr, None)
        if val is not None:
            _walk_for_ctes(val, bound_names, out, seen_ids, seen_by_name)


def render_cte_list(
    writer: SqlWriter,
    ctes: Sequence[Cte | WriteCte | RecursiveCte],
    render_any_stmt: Callable[[SqlWriter, object, bool], str],
) -> str:
    """Render `WITH [RECURSIVE] cte1 AS (...), cte2 AS (...)`."""
    prefix = "WITH RECURSIVE " if any(isinstance(c, RecursiveCte) for c in ctes) else "WITH "
    blocks = [_render_single_cte(writer, c, render_any_stmt) for c in ctes]
    return prefix + ",\n".join(blocks)


def _render_single_cte(
    writer: SqlWriter,
    c: Cte | WriteCte | RecursiveCte,
    render_any_stmt: Callable[[SqlWriter, object, bool], str],
) -> str:
    if isinstance(c, RecursiveCte):
        base_sql = render_any_stmt(writer, c.base, False)
        step_sql = render_any_stmt(writer, c.step, False)
        comb = "UNION ALL" if c.union_all else "UNION"
        body = f"{base_sql}\n{comb}\n{step_sql}"
        tail = _render_search_cycle(c)
        return f"{format_cte_block(c.name, body, columns=c.columns)}{tail}"
    mat = c.materialized if isinstance(c, Cte) else None
    body = render_any_stmt(writer, c.query, False)
    return format_cte_block(c.name, body, columns=c.columns, materialized=mat)


def _render_search_cycle(c: RecursiveCte) -> str:
    parts: list[str] = []
    if c.search is not None:
        order_kw = "DEPTH" if c.search.order.value == "depth" else "BREADTH"
        raw_by = c.search.by if isinstance(c.search.by, tuple) else (c.search.by,)
        by_cols = ", ".join(quote_ident(_col_or_str(col)) for col in raw_by)
        parts.append(
            f"\n  SEARCH {order_kw} FIRST BY {by_cols} SET {quote_ident(c.search.set_col)}"
        )
    if c.cycle is not None:
        raw_cyc = c.cycle.columns if isinstance(c.cycle.columns, tuple) else (c.cycle.columns,)
        cyc_cols = ", ".join(quote_ident(_col_or_str(col)) for col in raw_cyc)
        mark_default = ""
        if c.cycle.mark_value is not True or c.cycle.default_value is not False:
            mark_sql = format_inline_lit(c.cycle.mark_value)
            def_sql = format_inline_lit(c.cycle.default_value)
            mark_default = f" TO {mark_sql} DEFAULT {def_sql}"
        parts.append(
            f"\n  CYCLE {cyc_cols} SET {quote_ident(c.cycle.set_col)}{mark_default} "
            f"USING {quote_ident(c.cycle.using_col)}"
        )
    return "".join(parts)


def _col_or_str(item: object) -> str:
    return item.name if isinstance(item, (ColBase, AliasedExpr, NamedExpr)) else str(item)


def compile_set_op_body(
    writer: SqlWriter,
    set_op: SetOp[object],
    render_any_stmt: Callable[[SqlWriter, object, bool], str],
) -> str:
    """Render `SetOp` (`UNION [ALL]` / `INTERSECT [ALL]` / `EXCEPT [ALL]`)."""
    if _contains_row_lock(set_op.left) or _contains_row_lock(set_op.right):
        raise QueryBuildError("Row-level locking is not allowed inside UNION/INTERSECT/EXCEPT arms")
    left_sql = render_any_stmt(writer, set_op.left, False)
    right_sql = render_any_stmt(writer, set_op.right, False)
    lines = [left_sql, _SETOP_KW[set_op.op], right_sql]
    if set_op.order_by_specs:
        ob = ", ".join(writer.write_order_spec(o) for o in set_op.order_by_specs)
        lines.append(f"ORDER BY {ob}")
    if set_op.limit_val is not None:
        if (
            set_op.limit_val > 0
            and not set_op.order_by_specs
            and set_op.limit_unordered_reason is None
        ):
            raise QueryBuildError(
                "LIMIT without ORDER BY produces non-deterministic row order in PostgreSQL; "
                "add .order_by(...) or pass .limit(n, allow_unordered=True, reason='...')"
            )
        lines.append(f"LIMIT {writer.bind_value(set_op.limit_val, 'int8')}")
    if set_op.offset_val is not None:
        lines.append(f"OFFSET {writer.bind_value(set_op.offset_val, 'int8')}")
    return "\n".join(lines)
