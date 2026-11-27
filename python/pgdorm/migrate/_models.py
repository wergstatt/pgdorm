import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum, StrEnum
from typing import Any

PG_MAX_IDENT_BYTES = 63

LEDGER_TABLE_NAMES: frozenset[str] = frozenset(
    {
        "pgdorm_migration_mode",
        "pgdorm_migration_status",
        "pgdorm_migration_event_type",
        "pgdorm_migration",
        "pgdorm_migration_step",
        "pgdorm_migration_event",
    }
)


class MigrationModeEnum(IntEnum):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3


class MigrationStatusEnum(IntEnum):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3
    ROLLED_BACK = 4


class MigrationEventTypeEnum(IntEnum):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    ROLLBACK = 5
    BASELINE = 6
    DRIFT = 7


class HazardLevel(StrEnum):
    SAFE = "safe"
    LOCK_SENSITIVE = "lock_sensitive"
    BREAKING = "breaking"
    DESTRUCTIVE = "destructive"


class LockMode(StrEnum):
    NONE = "NONE"
    SHARE_UPDATE_EXCLUSIVE = "SHARE UPDATE EXCLUSIVE"
    SHARE = "SHARE"
    SHARE_ROW_EXCLUSIVE = "SHARE ROW EXCLUSIVE"
    ACCESS_EXCLUSIVE = "ACCESS EXCLUSIVE"


class MigrationError(RuntimeError):
    """Base error for all `pgdorm.migrate` failures."""


class UnsafeMigrationError(MigrationError):
    """Raised when a plan contains destructive or breaking hazards without explicit opt-in."""

    def __init__(self, message: str, *, hazards: tuple[MigrationHazard, ...]) -> None:
        super().__init__(message)
        self.hazards = hazards


class MigrationLockError(MigrationError):
    """Raised when a migration lease is held by another runner or `lock_timeout` expires."""


class DriftError(MigrationError):
    """Raised when live `pg_catalog` state diverges from the last recorded schema snapshot."""

    def __init__(self, message: str, *, report: DriftReport) -> None:
        super().__init__(message)
        self.report = report


class ChecksumMismatchError(MigrationError):
    """Raised when an already-applied versioned `Migration` was modified after deployment."""


class HistoryDivergenceError(MigrationError):
    """Raised when local versioned migrations disagree with applied DB migration history."""


_TYPE_ALIASES: dict[str, str] = {
    "int2": "smallint",
    "smallint": "smallint",
    "int4": "integer",
    "int": "integer",
    "integer": "integer",
    "int8": "bigint",
    "bigint": "bigint",
    "float4": "real",
    "real": "real",
    "float8": "double precision",
    "double precision": "double precision",
    "bool": "boolean",
    "boolean": "boolean",
    "text": "text",
    "bytea": "bytea",
    "uuid": "uuid",
    "json": "json",
    "jsonb": "jsonb",
    "date": "date",
    "timestamptz": "timestamp with time zone",
    "timestamp with time zone": "timestamp with time zone",
    "timestamp": "timestamp without time zone",
    "timestamp without time zone": "timestamp without time zone",
    "int4range": "int4range",
    "int8range": "int8range",
    "numrange": "numrange",
    "daterange": "daterange",
    "tstzrange": "tstzrange",
    "numeric": "numeric",
    "decimal": "numeric",
}

_VARCHAR_RE = re.compile(r"^(?:character varying|varchar)\s*\((\d+)\)$", re.IGNORECASE)
_NUMERIC_RE = re.compile(r"^(?:numeric|decimal)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$", re.IGNORECASE)
_ARRAY_RE = re.compile(r"^(.+)\[\]$")
_CAST_SUFFIX_RE = re.compile(
    r"::(?:text|character varying(?:\(\d+\))?|varchar(?:\(\d+\))?|integer|bigint|smallint"
    r"|numeric(?:\(\d+(?:,\s*\d+)?\))?|double precision|real|boolean|jsonb|json|uuid"
    r"|timestamp with time zone|timestamp without time zone|date|regclass"
    r"|\"?[a-z_][a-z0-9_]*\"?\[\])$",
    re.IGNORECASE,
)


def normalize_pg_type(raw: str) -> str:
    """Normalize PostgreSQL type aliases into the canonical `format_type()` spelling."""
    s = " ".join(raw.strip().lower().split())
    if m := _ARRAY_RE.match(s):
        return f"{normalize_pg_type(m.group(1))}[]"
    if s in _TYPE_ALIASES:
        return _TYPE_ALIASES[s]
    if m := _VARCHAR_RE.match(s):
        return f"character varying({m.group(1)})"
    if m := _NUMERIC_RE.match(s):
        if m.group(2) is not None:
            return f"numeric({m.group(1)},{m.group(2)})"
        return f"numeric({m.group(1)})"
    return s


_SIMPLE_QUOTED_IDENT_RE = re.compile(r'"([a-z_][a-z0-9_]*)"')


