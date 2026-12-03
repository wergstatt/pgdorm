from collections.abc import Callable
from dataclasses import dataclass
from typing import TypedDict, overload

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.enums import JoinKind, LateralJoinKind, _require_enum
from pgdorm.model import ColBase, Expr, PgValue, QueryBuildError, Table, unwrap_table_alias
from pgdorm.query._joins import (
    CrossJoin,
    CteTarget,
    FromSource,
    JoinPredicate,
    JoinSpec,
    LateralSource,
    OnExprJoin,
    ScalarSource,
    SelectSubquery,
    TableSource,
    resolve_join,
)


class RichJoinSpec(TypedDict, total=False):
    kind: str
    schema: str | None
    table: str
    alias: str | None
    using_cols: list[str] | None
    on_pairs: list[tuple[str, str, str, str]] | None
    on_expr: RustExpr | None
    extra_filter: RustExpr | None
    lateral_subquery: RustCompiledQuery | None


def encode_from_tables(
    sources: tuple[type[Table] | CteTarget, ...],
    *,
    resolve_schema_fn: Callable[[type[Table]], str | None],
) -> list[tuple[str | None, str, str | None, bool]] | None:
    if not sources:
        return None
    return [
        (None, s.name, None, True)
        if isinstance(s, CteTarget)
        else (resolve_schema_fn(s), s.__pg_table__, getattr(s, "__pg_alias__", None), False)
        for s in sources
    ]


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSubquery:
    """Correlated `LATERAL (SELECT ...) AS alias` subquery usable in `Select.join_lateral`."""

    subquery: SelectSubquery
    alias: str

    @overload
    def col[R: PgValue](self, col_name: str, py_type: type[R]) -> Expr[R]: ...

    @overload
    def col(self, col_name: str, py_type: None = None) -> Expr[PgValue]: ...

    def col[R: PgValue](
        self, col_name: str, py_type: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = py_type
        return Expr(RustExpr.column(col_name, self.alias), col_ref=(self.alias, col_name))


def lateral(subquery: SelectSubquery, *, alias: str) -> LateralSubquery:
    """Wrap a `Select` as a correlated `LATERAL` subquery with column accessors."""
    if not alias.strip():
        raise QueryBuildError("pg.lateral(..., alias=...) requires a non-empty alias")
    return LateralSubquery(subquery=subquery, alias=alias)


def build_table_join(
    source: FromSource,
    joins: tuple[JoinSpec, ...],
    target: type[Table],
    *,
    kind: JoinKind,
    via: ColBase | tuple[ColBase, ...] | None,
    on: Expr[bool] | None,
    require_using: bool,
) -> JoinSpec:
    if getattr(target, "__pg_is_cte__", False):
        raise TypeError(
            "Select.join(...) only joins schema Tables; "
            "use .join_cte(cte, left_col, right_col) for CTE targets."
        )
    if isinstance(source, ScalarSource):
        raise TypeError("Cannot join a Table onto a table-less Select")
    _require_enum(kind, JoinKind, param="kind")
    if kind is JoinKind.CROSS:
        if on is not None or via is not None:
            raise QueryBuildError("CROSS JOIN cannot specify on= or via=")
        base, alias = unwrap_table_alias(target)
        return JoinSpec(
            kind=JoinKind.CROSS, target=TableSource(table=base, alias=alias), predicate=CrossJoin()
        )
    if on is not None:
        if via is not None:
            raise QueryBuildError("Cannot combine join(on=...) with join(via=...)")
        base, alias = unwrap_table_alias(target)
        return JoinSpec(
            kind=kind, target=TableSource(table=base, alias=alias), predicate=OnExprJoin(expr=on)
        )
    if not isinstance(source, TableSource):
        raise TypeError("Cannot join a Table onto a CTE-rooted Select without explicit on=...")
    root_tbl = source.table if source.alias is None else source.table.alias(source.alias)
    existing = (
        root_tbl,
        *(
            j.target.table if j.target.alias is None else j.target.table.alias(j.target.alias)
            for j in joins
            if isinstance(j.target, TableSource)
        ),
    )
    return resolve_join(existing, target, kind=kind, via=via, require_using=require_using)


def build_lateral_join(
    target: LateralSubquery,
    *,
    kind: LateralJoinKind = LateralJoinKind.LEFT,
    on: Expr[bool] | None = None,
) -> JoinSpec:
    _require_enum(kind, LateralJoinKind, param="kind")
    if kind is LateralJoinKind.CROSS:
        if on is not None:
            raise QueryBuildError("CROSS JOIN LATERAL cannot specify on=")
        pred: JoinPredicate = CrossJoin()
    else:
        pred = OnExprJoin(expr=on if on is not None else Expr(RustExpr.param(True, "bool")))
    return JoinSpec(
        kind=JoinKind(kind.value),
        target=LateralSource(subquery=target.subquery, alias=target.alias),
        predicate=pred,
    )
