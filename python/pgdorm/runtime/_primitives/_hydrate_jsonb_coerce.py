"""Slot descriptor lookup and column OID drift checks shared across row hydrators."""

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from pgdorm.model import ColBase, TableInfo
from pgdorm.runtime._primitives._codecs_oids import (
    OID_TIMESTAMP,
    OID_TIMESTAMPTZ,
    oid_for_pg_type_name,
    oids_compatible,
)

_TYPE_TABLE_INT_OIDS = (0, 20, 21, 23)


@runtime_checkable
class HasTypeDecorator(Protocol):
    type_decorator: object


@runtime_checkable
class HasProcessResult(Protocol):
    def process_result_value(self, value: object) -> object: ...


@runtime_checkable
class HasEnumType(Protocol):
    enum_type: type[object] | None


@runtime_checkable
class HasSlotName(Protocol):
    _slot_name: str | None


@runtime_checkable
class _HasPgType(Protocol):
    pg_type: object


@runtime_checkable
class _HasDescriptorGet(Protocol):
    def __get__(self, instance: object, owner: type[object] | None = None) -> object: ...


@runtime_checkable
class _HasDescriptorSet(Protocol):
    def __set__(self, instance: object, value: object) -> None: ...


def find_slot_getter(cls: type[object], name: str) -> Callable[[object], object] | None:
    """Return the bound `__get__` method of a class/slot descriptor on `cls.__mro__`, or None."""
    for base in cls.__mro__:
        desc = vars(base).get(name)
        if isinstance(desc, _HasDescriptorGet):
            return desc.__get__
    return None


def find_slot_setter(cls: type[object], name: str) -> Callable[[object, object], None] | None:
    """Return the bound `__set__` method of a class/slot descriptor on `cls.__mro__`, or None."""
    for base in cls.__mro__:
        desc = vars(base).get(name)
        if isinstance(desc, _HasDescriptorSet):
            return desc.__set__
    return None


def require_slot_setter(cls: type[object], name: str) -> Callable[[object, object], None]:
    """Return the bound `__set__` method of a required slot descriptor on `cls.__mro__`."""
    setter = find_slot_setter(cls, name)
    assert setter is not None, f"{cls.__name__} missing slot descriptor {name!r}"
    return setter


def _timestamp_drift_hint(expected_oid: int, live_oid: int) -> str:
    if expected_oid == OID_TIMESTAMPTZ and live_oid == OID_TIMESTAMP:
        return "; use Col[pgd.types.Timestamp] for timestamp without time zone columns"
    if expected_oid == OID_TIMESTAMP and live_oid == OID_TIMESTAMPTZ:
        return "; use Col[datetime] instead of pgd.types.Timestamp for timestamptz columns"
    return ""


def check_column_oid_drift(
    owner_cls: type[object], col_name: str, col_obj: object, live_oid: int
) -> None:
    """Raise ValueError when a live wire OID drifts from the column's declared PG type."""
    if col_obj is None:
        return
    if isinstance(col_obj, HasTypeDecorator) and col_obj.type_decorator is not None:
        return
    pg_type = col_obj.pg_type if isinstance(col_obj, _HasPgType) else None
    if not isinstance(pg_type, str) or not pg_type:
        return
    expected_oid = oid_for_pg_type_name(pg_type)
    if not oids_compatible(expected_oid, live_oid):
        hint = _timestamp_drift_hint(expected_oid, live_oid)
        raise ValueError(
            f'Schema drift hydrating column "{col_name}" on {owner_cls.__name__}: '
            f"expected {pg_type} (OID {expected_oid}), got OID {live_oid}{hint}"
        )


def lookup_table_col(info: TableInfo, name: str) -> ColBase[object] | None:
    """Return column descriptor `name` on `info` or any of its STI variants."""
    if (col := info.columns.get(name)) is not None:
        return col
    return next(
        (c for v in info.variants.values() if (c := TableInfo.of(v).columns.get(name)) is not None),
        None,
    )


def check_table_column_oid_drift(cls: type[object], col_name: str, live_oid: int) -> None:
    """Raise ValueError when a live PG column OID drifts from `cls`'s declared schema."""
    info = TableInfo.of(cls)
    if info.is_type_table:
        if col_name in info.pk_order and live_oid not in _TYPE_TABLE_INT_OIDS:
            raise ValueError(
                f"Schema drift hydrating TypeTable {cls.__name__}: "
                f"expected integer OID, got OID {live_oid}"
            )
        return
    check_column_oid_drift(cls, col_name, lookup_table_col(info, col_name), live_oid)
