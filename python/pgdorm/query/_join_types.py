from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import JoinKind
from pgdorm.model import AnyTable, Expr, QueryBuildError
from pgdorm.query._unnest import UnnestSource


@runtime_checkable
class CteTarget(Protocol):
    """Structural protocol satisfied by `Cte` and `CteRef` for pure-ORM CTE queries & joins."""

    @property
    def __pg_is_cte__(self) -> bool: ...

    @property
    def name(self) -> str: ...

    def col(self, col_name: str) -> Expr: ...


class JoinLintError(QueryBuildError):
    """Raised on unindexed FKs, violated `require_using=True`, or ambiguous FKs."""


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSource:
    table: AnyTable
    alias: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CteSource:
    name: str
    target: CteTarget | None = None


@runtime_checkable
class SelectSubquery(Protocol):
    """Structural protocol satisfied by `Select` for typed `LATERAL` subqueries."""

    @property
    def _source(self) -> FromSource: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class AsofLateralSpec:
    target: TableSource
    predicate: Expr[bool]
    order_col: str
    descending: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class NearestLateralSpec:
    target: TableSource
    le_predicate: Expr[bool]
    gt_predicate: Expr[bool]
    le_dist: RustExpr
    gt_dist: RustExpr
    order_col: str
    k: int


@dataclass(frozen=True, kw_only=True, slots=True)
class LateralSource:
    subquery: SelectSubquery | AsofLateralSpec | NearestLateralSpec
    alias: str


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarSource:
    pass


type FromSource = TableSource | CteSource | ScalarSource | UnnestSource
type JoinTarget = TableSource | CteSource | LateralSource | UnnestSource


@dataclass(frozen=True, kw_only=True, slots=True)
class UsingJoin:
    cols: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnJoin:
    pairs: tuple[tuple[str, str, str, str], ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class OnExprJoin:
    expr: Expr[bool]


@dataclass(frozen=True, kw_only=True, slots=True)
class CrossJoin:
    pass


type JoinPredicate = UsingJoin | OnJoin | OnExprJoin | CrossJoin


@dataclass(frozen=True, kw_only=True, slots=True)
class JoinSpec:
    kind: JoinKind
    target: JoinTarget
    predicate: JoinPredicate
    lint_warning: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SemiJoinSpec:
    negated: bool
    target: TableSource
    predicate: Expr[bool]
    lint_warning: str | None = None
