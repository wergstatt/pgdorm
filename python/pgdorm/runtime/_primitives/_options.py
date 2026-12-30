"""Frozen runtime option, telemetry, pool stats, and doctor report dataclasses."""

import math
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from pgdorm.enums import CheckStatus, IsolationLevel, PoolMode
from pgdorm.model import (
    ColBase,
    FrozenRegistry,
    JsonValue,
    QueryBuildError,
    Registry,
    Role,
    Table,
    TableInfo,
    quote_ident,
)
from pgdorm.runtime._primitives._wire_types import ExecutedStmtInfo

type PgKeyValue = int | str | UUID | date | datetime | Decimal | bytes
type AdvisoryLockKey = int | str | tuple[int, int]
type SettingValue = str | int | float | bool | UUID | Decimal | Enum
type DurationArg = float | Decimal | timedelta
type DeferConstraintTarget = ColBase | tuple[ColBase, ...]
type PasswordProvider = str | Callable[[], str | Awaitable[str]]
type AfterConnectHook = Callable[
    [Any],  # typing-boundary: Connection lives in _exec above _primitives
    Awaitable[None],
]


class _SettingKey(Protocol):
    @property
    def name(self) -> str: ...


class LocalSettings(Protocol):
    def items(self) -> Iterable[tuple[str | _SettingKey, SettingValue]]: ...


MISSING_ARG: object = object()

_ENGINE_VERSION = "0.137.0"
_MIN_POSTGRES_VERSION = 180_000


def engine_version() -> str:
    return _ENGINE_VERSION


def min_postgres_version() -> int:
    return _MIN_POSTGRES_VERSION


def validate_positive_int(value: object, name: str, *, min_val: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < min_val:
        raise ValueError(f"{name} must be >= {min_val}, got {value!r}")
    return value


def validate_duration(
    value: object,
    name: str,
    *,
    allow_zero: bool = False,
) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, timedelta)):
        raise TypeError(f"{name} must be float seconds or timedelta, got {type(value).__name__}")
    secs = value.total_seconds() if isinstance(value, timedelta) else float(value)
    cmp_ok = secs >= 0.0 if allow_zero else secs > 0.0
    if not math.isfinite(secs) or not cmp_ok:
        bound = ">= 0" if allow_zero else "> 0"
        raise ValueError(f"{name} must be a finite duration {bound}, got {value!r}")
    return secs


def duration_to_seconds(value: DurationArg | None) -> float | None:
    if value is None:
        return None
    return value.total_seconds() if isinstance(value, timedelta) else float(value)


def format_timeout_ms(value: DurationArg) -> str:
    """Format a validated duration as a PostgreSQL `'<ms>ms'` GUC string (minimum `1ms`)."""
    secs = value.total_seconds() if isinstance(value, timedelta) else float(value)
    return f"{max(1, math.ceil(secs * 1000.0))}ms"


def _validate_registry_config(
    registry: object,
    verify_schema_on_connect: object,
) -> None:
    if registry is not None and not isinstance(registry, (Registry, FrozenRegistry)):
        raise TypeError(
            f"registry must be a pgd.Registry or FrozenRegistry, got {type(registry).__name__}"
        )
    if not isinstance(verify_schema_on_connect, bool):
        raise TypeError(
            "verify_schema_on_connect must be a bool, "
            f"got {type(verify_schema_on_connect).__name__}"
        )
    if verify_schema_on_connect and registry is None:
        raise ValueError("verify_schema_on_connect=True requires PoolConfig(registry=...)")


