from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from pgdorm._pgdorm import RustExpr

if TYPE_CHECKING:
    from pgdorm.columns import Col
    from pgdorm.table import Table

LockMode = Literal["update", "no_key_update", "share", "key_share"]
JoinKind = Literal["inner", "left"]


@dataclass(frozen=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_last: bool = False
    table: str | None = None


@dataclass(frozen=True, slots=True)
class ReturningRef:
    kind: Literal["col", "old", "new", "merge_action"]
    column: str


def old(col: Col[Any]) -> ReturningRef:
    return ReturningRef("old", col.name)


def new(col: Col[Any]) -> ReturningRef:
    return ReturningRef("new", col.name)


def merge_action() -> ReturningRef:
    return ReturningRef("merge_action", "")


@dataclass(frozen=True, slots=True)
class CurrvalRef:
    table: type[Table]
    column: str


def currval(col: Col[int]) -> int:
    return cast(int, CurrvalRef(col.owner, col.name))


def _normalize_returning(
    table: type[Table],
    targets: tuple[Any, ...],
) -> tuple[bool, tuple[ReturningRef, ...]]:
    from pgdorm.columns import Col as ColCls

    if len(targets) == 1 and targets[0] is table:
        return True, tuple(ReturningRef("col", name) for name in table.__pg_column_order__)

    refs: list[ReturningRef] = []
    for item in targets:
        if isinstance(item, ReturningRef):
            refs.append(item)
        elif isinstance(item, ColCls):
            refs.append(ReturningRef("col", item.name))
        else:
            raise TypeError(f"Invalid RETURNING target: {item!r}")
    return False, tuple(refs)


class Expr:
    __slots__ = ("_rust",)

    def __init__(self, rust_expr: RustExpr) -> None:
        self._rust = rust_expr

    def __and__(self, other: Expr) -> Expr:
        return Expr(RustExpr.binary(self._rust, "AND", other._rust))

    def __or__(self, other: Expr) -> Expr:
        return Expr(RustExpr.binary(self._rust, "OR", other._rust))

    def __invert__(self) -> Expr:
        return Expr(RustExpr.not_(self._rust))


def _coerce_rhs(col: Col[Any], other: Any) -> RustExpr:
    from pgdorm.columns import Col as ColCls

    if isinstance(other, ColCls):
        return RustExpr.column(other.name, other.owner.__pg_table__)
    if isinstance(other, Expr):
        return other._rust
    return RustExpr.param(other, col.pg_type)
