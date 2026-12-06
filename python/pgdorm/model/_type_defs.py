from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from typing import Any, Protocol, TypeForm, runtime_checkable
from uuid import UUID

type JsonScalar = bool | int | float | str | None
type JsonValue = JsonScalar | Sequence[JsonValue] | Mapping[str, JsonValue]
type JsonObject = dict[str, JsonValue]

type TypeFormLike = TypeForm[Any]  # typing-boundary: PEP 747 TypeForm accepts any annotation


class _RangeLike(Protocol):
    @property
    def lower(self) -> int | date | datetime | None: ...
    @property
    def upper(self) -> int | date | datetime | None: ...
    @property
    def lower_inc(self) -> bool: ...
    @property
    def upper_inc(self) -> bool: ...
    @property
    def empty(self) -> bool: ...


@runtime_checkable
class _ModelDumpable(Protocol):
    def model_dump(self, *, mode: str = ...) -> JsonValue: ...


class _DataclassFieldProto(Protocol):
    @property
    def name(self) -> str: ...


class _DataclassLike(Protocol):
    @property
    def __dataclass_fields__(self) -> Mapping[str, _DataclassFieldProto]: ...


# fmt: off
type PgScalar = (
    bool | int | float | str | bytes | bytearray | UUID | date | time | datetime | timedelta
    | Decimal | IPv4Address | IPv6Address | IPv4Interface | IPv6Interface | Enum
    | _RangeLike | _ModelDumpable | _DataclassLike | None
)
# fmt: on
type PgValue = PgScalar | Sequence[PgValue] | Mapping[str, PgValue]


class UnsetType:
    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET = UnsetType()


class TableRef(Protocol):
    @property
    def __name__(self) -> str: ...
    @property
    def __pg_table__(self) -> str: ...
    @property
    def __pg_schema__(self) -> str | None: ...


class PgdormError(Exception):
    pass


class SchemaLintError(PgdormError, ValueError):
    pass


class QueryBuildError(PgdormError, ValueError):
    pass


class NoResultError(PgdormError, LookupError):
    """Raised by `.one()` when a query returns zero rows."""


class MultipleResultsError(PgdormError, LookupError):
    """Raised by `.one()` or `.one_or_none()` when a query returns more than one row."""


class OptimisticLockError(PgdormError, RuntimeError):
    """Raised when an `xmin`-versioned update detects a concurrent modification (E9)."""


def is_plain_int(value: PgValue) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