@dataclass(frozen=True, kw_only=True, slots=True)
class PoolConfig:
    acquire_timeout: DurationArg | None = 30.0
    max_lifetime: DurationArg | None = None
    idle_timeout: DurationArg | None = None
    statement_timeout: DurationArg | None = None
    lock_timeout: DurationArg | None = None
    idle_in_transaction_session_timeout: DurationArg | None = None
    max_queries: int | None = None
    max_waiting: int | None = None
    prepare_threshold: int = 1
    prepared_statements: bool | None = None
    stmt_cache_capacity: int = 256
    test_before_acquire: bool = False
    application_name: str | None = None
    after_connect: AfterConnectHook | None = None
    password: PasswordProvider | None = None
    registry: Registry | FrozenRegistry | None = None
    verify_schema_on_connect: bool = False

    def __post_init__(self) -> None:
        validate_duration(self.acquire_timeout, "acquire_timeout")
        validate_duration(self.max_lifetime, "max_lifetime")
        validate_duration(self.idle_timeout, "idle_timeout")
        validate_duration(self.statement_timeout, "statement_timeout")
        validate_duration(self.lock_timeout, "lock_timeout")
        validate_duration(
            self.idle_in_transaction_session_timeout, "idle_in_transaction_session_timeout"
        )
        if self.max_queries is not None:
            validate_positive_int(self.max_queries, "max_queries", min_val=1)
        if self.max_waiting is not None:
            validate_positive_int(self.max_waiting, "max_waiting", min_val=0)
        validate_positive_int(self.prepare_threshold, "prepare_threshold", min_val=1)
        cap = validate_positive_int(self.stmt_cache_capacity, "stmt_cache_capacity", min_val=1)
        if cap > 4096:
            raise ValueError(f"stmt_cache_capacity must be <= 4096, got {cap}")
        _validate_registry_config(self.registry, self.verify_schema_on_connect)

    def startup_timeout_pairs(self) -> tuple[tuple[str, str], ...]:
        """Return PostgreSQL `(guc, '<ms>ms')` pairs for configured startup timeouts."""
        return tuple(
            (guc_name, format_timeout_ms(raw))
            for guc_name, raw in (
                ("statement_timeout", self.statement_timeout),
                ("lock_timeout", self.lock_timeout),
                ("idle_in_transaction_session_timeout", self.idle_in_transaction_session_timeout),
            )
            if raw is not None
        )

    def startup_timeout_options(self) -> str | None:
        """Format configured startup timeouts as a PostgreSQL/libpq `options` string."""
        pairs = self.startup_timeout_pairs()
        if not pairs:
            return None
        return " ".join(f"-c {guc}={val}" for guc, val in pairs)


def _resolve_one_defer_target(item: object) -> str:
    if isinstance(item, ColBase):
        cols: tuple[ColBase, ...] = (item,)
    elif isinstance(item, tuple) and item and all(isinstance(c, ColBase) for c in item):
        cols = item
    else:
        raise TypeError(
            f"TxOptions(defer=...) items must be a Table column or tuple of columns, got {item!r}"
        )
    owner = cols[0].owner
    if owner is None or any(c.owner is not owner for c in cols):
        raise QueryBuildError(
            "TxOptions(defer=...): composite foreign key columns must belong to the same table"
        )
    meta = TableInfo.of(owner)
    col_names = tuple(c.name for c in cols)
    fk = next((f for f in meta.resolved_fks if f.columns == col_names), None)
    if fk is None:
        raise QueryBuildError(
            f"TxOptions(defer=...): column(s) {col_names!r} on {owner.__name__} "
            "do not declare a foreign key constraint"
        )
    if not fk.deferrable or fk.name is None:
        raise QueryBuildError(
            f"TxOptions(defer=...): foreign key {fk.name!r} on {owner.__name__} is not "
            "deferrable; declare defer=DeferMode.IMMEDIATE or DeferMode.DEFERRED on pgd.fk()"
        )
    fk_name = fk.name
    return (
        f"{quote_ident(meta.schema)}.{quote_ident(fk_name)}"
        if meta.schema
        else quote_ident(fk_name)
    )


def resolve_deferred_fk_constraints(defer: Sequence[DeferConstraintTarget]) -> tuple[str, ...]:
    """Validate and resolve `TxOptions.defer` FK column targets to qualified PG constraint names."""
    if isinstance(defer, (str, bytes)) or not isinstance(defer, Sequence):
        raise TypeError(
            f"TxOptions(defer=...) expects a sequence of FK columns, got {type(defer).__name__}"
        )
    seen: dict[str, None] = {}
    for item in defer:
        seen.setdefault(_resolve_one_defer_target(item), None)
    return tuple(seen)


@dataclass(frozen=True, kw_only=True, slots=True)
class TxOptions:
    isolation: IsolationLevel | None = None
    read_only: bool | None = None
    deferrable: bool = False
    defer: Sequence[DeferConstraintTarget] = ()
    local_settings: LocalSettings | None = None
    role: Role | None = None
    max_savepoints: int = 64
    statement_timeout: DurationArg | None = None
    lock_timeout: DurationArg | None = None
    idle_in_transaction_session_timeout: DurationArg | None = None
    timeout: DurationArg | None = None

    def __post_init__(self) -> None:
        validate_positive_int(self.max_savepoints, "max_savepoints", min_val=0)
        if self.deferrable and self.isolation is not IsolationLevel.SERIALIZABLE:
            raise ValueError(
                "deferrable=True requires isolation=IsolationLevel.SERIALIZABLE and read_only=True"
            )
        if self.deferrable and self.read_only is False:
            raise ValueError(
                "deferrable=True requires isolation=IsolationLevel.SERIALIZABLE and read_only=True"
            )
        if self.defer:
            resolve_deferred_fk_constraints(self.defer)
            if not isinstance(self.defer, tuple):
                object.__setattr__(self, "defer", tuple(self.defer))
        for field_name, val in (
            ("statement_timeout", self.statement_timeout),
            ("lock_timeout", self.lock_timeout),
            ("idle_in_transaction_session_timeout", self.idle_in_transaction_session_timeout),
            ("timeout", self.timeout),
        ):
            validate_duration(val, field_name)


