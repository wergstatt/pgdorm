from dataclasses import dataclass

from pgdorm.enums import IndexOrder, UniqueNulls, _require_opt_enum
from pgdorm.model._columns import ColBase
from pgdorm.model._expr import Expr, ExprBase
from pgdorm.model._expr_ops import OrderSpec

type ColRefArg = ColBase


@dataclass(frozen=True, kw_only=True, slots=True)
class LegacyWhere:
    """Migrate-only wrapper for legacy PostgreSQL partial-index predicates (`pgm.legacy_where`)."""

    expr_sql: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False


type IndexColArg = ColRefArg | _IndexOrder | OrderSpec


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level B-tree index (composite, unique, sort order, and `where=`)."""

    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    nulls: UniqueNulls | None = None
    where_sql: str | None = None

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool = False,
        nulls: UniqueNulls | None = None,
        where: Expr[bool] | LegacyWhere | None = None,
    ) -> None:
        _require_opt_enum(nulls, UniqueNulls, param="nulls")
        if where is None:
            where_sql: str | None = None
        elif isinstance(where, LegacyWhere):
            where_sql = where.expr_sql
        elif isinstance(where, ExprBase):
            where_sql = where._rust.to_ddl_sql()
        else:
            raise TypeError(
                "pg.Index(..., where=...) expects a typed pg.Expr[bool], "
                f"got {type(where).__name__}."
            )
        object.__setattr__(self, "col_refs", (first, *rest))
        object.__setattr__(self, "unique", unique)
        object.__setattr__(self, "nulls", nulls)
        object.__setattr__(self, "where_sql", where_sql)

    @staticmethod
    def asc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=False, nulls_first=nulls_first, nulls_last=nulls_last)

    @staticmethod
    def desc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=True, nulls_first=nulls_first, nulls_last=nulls_last)
