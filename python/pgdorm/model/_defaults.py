import copy
import json
import math
import re
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, is_dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Literal
from uuid import UUID, uuid4, uuid7

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import OnDelete, UniqueNulls, _require_opt_enum
from pgdorm.model._expr import Expr
from pgdorm.model._types import (
    UNSET,
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    UnsetType,
    _ModelDumpable,
    is_plain_int,
)


def validate_fk_deferrable(
    on_delete: OnDelete | None, *, deferrable: bool, initially_deferred: bool
) -> None:
    _require_opt_enum(on_delete, OnDelete, param="on_delete")
    if initially_deferred and not deferrable:
        raise SchemaLintError(
            "ForeignKey with initially_deferred=True must also set deferrable=True."
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class GeneratedSpec:
    expr_sql: str
    stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class _FkSpecBase:
    on_delete: OnDelete | None = None
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

    def __post_init__(self) -> None:
        validate_fk_deferrable(
            self.on_delete, deferrable=self.deferrable, initially_deferred=self.initially_deferred
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeySpec(_FkSpecBase):
    ref_table: str
    ref_column: str
    ref_schema: str | None = None
    ref_type_table: TableRef | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SelfForeignKeySpec(_FkSpecBase):
    ref_column: str | None = None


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
    manual: bool = False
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


def new_uuidv7() -> UUID:
    """Generate a monotonic RFC 9562 UUIDv7 using stdlib `uuid.uuid7()`."""
    return uuid7()


def uuidv7(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="uuidv7()",
        is_pk_mode=True,
        client_factory=uuid7 if client_generated else None,
    )


def _validate_server_default(expr: str) -> str:
    cleaned = expr.strip()
    no_str = re.sub(r"'(?:''|[^'])*'", "", cleaned)
    flat = no_str
    while (nxt := re.sub(r"\([^()]*\)", "", flat)) != flat:
        flat = nxt
    if (
        not cleaned
        or any(tok in no_str for tok in ("'", ";", "--", "/*", "$"))
        or any(ch in flat for ch in "(),")
    ):
        raise SchemaLintError(
            f"server_default() requires a single valid non-empty SQL expression: {expr!r}"
        )
    return cleaned


def _insert_clause_before(sql: str, clause: str, markers: tuple[str, ...]) -> str:
    for marker in markers:
        if (idx := sql.find(marker)) != -1:
            return f"{sql[:idx]}\n{clause}{sql[idx:]}"
    return f"{sql}\n{clause}"


def compile_static_select_sql(
    select_stmt: object,
    compile_fn: Callable[..., object],
    *,
    search_path: str | None = None,
) -> str:
    """Compile a `Select` into parameter-free DDL SQL (for `@pg.function` and `View`)."""
    compiled = compile_fn(select_stmt, search_path=search_path)
    if not getattr(compiled, "param_types", ()):
        return str(getattr(compiled, "sql", ""))
    base = replace(
        select_stmt,  # ty: ignore[invalid-argument-type]
        _filter=None,
        _having=None,
        _limit=None,
        _offset=None,
    )
    sql = str(getattr(compile_fn(base, search_path=search_path), "sql", ""))
    if (flt := getattr(select_stmt, "_filter", None)) is not None:
        where_sql = flt._rust.to_plpgsql_sql()
        clause = f"  AND ({where_sql})" if "\nWHERE " in sql else f"WHERE {where_sql}"
        sql = _insert_clause_before(sql, clause, ("\nGROUP BY ", "\nORDER BY "))
    if (hav := getattr(select_stmt, "_having", None)) is not None:
        sql = _insert_clause_before(sql, f"HAVING {hav._rust.to_plpgsql_sql()}", ("\nORDER BY ",))
    for attr, kw in (("_limit", "LIMIT"), ("_offset", "OFFSET")):
        if (val := getattr(select_stmt, attr, None)) is not None:
            sql = f"{sql}\n{kw} {val}"
    return sql


def server_default(
    expr: str,
    *,
    client_factory: Callable[[], PgValue] | None = None,
) -> ServerDefault:
    """Declare a server-side PostgreSQL `DEFAULT` expression with an optional client factory."""
    return ServerDefault(
        sql=_validate_server_default(expr), is_pk_mode=True, client_factory=client_factory
    )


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


def _scalar_numeric_sql(value: float | Decimal) -> str:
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
    out: str | None = None
    match value:
        case None:
            pass
        case bool():
            out = "true" if value else "false"
        case Enum():
            raw = value.value
            out = str(raw) if is_plain_int(raw) else _quote_sql_str(str(raw))
        case int() | float() | Decimal():
            out = _scalar_numeric_sql(value)
        case str():
            out = _quote_sql_str(value)
        case Mapping() if pg_type in ("json", "jsonb"):
            out = _quote_sql_str(json.dumps(value, separators=(",", ":")))
        case list() | tuple():
            if pg_type in ("json", "jsonb"):
                out = _quote_sql_str(json.dumps(list(value), separators=(",", ":")))
            elif pg_type.endswith("[]") and not value:
                out = "'{}'"
    return out


def _is_mutable_default(value: object) -> bool:
    return isinstance(value, (bytearray, _ModelDumpable)) or (
        is_dataclass(value)
        and not isinstance(value, type)
        and not getattr(getattr(type(value), "__dataclass_params__", None), "frozen", False)
    )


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
    if spec.secret and spec.default is not None:
        raise SchemaLintError(
            "secret=True columns cannot declare a static default literal "
            "(would embed plaintext in DDL)."
        )
    if _is_mutable_default(spec.default):
        raise SchemaLintError(
            f"Mutable default {type(spec.default).__name__!r} requires default_factory=..."
        )
    sql_def = scalar_default_sql(spec.default, pg_ty)
    if isinstance(spec.default, (dict, list)):
        tpl = copy.deepcopy(spec.default)
        return replace(
            spec, default=UNSET, default_factory=lambda: copy.deepcopy(tpl), default_sql=sql_def
        )
    return replace(spec, default_sql=sql_def) if sql_def is not None else spec