@dataclass(frozen=True, kw_only=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: DurationArg = 0.05
    max_delay: DurationArg = 1.0

    def __post_init__(self) -> None:
        validate_positive_int(self.max_attempts, "max_attempts", min_val=1)
        validate_duration(self.base_delay, "base_delay", allow_zero=True)
        validate_duration(self.max_delay, "max_delay", allow_zero=True)


@dataclass(frozen=True, kw_only=True, slots=True)
class ExplainOptions:
    analyze: bool = False
    buffers: bool = False
    settings: bool = False
    wal: bool = False
    timing: bool = True
    generic_plan: bool = False
    disable_seqscan: bool = False
    role: Role | None = None
    local_settings: LocalSettings | None = None

    def __post_init__(self) -> None:
        if self.generic_plan and self.analyze:
            raise ValueError("cannot combine generic_plan=True with analyze=True")


@dataclass(frozen=True, kw_only=True, slots=True)
class ExplainPolicy:
    max_total_cost: float | None = None
    forbid_seq_scan: bool = True
    forbid_temp_spill: bool = True
    except_tables: tuple[type[Table], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.forbid_seq_scan, bool):
            raise TypeError(
                f"forbid_seq_scan must be a bool, got {type(self.forbid_seq_scan).__name__}"
            )
        if not isinstance(self.forbid_temp_spill, bool):
            raise TypeError(
                f"forbid_temp_spill must be a bool, got {type(self.forbid_temp_spill).__name__}"
            )
        if self.max_total_cost is not None:
            cost = self.max_total_cost
            if (
                isinstance(cost, bool)
                or not isinstance(cost, (int, float))
                or not math.isfinite(cost)
                or cost < 0.0
            ):
                raise ValueError(f"max_total_cost must be a finite number >= 0, got {cost!r}")


@dataclass(frozen=True, kw_only=True, slots=True)
class WireFlushInfo:
    wave_index: int = 0
    statements: tuple[ExecutedStmtInfo, ...] = ()
    sync_count: int = 1
    wall_us: int = 0
    pool_wait_us: int = 0
    tx_id: int | None = None
    attempt: int | None = None
    error_sqlstate: str | None = None
    error_message: str | None = None


@runtime_checkable
class TelemetryHook(Protocol):
    def on_flush(self, event: WireFlushInfo) -> None: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class PoolStats:
    max_size: int
    connections_open: int
    connections_idle: int
    connections_in_use: int
    connections_opened: int
    connections_closed: int
    queries_executed: int
    rtts_total: int
    prepared_hits: int
    prepared_misses: int
    errors_total: int
    wall_us_total: int

    @property
    def prepared_hit_ratio(self) -> float:
        total = self.prepared_hits + self.prepared_misses
        return 0.0 if total == 0 else self.prepared_hits / total


@dataclass(frozen=True, kw_only=True, slots=True)
class DualPoolStats:
    tx: PoolStats
    direct: PoolStats


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointResult[T: Table]:
    table: type[T]
    rounds: int
    total_updates: int
    row_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    detail: str
    remediation: str | None = None

    def to_dict(self) -> dict[str, JsonValue]:
        base: dict[str, JsonValue] = {
            "name": self.name,
            "status": str(self.status),
            "detail": self.detail,
        }
        return base if self.remediation is None else {**base, "remediation": self.remediation}


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorReport:
    server_version: str
    server_version_num: int
    pool_mode: PoolMode
    tls_active: bool
    channel_binding: bool
    checks: tuple[DoctorCheck, ...]
    recommended_connect_snippet: str

    @property
    def ok(self) -> bool:
        return all(c.status is not CheckStatus.FAIL for c in self.checks)

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "ok": self.ok,
            "server_version": self.server_version,
            "server_version_num": self.server_version_num,
            "pool_mode": str(self.pool_mode),
            "tls_active": self.tls_active,
            "channel_binding": self.channel_binding,
            "checks": [c.to_dict() for c in self.checks],
            "recommended_connect_snippet": self.recommended_connect_snippet,
        }

    def format_text(self) -> str:
        lines = [
            f"pgdorm doctor — PostgreSQL {self.server_version} (mode={self.pool_mode})",
            f"TLS: {'active' if self.tls_active else 'off'} | "
            f"Channel binding: {'active' if self.channel_binding else 'off'}",
            "",
        ]
        for chk in self.checks:
            lines.append(f"  [{str(chk.status).upper()}] {chk.name}: {chk.detail}")
            if chk.remediation:
                lines.append(f"    -> {chk.remediation}")
        lines.extend(
            [
                "",
                "Recommended Pool.connect(...):",
                f"  {self.recommended_connect_snippet}",
            ]
        )
        return "\n".join(lines)
