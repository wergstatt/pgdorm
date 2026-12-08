from dataclasses import dataclass
from typing import Literal

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.plpgsql._ast import (
    AssignStmt,
    Body,
    IfStmt,
    RaiseExceptionStmt,
    RecordRef,
    Stmt,
    validate_record_qualifier,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PlpgsqlStmtSpec:
    kind: Literal["if", "raise_exception", "assign", "return"]
    cond_sql: str | None = None
    then_stmts: tuple[PlpgsqlStmtSpec, ...] = ()
    else_stmts: tuple[PlpgsqlStmtSpec, ...] = ()
    message: str | None = None
    args_sql: tuple[str, ...] = ()
    errcode: str | None = None
    target: str | None = None
    expr_sql: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTriggerFunctionSpec:
    schema: str
    name: str
    stmts: tuple[PlpgsqlStmtSpec, ...]
    or_replace: bool = True
    security_definer: bool = False


def _stmt_to_spec(stmt: Stmt) -> PlpgsqlStmtSpec:
    match stmt:
        case IfStmt(cond=cond, then_stmts=then_s, else_stmts=else_s):
            return PlpgsqlStmtSpec(
                kind="if",
                cond_sql=cond._rust.to_plpgsql_sql(),
                then_stmts=tuple(_stmt_to_spec(s) for s in then_s),
                else_stmts=tuple(_stmt_to_spec(s) for s in else_s),
            )
        case RaiseExceptionStmt(message=msg, args=args, errcode=code):
            return PlpgsqlStmtSpec(
                kind="raise_exception",
                message=msg,
                args_sql=tuple(a._rust.to_plpgsql_sql() for a in args),
                errcode=code,
            )
        case AssignStmt(target=target, expr=expr):
            return PlpgsqlStmtSpec(
                kind="assign",
                target=target._rust.to_plpgsql_sql(),
                expr_sql=expr._rust.to_plpgsql_sql(),
            )
        case _:
            expr = stmt.expr
            if expr is None:
                expr_sql = None
            elif isinstance(expr, RecordRef):
                expr_sql = validate_record_qualifier(expr.qualifier)
            else:
                expr_sql = expr._rust.to_plpgsql_sql()
            return PlpgsqlStmtSpec(kind="return", expr_sql=expr_sql)


def compile_trigger_function(
    *,
    schema: str,
    name: str,
    body: Body,
    or_replace: bool = True,
    security_definer: bool = False,
) -> RustCompiledDdl:
    """Compile a typed PL/pgSQL `Body` into a `CREATE [OR REPLACE] FUNCTION` DDL handle."""
    spec = CreateTriggerFunctionSpec(
        schema=schema,
        name=name,
        stmts=tuple(_stmt_to_spec(s) for s in body.stmts),
        or_replace=or_replace,
        security_definer=security_definer,
    )
    return RustCompiledDdl.create_trigger_function(spec)
