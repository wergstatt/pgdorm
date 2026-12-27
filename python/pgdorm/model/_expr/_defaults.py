"""Column default helpers, `UNSET` sentinel, `ServerDefault`, and UUIDv7 generator."""

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from functools import singledispatch
from uuid import UUID, uuid4, uuid7

from pgdorm.enums import GeneratedMode, OnDelete, PartitionStrategy, UniqueNulls
from pgdorm.model._expr._errors import SchemaLintError
from pgdorm.model._expr._geom import Box, Point
from pgdorm.model._expr._idents import quote_literal


class UnsetType:
    """Singleton sentinel type distinguishing omitted fields from explicit `None`."""

    __slots__ = ()

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "UNSET"


UNSET = UnsetType()

_DEFAULT_FORBIDDEN_TOKENS = (";", "--", "/*", "*/")


def _bad_default_sql(sql: str) -> SchemaLintError:
    return SchemaLintError(f"ServerDefault requires a valid non-empty SQL expression: {sql!r}")


def _scan_quoted_literal(sql: str, pos: int) -> int:
    pos += 1
    n = len(sql)
    while pos < n:
        if sql[pos] == "'":
            if pos + 1 < n and sql[pos + 1] == "'":
                pos += 2
                continue
            return pos + 1
        pos += 1
    raise _bad_default_sql(sql)


def _step_bracket_char(sql: str, ch: str, stack: list[str]) -> None:
    if ch in ("(", "["):
        stack.append(")" if ch == "(" else "]")
    elif ch in (")", "]"):
        if not stack or stack[-1] != ch:
            raise _bad_default_sql(sql)
        stack.pop()
    elif ch == "," and not stack:
        raise _bad_default_sql(sql)


def _scan_default_brackets(sql: str) -> None:
    stack: list[str] = []
    pos = 0
    while pos < len(sql):
        ch = sql[pos]
        if ch == "'":
            pos = _scan_quoted_literal(sql, pos)
            continue
        _step_bracket_char(sql, ch, stack)
        pos += 1
    if stack:
        raise _bad_default_sql(sql)


def _validate_server_default_sql(sql: str) -> str:
    if not isinstance(sql, str) or not sql.strip() or "\x00" in sql:
        raise _bad_default_sql(sql)
    if any(tok in sql for tok in _DEFAULT_FORBIDDEN_TOKENS):
        raise _bad_default_sql(sql)
    _scan_default_brackets(sql)
    return sql.strip()


@dataclass(frozen=True, kw_only=True, slots=True)
class ServerDefault:
    """Explicit PostgreSQL column `DEFAULT` expression with optional client factory."""

    sql: str | None = None
    is_identity: bool = False
    client_factory: Callable[[], object] | None = None

    def __post_init__(self) -> None:
        if not self.is_identity:
            if self.sql is None:
                raise SchemaLintError("ServerDefault requires a valid non-empty SQL expression.")
            object.__setattr__(self, "sql", _validate_server_default_sql(self.sql))


new_uuidv7 = uuid7


def current_date() -> ServerDefault:
    return ServerDefault(sql="CURRENT_DATE")


def uuidv4(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="gen_random_uuid()",
        client_factory=uuid4 if client_generated else None,
    )


def uuidv7(*, client_generated: bool = False) -> ServerDefault:
    return ServerDefault(
        sql="uuidv7()",
        client_factory=uuid7 if client_generated else None,
    )


@singledispatch
def _scalar_default_value(val: object, _pg_type: str) -> str | None:
    _ = val
    return None


@_scalar_default_value.register(bool)
def _default_bool(val: bool, _pg_type: str) -> str:
    return "true" if val else "false"


@_scalar_default_value.register(int)
def _default_int(val: int, _pg_type: str) -> str:
    return str(val)


@_scalar_default_value.register(float)
def _default_float(val: float, _pg_type: str) -> str:
    if not math.isfinite(val):
        raise ValueError(f"Default must be a finite float, got {val!r}")
    return repr(val)


@_scalar_default_value.register(Decimal)
def _default_decimal(val: Decimal, _pg_type: str) -> str:
    if not val.is_finite():
        raise ValueError(f"Default must be a finite Decimal, got {val!r}")
    return str(val)


@_scalar_default_value.register(str)
def _default_str(val: str, _pg_type: str) -> str:
    return quote_literal(val)


@_scalar_default_value.register(Point)
def _default_point(val: Point, _pg_type: str) -> str:
    return f"{quote_literal(str(val))}::point"


@_scalar_default_value.register(Box)
def _default_box(val: Box, _pg_type: str) -> str:
    return f"{quote_literal(str(val))}::box"


@_scalar_default_value.register(list)
def _default_list(val: list[object], pg_type: str) -> str | None:
    if not val and pg_type.endswith("[]"):
        return "'{}'"
    return None


