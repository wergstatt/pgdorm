import copy
import json
import math
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Literal
from uuid import uuid4

from pgdorm._pgdorm import RustExpr, new_uuidv7
from pgdorm.enums import OnDelete, UniqueNulls, _require_opt_enum
from pgdorm.model._expr import Expr
from pgdorm.model._types import (
    UNSET,
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    UnsetType,
    is_plain_int,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class GeneratedSpec:
    expr_sql: str
    stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeySpec:
    ref_table: str
    ref_column: str
    ref_schema: str | None = None
    on_delete: OnDelete | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True
    ref_type_table: TableRef | None = None

    def __post_init__(self) -> None:
        _require_opt_enum(self.on_delete, OnDelete, param="on_delete")
        if self.initially_deferred and not self.deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class SelfForeignKeySpec:
    ref_column: str | None = None
    on_delete: OnDelete | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

    def __post_init__(self) -> None:
        _require_opt_enum(self.on_delete, OnDelete, param="on_delete")
        if self.initially_deferred and not self.deferrable:
            raise SchemaLintError(
                "ForeignKey with initially_deferred=True must also set deferrable=True."
            )


type StampRole = Literal["created", "updated"]


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscriminatorSpec:
    type_table: TableRef
    ref_column: str
    enum_type: type[Enum]
    pg_type: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _FieldSpec:
    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    nulls: UniqueNulls | None = None
    index: bool = False
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    server_managed: bool = False
    secret: bool = False
    default: PgValue | UnsetType = UNSET
    default_factory: Callable[[], PgValue] | None = None
    default_sql: str | None = None
    fk: ForeignKeySpec | None = None
    self_fk: SelfForeignKeySpec | None = None
    generated: GeneratedSpec | None = None
    discriminator: DiscriminatorSpec | None = None
    # `pg.created_at()` / `pg.updated_at()`: server clock on INSERT, compiler-touched on UPDATE.
    stamp: StampRole | None = None
    comment: str | None = None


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


def make_legacy_default(expr_sql: str) -> ServerDefault:
    """Internal helper for `pgdorm.migrate.legacy_default` (never exposed on root `pg`)."""
    stripped = expr_sql.strip()
    if not stripped:
        raise ValueError("pgm.legacy_default(...) requires a non-empty SQL expression")
    return ServerDefault(sql=stripped)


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


def server_default(
    expr: str,
    *,
    client_factory: Callable[[], PgValue] | None = None,
) -> ServerDefault:
    """Declare a server-side PostgreSQL `DEFAULT` expression with an optional client factory."""
    cleaned = expr.strip()
    if not cleaned:
        raise ValueError("server_default() requires a non-empty SQL expression.")
    return ServerDefault(sql=cleaned, is_pk_mode=True, client_factory=client_factory)


_DEFAULT_TIME_ORDERED_EPOCH = datetime(2025, 1, 1, tzinfo=UTC)


def _make_time_ordered_bigint_factory(epoch_ms: int, random_bits: int) -> Callable[[], int]:
    def _gen() -> int:
        ms = (time.time_ns() // 1_000_000) - epoch_ms
        return (ms << random_bits) | secrets.randbits(random_bits)

    return _gen


def time_ordered_bigint(
    *,
    epoch: datetime = _DEFAULT_TIME_ORDERED_EPOCH,
    random_bits: int = 13,
    client_generated: bool = False,
) -> ServerDefault:
    """Time-ordered 63-bit `BIGINT` generator (`(ms_since_epoch << random_bits) | rand`)."""
    if epoch.tzinfo is None:
        raise ValueError("time_ordered_bigint() requires a timezone-aware epoch datetime.")
    if not (1 <= random_bits <= 22):
        raise ValueError(
            f"time_ordered_bigint() random_bits must be between 1 and 22, got {random_bits}."
        )
    epoch_ms = int(epoch.timestamp() * 1000)
    rand_scale = 1 << random_bits
    sql = (
        f"(((cast(extract(EPOCH FROM clock_timestamp()) * 1000 AS BIGINT) - {epoch_ms}) "
        f"<< {random_bits}) | cast(floor(random() * {rand_scale}) AS BIGINT))"
    )
    factory = _make_time_ordered_bigint_factory(epoch_ms, random_bits) if client_generated else None
    return ServerDefault(sql=sql, is_pk_mode=True, client_factory=factory)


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


def _numeric_default_sql(value: float | Decimal) -> str:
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


def _copy_default_factory(template: PgValue) -> Callable[[], PgValue]:
    def _make() -> PgValue:
        return copy.deepcopy(template)

    return _make


def apply_spec_type_modifiers(
    name: str, pg_ty: str, resolved: ResolvedColType, spec: _FieldSpec
) -> tuple[str, int | None, int | None, int | None]:
    max_len, prec, scale = resolved.max_length, resolved.numeric_precision, resolved.numeric_scale
    if spec.max_length is not None:
        if pg_ty != "text":
            raise SchemaLintError(
                f"Column {name!r}: max_len= only applies to str/TEXT columns, got {pg_ty!r}"
            )
        pg_ty, max_len = f"varchar({spec.max_length})", spec.max_length
    if spec.numeric_precision is not None:
        if pg_ty != "numeric":
            raise SchemaLintError(
                f"Column {name!r}: precision=/scale= only apply to Decimal/NUMERIC columns, "
                f"got {pg_ty!r}"
            )
        prec, scale = spec.numeric_precision, spec.numeric_scale
        pg_ty = f"numeric({prec},{scale})" if scale is not None else f"numeric({prec})"
    return pg_ty, max_len, prec, scale


def finalize_field_defaults(spec: _FieldSpec, pg_ty: str) -> _FieldSpec:
    if (
        isinstance(spec.default, UnsetType)
        or spec.default_sql is not None
        or spec.identity
        or spec.generated is not None
        or spec.primary_key
    ):
        return spec
    sql_def = scalar_default_sql(spec.default, pg_ty)
    if isinstance(spec.default, (dict, list)):
        return replace(
            spec,
            default=UNSET,
            default_factory=_copy_default_factory(copy.deepcopy(spec.default)),
            default_sql=sql_def,
        )
    return replace(spec, default_sql=sql_def) if sql_def is not None else spec
