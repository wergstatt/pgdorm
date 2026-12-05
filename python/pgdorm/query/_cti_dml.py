"""Joined-table (CTI) subtype writes: ancestors join by primary key, and DELETE removes the root.

`UPDATE cleaning_task ... FROM task WHERE task.task_id = cleaning_task.task_id` lets filters and
RETURNING reach inherited columns. Deleting a subtype deletes its root row (`USING` the subtype),
so `ON DELETE CASCADE` removes every level and no orphaned ancestor row keeps a stale variant.
"""

from dataclasses import dataclass, replace

from pgdorm._pgdorm import RustExpr
from pgdorm.model import CtiSubtypeInfo, Expr, QueryBuildError, Table
from pgdorm.query._compile_select import and_filter
from pgdorm.query._cti_scope import column_qualifier
from pgdorm.query._dml import Delete, Update
from pgdorm.query._select_cols import ReturningRefBase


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
