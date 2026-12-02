from typing import assert_never

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.query._compile_select import (
    and_filter,
    compile_select,
    relation_filter,
    resolve_schema,
)
from pgdorm.query._compose import LateralJsonb, SetOpBase, WithQuery
from pgdorm.query._insert_select import InsertSourceQuery
from pgdorm.query._select import Select

type _CteWireSpec = tuple[
    str,
    list[str],
    bool,
    bool | None,
    RustCompiledQuery,
    tuple[bool, RustCompiledQuery] | None,
    tuple[str, list[str], str] | None,
    tuple[list[str], str, str] | None,
]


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


def compile_with_query[RetT](
    stmt: WithQuery[RetT], *, search_path: str | None
) -> RustCompiledQuery:
    cte_specs: list[_CteWireSpec] = [
        (
            c.name,
            list(c.columns),
            c.recursive,
            c.materialized,
            compile_subquery(c.base, search_path=search_path),
            (c.recursive_step[0], compile_subquery(c.recursive_step[1], search_path=search_path))
            if c.recursive_step is not None
            else None,
            (c.search[0], list(c.search[1]), c.search[2]) if c.search is not None else None,
            (list(c.cycle[0]), c.cycle[1], c.cycle[2]) if c.cycle is not None else None,
        )
        for c in stmt._ctes
    ]
    return RustCompiledQuery.compile_with_ctes(
        cte_specs, compile_subquery(stmt._main, search_path=search_path), tag=stmt._tag
    )


def compile_insert_source(q: InsertSourceQuery, *, search_path: str | None) -> RustCompiledQuery:
    if isinstance(q, WithQuery):
        return compile_with_query(q, search_path=search_path)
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
        {
            "parent_schema": resolve_schema(stmt._parent, search_path),
            "parent_table": stmt._parent.__pg_table__,
            "parent_cols": [c.name for c in stmt._parent_cols],
            "parent_key": stmt._parent_key.name,
            "child_schema": resolve_schema(stmt._child, search_path),
            "child_table": stmt._child.__pg_table__,
            "child_fk": stmt._child_fk.name,
            "json_fields": list(stmt._json_fields),
            "alias": stmt._alias,
            "child_order_by": stmt._child_order_by or None,
            "parent_filter": eff_parent_filter._rust if eff_parent_filter is not None else None,
            "child_filter": eff_child_filter._rust if eff_child_filter is not None else None,
            "order_by": stmt._order_by or None,
            "limit": stmt._limit,
            "tag": stmt._tag,
        }
    )
