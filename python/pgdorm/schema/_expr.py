from dataclasses import dataclass

from pgdorm._pgdorm import RustExpr


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_last: bool = False
    table: str | None = None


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
