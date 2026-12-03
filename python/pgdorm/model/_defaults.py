import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from uuid import uuid4

from pgdorm._pgdorm import RustExpr, new_uuidv7
from pgdorm.model._expr import Expr
from pgdorm.model._types import PgValue, is_plain_int


@dataclass(frozen=True, kw_only=True, slots=True)
class ServerDefault:
    sql: str | None = None
    is_identity: bool = False
    is_pk_mode: bool = False
    client_factory: Callable[[], PgValue] | None = None


class ServerDefaultExprBase:
    """Non-generic base so `col(default=...)` accepts `ServerDefaultExpr[T]` without `Any`."""

    __slots__ = ()

    sql: str | None
    is_identity: bool
    is_pk_mode: bool
    client_factory: Callable[[], PgValue] | None


class ServerDefaultExpr[T](Expr[T], ServerDefaultExprBase):
    """Expression that also acts as a PostgreSQL server-side column `DEFAULT` (e.g. `pg.now()`)."""

    __slots__ = ("client_factory", "is_identity", "is_pk_mode", "sql")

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
        self.is_pk_mode = False
        self.client_factory = None


def identity() -> ServerDefault:
    return ServerDefault(is_identity=True, is_pk_mode=True)


def now() -> ServerDefaultExpr[datetime]:
    return ServerDefaultExpr(RustExpr.func("now", []), sql="now()", pg_type="timestamptz")


def current_date() -> ServerDefault:
    return ServerDefault(sql="CURRENT_DATE")


def uuidv4(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="gen_random_uuid()",
        is_pk_mode=True,
        client_factory=uuid4 if client_generated else None,
    )


def uuidv7(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="uuidv7()",
        is_pk_mode=True,
        client_factory=new_uuidv7 if client_generated else None,
    )


def _quote_sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _collection_default_sql(value: PgValue, pg_type: str) -> str | None:
    if isinstance(value, Mapping) and pg_type in ("json", "jsonb"):
        return _quote_sql_str(json.dumps(value, separators=(",", ":")))
    if isinstance(value, (list, tuple)):
        if pg_type in ("json", "jsonb"):
            return _quote_sql_str(json.dumps(list(value), separators=(",", ":")))
        if pg_type.endswith("[]") and not value:
            return "'{}'"
    return None


def _numeric_default_sql(value: int | float | Decimal) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Column default requires a finite Decimal, got {value!r}")
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"Column default requires a finite float, got {value!r}")
        return repr(value)
    return str(value)


def scalar_default_sql(value: PgValue, pg_type: str) -> str | None:
    """Convert a static Python column default into its PostgreSQL `DEFAULT` SQL literal."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return str(value.value) if is_plain_int(value.value) else _quote_sql_str(str(value.value))
    if isinstance(value, (int, float, Decimal)):
        return _numeric_default_sql(value)
    if isinstance(value, str):
        return _quote_sql_str(value)
    return _collection_default_sql(value, pg_type)
