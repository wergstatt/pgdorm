"""Strict JSON deserialization and pre-state lookup helpers for `MigrationOp`."""

from collections.abc import Mapping, Sequence
from enum import StrEnum

from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    IrreversibleMigrationError,
    MigrationError,
    SchemaSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._plan._op_base import resolve_table_key
from pgdorm.model import JsonValue


def req_str(data: Mapping[str, JsonValue], key: str) -> str:
    val = data.get(key)
    if not isinstance(val, str):
        raise MigrationError(f"Expected string for {key!r}, got {type(val).__name__}")
    return val


def opt_str(data: Mapping[str, JsonValue], key: str, *, default: str | None = None) -> str | None:
    if key not in data or data[key] is None:
        return default
    val = data[key]
    if not isinstance(val, str):
        raise MigrationError(f"Expected string or null for {key!r}, got {type(val).__name__}")
    return val


def req_str_default(data: Mapping[str, JsonValue], key: str, *, default: str) -> str:
    if key not in data or data[key] is None:
        return default
    return req_str(data, key)


def req_bool(data: Mapping[str, JsonValue], key: str, *, default: bool | None = None) -> bool:
    if key not in data:
        if default is not None:
            return default
        raise MigrationError(f"Missing required boolean field {key!r}")
    val = data[key]
    if not isinstance(val, bool):
        raise MigrationError(f"Expected boolean for {key!r}, got {type(val).__name__}")
    return val


def opt_bool(data: Mapping[str, JsonValue], key: str) -> bool | None:
    if key not in data or data[key] is None:
        return None
    val = data[key]
    if not isinstance(val, bool):
        raise MigrationError(f"Expected boolean or null for {key!r}, got {type(val).__name__}")
    return val


def req_int(data: Mapping[str, JsonValue], key: str) -> int:
    val = data.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise MigrationError(f"Expected integer for {key!r}, got {type(val).__name__}")
    return val


def opt_int(data: Mapping[str, JsonValue], key: str) -> int | None:
    if key not in data or data[key] is None:
        return None
    return req_int(data, key)


def req_mapping(data: Mapping[str, JsonValue], key: str) -> Mapping[str, JsonValue]:
    val = data.get(key)
    if not isinstance(val, Mapping):
        raise MigrationError(f"Expected object for {key!r}, got {type(val).__name__}")
    return val


def opt_mapping(data: Mapping[str, JsonValue], key: str) -> Mapping[str, JsonValue] | None:
    if key not in data or data[key] is None:
        return None
    return req_mapping(data, key)


def req_str_tuple(
    data: Mapping[str, JsonValue], key: str, *, default: tuple[str, ...] | None = None
) -> tuple[str, ...]:
    if key not in data:
        if default is not None:
            return default
        raise MigrationError(f"Missing required list field {key!r}")
    val = data[key]
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise MigrationError(f"Expected list of strings for {key!r}, got {type(val).__name__}")
    out: list[str] = []
    for item in val:
        if not isinstance(item, str):
            raise MigrationError(f"Expected string item in {key!r}, got {type(item).__name__}")
        out.append(item)
    return tuple(out)


def req_str_pairs(data: Mapping[str, JsonValue], key: str) -> tuple[tuple[str, str], ...]:
    val = data.get(key)
    if not isinstance(val, Sequence) or isinstance(val, (str, bytes)):
        raise MigrationError(f"Expected list of [k, v] pairs for {key!r}, got {type(val).__name__}")
    out: list[tuple[str, str]] = []
    for item in val:
        if (
            not isinstance(item, Sequence)
            or isinstance(item, (str, bytes))
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], str)
        ):
            raise MigrationError(f"Expected 2-string pair in {key!r}, got {item!r}")
        out.append((item[0], item[1]))
    return tuple(out)


def req_enum[E: StrEnum](
    data: Mapping[str, JsonValue], key: str, enum_cls: type[E], *, default: E | None = None
) -> E:
    if key not in data or data[key] is None:
        if default is not None:
            return default
        raise MigrationError(f"Missing required enum field {key!r}")
    raw = req_str(data, key)
    try:
        return enum_cls(raw)
    except ValueError as exc:
        raise MigrationError(f"Invalid {enum_cls.__name__} value for {key!r}: {raw!r}") from exc


def lookup_before_table(
    before: SchemaSnapshot, table: str, *, schema: str | None = None
) -> TableSnapshot | None:
    return before.tables.get(resolve_table_key(before, table, schema))


def require_before_table(
    before: SchemaSnapshot, table: str, op_kind: str, *, schema: str | None = None
) -> TableSnapshot:
    tbl = lookup_before_table(before, table, schema=schema)
    if tbl is None:
        raise IrreversibleMigrationError(
            f"Cannot reverse {op_kind!r}: table {table!r} is missing from before snapshot."
        )
    return tbl


def require_before_column(
    before: SchemaSnapshot, table: str, column: str, op_kind: str
) -> tuple[TableSnapshot, ColumnSnapshot]:
    tbl = require_before_table(before, table, op_kind)
    col = tbl.column_map().get(column)
    if col is None:
        raise IrreversibleMigrationError(
            f"Cannot reverse {op_kind!r}: column {table}.{column} is missing from before snapshot."
        )
    return tbl, col
