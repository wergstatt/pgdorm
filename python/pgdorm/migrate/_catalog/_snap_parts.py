"""Immutable leaf snapshot dataclasses for columns, constraints, indexes, policies, and RBAC."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pgdorm.migrate._catalog._norm_types import (
    normalize_collation,
    normalize_on_delete,
    normalize_pg_type,
)
from pgdorm.migrate.enums import IndexMethod
from pgdorm.model import JsonValue

_BUILTIN_INDEX_METHODS: dict[str, IndexMethod] = {m.value: m for m in IndexMethod}


@runtime_checkable
class _HasToDict(Protocol):
    def to_dict(self) -> dict[str, JsonValue]: ...


def require_key(data: Mapping[str, JsonValue], key: str) -> JsonValue:
    """Return `data[key]`, raising `KeyError(key)` if absent."""
    if key not in data:
        raise KeyError(key)
    return data[key]


def opt_str(val: object) -> str | None:
    """Return `None` if `val is None`, else `str(val)`."""
    return None if val is None else str(val)


def to_json_value(val: object) -> JsonValue:
    """Convert snapshot values to plain JSON-serializable Python types."""
    if val is None or isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, StrEnum):
        return str(val.value)
    if isinstance(val, str):
        return val
    if isinstance(val, (tuple, list)):
        return [to_json_value(item) for item in val]
    if isinstance(val, Mapping):
        return {str(k): to_json_value(v) for k, v in val.items()}
    if isinstance(val, _HasToDict):
        return val.to_dict()
    raise TypeError(f"Unsupported value in migration JSON data: {type(val).__name__}")


def expect_str_seq(val: object, field_name: str) -> tuple[str, ...]:
    if isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        raise TypeError(f"Expected sequence of strings for '{field_name}'")
    if not all(isinstance(item, str) for item in val):
        raise TypeError(f"Expected sequence of strings for '{field_name}'")
    return tuple(str(item) for item in val)


def expect_mapping_seq(val: object, field_name: str) -> tuple[Mapping[str, JsonValue], ...]:
    if isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        raise TypeError(f"Expected sequence for '{field_name}'")
    out: list[Mapping[str, JsonValue]] = []
    for item in val:
        if not isinstance(item, Mapping):
            raise TypeError(f"Expected mapping for '{field_name}'")
        out.append(item)
    return tuple(out)


def expect_str_pairs(val: object, field_name: str) -> tuple[tuple[str, str], ...]:
    if isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        raise TypeError(f"Expected sequence for '{field_name}'")
    out: list[tuple[str, str]] = []
    for pair in val:
        if isinstance(pair, (str, bytes)) or not isinstance(pair, Sequence) or len(pair) != 2:
            raise TypeError(f"Expected 2-item pair in '{field_name}'")
        out.append((str(pair[0]), str(pair[1])))
    return tuple(out)


def coerce_index_using(raw: object) -> IndexMethod | str:
    if isinstance(raw, IndexMethod):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise TypeError("using must be an IndexMethod or non-empty str")
    low = raw.strip().lower()
    return _BUILTIN_INDEX_METHODS.get(low, low)


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot:
    """Normalized snapshot of a PostgreSQL table column."""

    name: str
    pg_type: str
    nullable: bool = False
    primary_key: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    not_null_constraint: str | None = None
    not_null_validated: bool = True
    server_managed: bool = False
    collation: str | None = None
    comment: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "pg_type", normalize_pg_type(self.pg_type))
        if self.collation is not None:
            object.__setattr__(self, "collation", normalize_collation(self.collation))

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("pg_type", to_json_value(self.pg_type)),
            ("nullable", to_json_value(self.nullable)),
            ("primary_key", to_json_value(self.primary_key)),
            ("identity", to_json_value(self.identity)),
            ("default_sql", to_json_value(self.default_sql)),
            ("generated_expr", to_json_value(self.generated_expr)),
            ("generated_stored", to_json_value(self.generated_stored)),
        ]
        if self.not_null_constraint is not None:
            entries.append(("not_null_constraint", to_json_value(self.not_null_constraint)))
        if not self.not_null_validated:
            entries.append(("not_null_validated", False))
        if self.server_managed:
            entries.append(("server_managed", True))
        if self.collation is not None:
            entries.append(("collation", to_json_value(self.collation)))
        if self.comment is not None:
            entries.append(("comment", to_json_value(self.comment)))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ColumnSnapshot:
        return cls(
            name=str(require_key(data, "name")),
            pg_type=str(require_key(data, "pg_type")),
            nullable=bool(data.get("nullable", False)),
            primary_key=bool(data.get("primary_key", False)),
            identity=bool(data.get("identity", False)),
            default_sql=opt_str(data.get("default_sql")),
            generated_expr=opt_str(data.get("generated_expr")),
            generated_stored=bool(data.get("generated_stored", False)),
            not_null_constraint=opt_str(data.get("not_null_constraint")),
            not_null_validated=bool(data.get("not_null_validated", True)),
            server_managed=bool(data.get("server_managed", False)),
            collation=opt_str(data.get("collation")),
            comment=opt_str(data.get("comment")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot:
    """Normalized snapshot of a PostgreSQL foreign key constraint."""

    name: str
    columns: tuple[str, ...]
    ref_table: str
    ref_columns: tuple[str, ...]
    ref_schema: str | None = None
    on_delete: str | None = None
    validated: bool = True
    enforced: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    period: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))
        object.__setattr__(self, "ref_columns", tuple(self.ref_columns))
        object.__setattr__(self, "on_delete", normalize_on_delete(self.on_delete))

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("columns", to_json_value(self.columns)),
            ("ref_schema", to_json_value(self.ref_schema)),
            ("ref_table", to_json_value(self.ref_table)),
            ("ref_columns", to_json_value(self.ref_columns)),
            ("on_delete", to_json_value(self.on_delete)),
            ("validated", to_json_value(self.validated)),
        ]
        if not self.enforced:
            entries.append(("enforced", False))
        if self.deferrable:
            entries.append(("deferrable", True))
        if self.initially_deferred:
            entries.append(("initially_deferred", True))
        if self.period:
            entries.append(("period", True))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> FkSnapshot:
        return cls(
            name=str(require_key(data, "name")),
            columns=expect_str_seq(require_key(data, "columns"), "columns"),
            ref_schema=opt_str(data.get("ref_schema")),
            ref_table=str(require_key(data, "ref_table")),
            ref_columns=expect_str_seq(require_key(data, "ref_columns"), "ref_columns"),
            on_delete=opt_str(data.get("on_delete")),
            validated=bool(data.get("validated", True)),
            enforced=bool(data.get("enforced", True)),
            deferrable=bool(data.get("deferrable", False)),
            initially_deferred=bool(data.get("initially_deferred", False)),
            period=bool(data.get("period", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot:
    """Normalized snapshot of a PostgreSQL UNIQUE constraint."""

    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("columns", to_json_value(self.columns)),
        ]
        if self.nulls_not_distinct:
            entries.append(("nulls_not_distinct", True))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> UniqueSnapshot:
        return cls(
            name=str(require_key(data, "name")),
            columns=expect_str_seq(require_key(data, "columns"), "columns"),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot:
    """Normalized snapshot of a PostgreSQL CHECK constraint."""

    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = True

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("expr_sql", to_json_value(self.expr_sql)),
            ("validated", to_json_value(self.validated)),
        ]
        if not self.enforced:
            entries.append(("enforced", False))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CheckSnapshot:
        return cls(
            name=str(require_key(data, "name")),
            expr_sql=str(require_key(data, "expr_sql")),
            validated=bool(data.get("validated", True)),
            enforced=bool(data.get("enforced", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot:
    """Normalized snapshot of a PostgreSQL 18+ WITHOUT OVERLAPS temporal constraint."""

    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": to_json_value(self.name),
            "columns": to_json_value(self.columns),
            "range_column": to_json_value(self.range_column),
            "is_primary_key": to_json_value(self.is_primary_key),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TemporalSnapshot:
        return cls(
            name=str(require_key(data, "name")),
            columns=expect_str_seq(require_key(data, "columns"), "columns"),
            range_column=str(require_key(data, "range_column")),
            is_primary_key=bool(data.get("is_primary_key", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludeSnapshot:
    """Normalized snapshot of a PostgreSQL EXCLUDE constraint."""

    name: str
    using: IndexMethod | str = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...] = ()
    where_sql: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "using", coerce_index_using(self.using))
        object.__setattr__(self, "elements", tuple((str(c), str(op)) for c, op in self.elements))

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("using", to_json_value(self.using)),
            ("elements", [[c, op] for c, op in self.elements]),
        ]
        if self.where_sql is not None:
            entries.append(("where_sql", to_json_value(self.where_sql)))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ExcludeSnapshot:
        return cls(
            name=str(require_key(data, "name")),
            using=coerce_index_using(data.get("using", IndexMethod.GIST)),
            elements=expect_str_pairs(data.get("elements", ()), "elements"),
            where_sql=opt_str(data.get("where_sql")),
        )
