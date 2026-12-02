import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from pgdorm._pgdorm import RustExpr, new_uuidv7
from pgdorm.model._expr import Expr
from pgdorm.model._types import PgValue


@dataclass(frozen=True, kw_only=True, slots=True)
class ServerDefault:
    sql: str | None = None
    is_identity: bool = False
    client_factory: Callable[[], PgValue] | None = None


class ServerDefaultExprBase:
    """Non-generic base so `col(default=...)` accepts `ServerDefaultExpr[T]` without `Any`."""

    __slots__ = ()

    sql: str | None
    is_identity: bool
    client_factory: Callable[[], PgValue] | None


class ServerDefaultExpr[T](Expr[T], ServerDefaultExprBase):
    """Expression that also acts as a PostgreSQL server-side column `DEFAULT` (e.g. `pg.now()`)."""

    __slots__ = ("client_factory", "is_identity", "sql")

    def __init__(
        self,
        rust: RustExpr,
        *,
        sql: str,
        pg_type: str | None = None,
    ) -> None:
        super().__init__(rust, pg_type=pg_type)
        self.sql = sql
        self.is_identity = False
        self.client_factory = None


def identity() -> ServerDefault:
    return ServerDefault(is_identity=True)


def now() -> ServerDefaultExpr[datetime]:
    return ServerDefaultExpr(RustExpr.func("now", []), sql="now()", pg_type="timestamptz")


def uuidv7(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="uuidv7()",
        client_factory=new_uuidv7 if client_generated else None,
    )


def default_literal(value: bool | int | float | str | Decimal) -> ServerDefault:
    """Declare a typed PostgreSQL literal column `DEFAULT` (e.g. `default_literal(False)`)."""
    if isinstance(value, bool):
        return ServerDefault(sql="true" if value else "false")
    if isinstance(value, int):
        return ServerDefault(sql=str(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"default_literal() requires a finite Decimal, got {value!r}")
        return ServerDefault(sql=str(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"default_literal() requires a finite float, got {value!r}")
        return ServerDefault(sql=repr(value))
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        return ServerDefault(sql=f"'{escaped}'")
    raise TypeError(f"Unsupported default_literal() value type: {type(value).__name__}")


def default_expr(expr_sql: str) -> ServerDefault:
    """Declare a PostgreSQL server-side column `DEFAULT` expression (e.g. `nextval(...)`)."""
    stripped = expr_sql.strip()
    if not stripped:
        raise ValueError("default_expr() requires a non-empty SQL expression")
    return ServerDefault(sql=stripped)