@_scalar_default_value.register(UUID)
def _default_uuid(val: UUID, _pg_type: str) -> str:
    return f"{quote_literal(str(val))}::uuid"


@_scalar_default_value.register(datetime)
def _default_datetime(val: datetime, _pg_type: str) -> str:
    return f"{quote_literal(val.isoformat())}::timestamptz"


@_scalar_default_value.register(date)
def _default_date(val: date, _pg_type: str) -> str:
    return f"{quote_literal(val.isoformat())}::date"


@_scalar_default_value.register(time)
def _default_time(val: time, _pg_type: str) -> str:
    return f"{quote_literal(val.isoformat())}::time"


@_scalar_default_value.register(timedelta)
def _default_timedelta(val: timedelta, _pg_type: str) -> str:
    return f"{quote_literal(f'{val.total_seconds()} seconds')}::interval"


def scalar_default_sql(val: object, pg_type: str) -> str | None:
    if isinstance(val, Enum):
        val = val.value
    if val is None:
        return "NULL"
    return _scalar_default_value(val, pg_type)


@dataclass(frozen=True, kw_only=True, slots=True)
class _FieldFkView:
    """Read-only FK metadata view exposed as `_FieldSpec.fk` prior to table binding."""

    target: object
    on_delete: OnDelete | None
    defer: object
    auto_index: bool
    enforced: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class _FieldSpec:
    """Internal column specification returned by `pk()`, `col()`, `fk()`, `jsonb()`, etc."""

    primary_key: bool = False
    identity: bool = False
    unique: bool = False
    nulls: UniqueNulls | None = None
    index: bool = False
    default: object = UNSET
    default_factory: Callable[[], object] | None = None
    default_sql: str | None = None
    server_managed: bool = False
    immutable: bool = False
    secret: bool = False
    comment: str | None = None
    fk_target: object = None
    fk_on_delete: OnDelete | None = None
    fk_defer: object = None
    fk_auto_index: bool = True
    fk_enforced: bool = True
    is_self_fk: bool = False
    self_fk_target_col: str | None = None
    is_logical_fk: bool = False
    is_jsonb: bool = False
    is_public_id: bool = False
    is_partition_key: bool = False
    partition_strategy: PartitionStrategy | None = None
    is_created_at: bool = False
    is_updated_at: bool = False
    updated_at_ignore: tuple[str, ...] = ()
    generated_mode: GeneratedMode | None = None
    generated_expr: Callable[[object], object] | None = None
    discriminator_target: object = None

    @property
    def fk(self) -> _FieldFkView | None:
        if self.fk_target is None and not self.is_self_fk:
            return None
        return _FieldFkView(
            target=self.fk_target,
            on_delete=self.fk_on_delete,
            defer=self.fk_defer,
            auto_index=self.fk_auto_index,
            enforced=self.fk_enforced,
        )

    @property
    def self_fk(self) -> _FieldFkView | None:
        return self.fk if self.is_self_fk else None

    @property
    def stamp_ignore(self) -> tuple[str, ...]:
        return self.updated_at_ignore


def _make_list_copy_factory(items: list[object]) -> Callable[[], list[object]]:
    frozen = tuple(items)
    return lambda: list(frozen)


def _finalize_server_default(spec: _FieldSpec, val: ServerDefault) -> _FieldSpec:
    if spec.default_factory is not None and val.client_factory is not None:
        raise SchemaLintError(
            "Cannot combine ServerDefault(client_factory=...) with default_factory=..."
        )
    factory = spec.default_factory or val.client_factory
    return replace(spec, default=UNSET, default_factory=factory, default_sql=val.sql)


def _finalize_array_default(spec: _FieldSpec, val: list[object]) -> _FieldSpec:
    if not val:
        return replace(spec, default=UNSET, default_factory=list, default_sql="'{}'")
    return replace(
        spec,
        default=UNSET,
        default_factory=_make_list_copy_factory(val),
        default_sql=spec.default_sql,
    )


def finalize_field_defaults(spec: _FieldSpec, pg_type: str) -> _FieldSpec:
    val = spec.default
    if isinstance(val, ServerDefault):
        return _finalize_server_default(spec, val)
    if val is UNSET:
        return spec
    if isinstance(val, list) and pg_type.endswith("[]"):
        return _finalize_array_default(spec, val)
    if isinstance(val, (bytearray, set, dict, list)):
        raise SchemaLintError(
            f"Mutable default {val!r} is forbidden; use `default_factory=...` instead."
        )
    if spec.default_sql is None and val is not None:
        sql = scalar_default_sql(val, pg_type)
        if sql is not None:
            return replace(spec, default_sql=sql)
    return spec


__all__ = [
    "UNSET",
    "ServerDefault",
    "UnsetType",
    "_FieldSpec",
    "current_date",
    "finalize_field_defaults",
    "new_uuidv7",
    "scalar_default_sql",
    "uuidv4",
    "uuidv7",
]