def normalize_sql_expr(expr: str | None) -> str | None:
    """Canonicalize PG default/check/index expressions so live introspection matches IR."""
    if expr is None:
        return None
    s = " ".join(expr.strip().split())
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    s = _CAST_SUFFIX_RE.sub("", s).strip()
    while s.startswith("(") and s.endswith(")") and _balanced_outer_parens(s):
        s = s[1:-1].strip()
    s = _SIMPLE_QUOTED_IDENT_RE.sub(r"\1", s)
    low = s.lower()
    if low in ("current_timestamp", "now()"):
        return "now()"
    if low in ("true", "false"):
        return low
    return s


def _balanced_outer_parens(s: str) -> bool:
    depth = 0
    in_single = False
    for i, ch in enumerate(s):
        if ch == "'":
            in_single = not in_single
        elif not in_single:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(s) - 1:
                    return False
    return depth == 0


def clamp_pg_ident(name: str) -> str:
    """Deterministically clamp auto-generated PostgreSQL identifiers to <= 63 UTF-8 bytes."""
    encoded = name.encode("utf-8")
    if len(encoded) <= PG_MAX_IDENT_BYTES:
        return name
    digest = hashlib.sha256(encoded).hexdigest()[:8]
    prefix_bytes = encoded[: PG_MAX_IDENT_BYTES - 9]
    prefix = prefix_bytes.decode("utf-8", errors="ignore").rstrip("_")
    return f"{prefix}_{digest}"


def quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def qualify_table(schema: str | None, table: str) -> str:
    if schema:
        return f"{quote_ident(schema)}.{quote_ident(table)}"
    return quote_ident(table)


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot:
    name: str
    pg_type: str
    nullable: bool = False
    not_null_constraint: str | None = None
    not_null_validated: bool = True
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "pg_type": self.pg_type,
            "nullable": self.nullable,
            "not_null_constraint": self.not_null_constraint,
            "not_null_validated": self.not_null_validated,
            "primary_key": self.primary_key,
            "identity": self.identity,
            "default_sql": self.default_sql,
            "generated_expr": self.generated_expr,
            "generated_stored": self.generated_stored,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ColumnSnapshot:
        return cls(
            name=str(data["name"]),
            pg_type=normalize_pg_type(str(data["pg_type"])),
            nullable=bool(data.get("nullable", False)),
            not_null_constraint=data.get("not_null_constraint"),
            not_null_validated=bool(data.get("not_null_validated", True)),
            primary_key=bool(data.get("primary_key", False)),
            identity=bool(data.get("identity", False)),
            default_sql=data.get("default_sql"),
            generated_expr=data.get("generated_expr"),
            generated_stored=bool(data.get("generated_stored", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot:
    name: str
    columns: tuple[str, ...]
    ref_schema: str | None = None
    ref_table: str
    ref_columns: tuple[str, ...]
    on_delete: str | None = None
    validated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "columns": list(self.columns),
            "ref_schema": self.ref_schema,
            "ref_table": self.ref_table,
            "ref_columns": list(self.ref_columns),
            "on_delete": self.on_delete,
            "validated": self.validated,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FkSnapshot:
        return cls(
            name=str(data["name"]),
            columns=tuple(data["columns"]),
            ref_schema=data.get("ref_schema"),
            ref_table=str(data["ref_table"]),
            ref_columns=tuple(data["ref_columns"]),
            on_delete=data.get("on_delete"),
            validated=bool(data.get("validated", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot:
    name: str
    columns: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "columns": list(self.columns)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UniqueSnapshot:
        return cls(name=str(data["name"]), columns=tuple(data["columns"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot:
    name: str
    expr_sql: str
    validated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "expr_sql": self.expr_sql, "validated": self.validated}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CheckSnapshot:
        return cls(
            name=str(data["name"]),
            expr_sql=str(data["expr_sql"]),
            validated=bool(data.get("validated", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot:
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "columns": list(self.columns),
            "range_column": self.range_column,
            "is_primary_key": self.is_primary_key,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TemporalSnapshot:
        return cls(
            name=str(data["name"]),
            columns=tuple(data["columns"]),
            range_column=str(data["range_column"]),
            is_primary_key=bool(data["is_primary_key"]),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot:
    name: str
    columns: tuple[str, ...]
    unique: bool = False
    where_sql: str | None = None
    valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "columns": list(self.columns),
            "unique": self.unique,
            "where_sql": self.where_sql,
            "valid": self.valid,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IndexSnapshot:
        return cls(
            name=str(data["name"]),
            columns=tuple(data["columns"]),
            unique=bool(data.get("unique", False)),
            where_sql=data.get("where_sql"),
            valid=bool(data.get("valid", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    strategy: str
    columns: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"strategy": self.strategy, "columns": list(self.columns)}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PartitionSnapshot:
        return cls(strategy=str(data["strategy"]).upper(), columns=tuple(data["columns"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot:
    name: str
    columns: tuple[ColumnSnapshot, ...]
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    partition_by: PartitionSnapshot | None = None
    type_seeds: tuple[tuple[str, str], ...] = ()

    def column_map(self) -> dict[str, ColumnSnapshot]:
        return {c.name: c for c in self.columns}

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "columns": [c.to_dict() for c in self.columns],
            "foreign_keys": [f.to_dict() for f in self.foreign_keys],
            "unique_constraints": [u.to_dict() for u in self.unique_constraints],
            "checks": [c.to_dict() for c in self.checks],
            "temporal_constraints": [t.to_dict() for t in self.temporal_constraints],
            "indexes": [i.to_dict() for i in self.indexes],
            "partition_by": self.partition_by.to_dict() if self.partition_by else None,
            "type_seeds": [[k, v] for k, v in self.type_seeds],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TableSnapshot:
        part_raw = data.get("partition_by")
        return cls(
            name=str(data["name"]),
            columns=tuple(ColumnSnapshot.from_dict(c) for c in data.get("columns", ())),
            foreign_keys=tuple(FkSnapshot.from_dict(f) for f in data.get("foreign_keys", ())),
            unique_constraints=tuple(
                UniqueSnapshot.from_dict(u) for u in data.get("unique_constraints", ())
            ),
            checks=tuple(CheckSnapshot.from_dict(c) for c in data.get("checks", ())),
            temporal_constraints=tuple(
                TemporalSnapshot.from_dict(t) for t in data.get("temporal_constraints", ())
            ),
            indexes=tuple(IndexSnapshot.from_dict(i) for i in data.get("indexes", ())),
            partition_by=PartitionSnapshot.from_dict(part_raw) if part_raw else None,
            type_seeds=tuple((str(k), str(v)) for k, v in data.get("type_seeds", ())),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: dict[str, TableSnapshot]

    @property
    def invalid_indexes(self) -> tuple[tuple[str, str], ...]:
        found: list[tuple[str, str]] = []
        for tname in sorted(self.tables):
            for idx in self.tables[tname].indexes:
                if not idx.valid:
                    found.append((tname, idx.name))
        return tuple(found)

    @property
    def unvalidated_constraints(self) -> tuple[tuple[str, str], ...]:
        found: list[tuple[str, str]] = []
        for tname in sorted(self.tables):
            tbl = self.tables[tname]
            for col in tbl.columns:
                if not col.not_null_validated and col.not_null_constraint:
                    found.append((tname, col.not_null_constraint))
            for fk in tbl.foreign_keys:
                if not fk.validated:
                    found.append((tname, fk.name))
            for chk in tbl.checks:
                if not chk.validated:
                    found.append((tname, chk.name))
        return tuple(found)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "tables": {k: self.tables[k].to_dict() for k in sorted(self.tables)},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SchemaSnapshot:
        raw_tables = data.get("tables", {})
        return cls(
            schema=str(data.get("schema", "public")),
            tables={k: TableSnapshot.from_dict(v) for k, v in sorted(raw_tables.items())},
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    level: HazardLevel
    code: str
    table: str | None = None
    message: str
    suggestion: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
    sql: str | None = None
    description: str
    op_kind: str
    target_table: str | None = None
    transactional: bool = True
    separate_tx: bool = False
    lock_mode: LockMode = LockMode.NONE
    hazard_level: HazardLevel = HazardLevel.SAFE
    retry_on_lock_timeout: bool = False
    python_fn_name: str | None = None
    python_fn: Any = None


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    name: str
    ops: tuple[Any, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: str
    target_snapshot: SchemaSnapshot | None = None

    @property
    def is_empty(self) -> bool:
        return not self.steps

    @property
    def has_destructive(self) -> bool:
        return any(h.level is HazardLevel.DESTRUCTIVE for h in self.hazards)

    @property
    def has_breaking(self) -> bool:
        return any(h.level is HazardLevel.BREAKING for h in self.hazards)


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftItem:
    kind: str
    table: str
    detail: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    schema: str
    items: tuple[DriftItem, ...]
    invalid_indexes: tuple[tuple[str, str], ...] = ()
    unvalidated_constraints: tuple[tuple[str, str], ...] = ()

    @property
    def in_sync(self) -> bool:
        return not self.items and not self.invalid_indexes and not self.unvalidated_constraints


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationSummary:
    migration_id: int
    target_schema: str
    version: str
    parent_version: str | None
    name: str
    mode: MigrationModeEnum
    status: MigrationStatusEnum
    checksum: str
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    error_detail: str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class StepSummary:
    migration_step_id: int
    migration_id: int
    step_index: int
    op_kind: str
    target_table: str | None
    sql_text: str | None
    lock_mode: str
    hazard_level: str
    transactional: bool
    status: MigrationStatusEnum
    duration_ms: int | None
    error_detail: str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class EventSummary:
    migration_event_id: int
    migration_id: int
    event_type: MigrationEventTypeEnum
    step_index: int | None
    duration_ms: int | None
    detail: str | None
    created_at: datetime
