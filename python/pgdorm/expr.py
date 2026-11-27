from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, cast

from pgdorm._pgdorm import RustExpr

if TYPE_CHECKING:
    from pgdorm.columns import Col
    from pgdorm.table import Table

LockMode = Literal["update", "no_key_update", "share", "key_share"]
JoinKind = Literal["inner", "left"]


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_last: bool = False
    table: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ReturningRef:
    kind: Literal["col", "old", "new", "merge_action"]
    column: str


def old(col: Col[Any]) -> ReturningRef:
    return ReturningRef(kind="old", column=col.name)


def new(col: Col[Any]) -> ReturningRef:
    return ReturningRef(kind="new", column=col.name)


def merge_action() -> ReturningRef:
    return ReturningRef(kind="merge_action", column="")


@dataclass(frozen=True, kw_only=True, slots=True)
class CurrvalRef:
    table: type[Table]
    column: str


def currval(col: Col[int]) -> int:
    return cast(int, CurrvalRef(table=col.owner, column=col.name))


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
