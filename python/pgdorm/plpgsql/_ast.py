from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pgdorm._pgdorm import RustExpr
from pgdorm.model import ColBase, Expr, ExprBase, PgValue, QueryBuildError
from pgdorm.query import lit

type Stmt = IfStmt | RaiseExceptionStmt | AssignStmt | ReturnStmt


def validate_record_qualifier(qualifier: str) -> str:
    if qualifier not in ("NEW", "OLD"):
        raise QueryBuildError(f"RecordRef.qualifier must be 'NEW' or 'OLD', got {qualifier!r}")
    return qualifier


@dataclass(frozen=True, kw_only=True, slots=True)
class RecordRef[M]:
    """Typed proxy for `NEW` or `OLD` trigger record columns."""

    qualifier: str
    accessed_cols: set[str] | None = None

    def __getattr__(self, name: str) -> Expr[Any]:  # typing-boundary: dynamic column attribute
        if name.startswith("_"):
            raise AttributeError(name)
        if self.accessed_cols is not None:
            self.accessed_cols.add(name)
        return Expr(RustExpr.column(name, validate_record_qualifier(self.qualifier)))

    def col(self, column: ColBase | str) -> Expr[Any]:  # typing-boundary: untyped col_ref
        col_name = column.name if isinstance(column, ColBase) else column
        if self.accessed_cols is not None:
            self.accessed_cols.add(col_name)
        return Expr(RustExpr.column(col_name, validate_record_qualifier(self.qualifier)))


@dataclass(frozen=True, kw_only=True, slots=True)
class IfStmt:
    cond: Expr[bool]
    then_stmts: tuple[Stmt, ...]
    else_stmts: tuple[Stmt, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class RaiseExceptionStmt:
    message: str
    args: tuple[Expr[object], ...] = ()
    errcode: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AssignStmt:
    target: ExprBase
    expr: ExprBase


@dataclass(frozen=True, kw_only=True, slots=True)
class ReturnStmt:
    expr: RecordRef[Any] | ExprBase | None = None  # typing-boundary: generic record ref


@dataclass(frozen=True, kw_only=True, slots=True)
class Body:
    stmts: tuple[Stmt, ...]


def block(*stmts: Stmt) -> Body:
    """Group PL/pgSQL statements into a `Body`."""
    return Body(stmts=stmts)


def if_(
    cond: Expr[bool],
    *then_stmts: Stmt,
    else_: Sequence[Stmt] | Stmt | None = None,
) -> IfStmt:
    """Build a PL/pgSQL `IF <cond> THEN ... [ELSE ...] END IF;` statement."""
    if not then_stmts:
        raise QueryBuildError("plpgsql.if_() requires at least one statement in the THEN branch.")
    if else_ is None:
        else_tuple: tuple[Stmt, ...] = ()
    elif isinstance(else_, Sequence):
        else_tuple = tuple(else_)
    else:
        else_tuple = (else_,)
    return IfStmt(cond=cond, then_stmts=then_stmts, else_stmts=else_tuple)


def raise_exception(
    message: str,
    *args: Expr[object],
    errcode: str | None = None,
) -> RaiseExceptionStmt:
    """Build a PL/pgSQL `RAISE EXCEPTION '...' [USING ERRCODE = '...'];` statement."""
    return RaiseExceptionStmt(message=message, args=args, errcode=errcode)


def assign(
    target: ExprBase | ColBase,
    expr: ExprBase | PgValue,
) -> AssignStmt:
    """Build a PL/pgSQL `<target> := <expr>;` assignment statement."""
    target_expr: ExprBase = (
        Expr(RustExpr.column(target.name, "NEW")) if isinstance(target, ColBase) else target
    )
    rhs: ExprBase = expr if isinstance(expr, ExprBase) else lit(expr)
    return AssignStmt(target=target_expr, expr=rhs)


def return_(
    expr: RecordRef[Any] | ExprBase | None = None,  # typing-boundary: generic record ref
) -> ReturnStmt:
    """Build a PL/pgSQL `RETURN <NEW|OLD|NULL|expr>;` statement."""
    return ReturnStmt(expr=expr)
