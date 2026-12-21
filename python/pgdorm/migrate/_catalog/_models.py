"""Catalog snapshot models, migration enums/errors, JSON serde, and DDL spec dataclasses."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import MISSING, Field, dataclass, fields, is_dataclass
from enum import IntEnum, StrEnum
from functools import cache
from typing import ClassVar, Protocol, Self, get_type_hints

from pgdorm.enums import PolicyCmd
from pgdorm.migrate.enums import CollationProvider
from pgdorm.model import PgdormError

type JsonScalar = bool | int | float | str | None
type JsonData = JsonScalar | Sequence[JsonData] | Mapping[str, JsonData]
type JsonDict = dict[str, JsonData]

PGDORM_SCHEMA = "_pgdorm"
PG_MAX_IDENT_BYTES = 63

# fmt: off
_SPARSE_DEFAULTS = frozenset({
    "column_orders", "deferrable", "initially_deferred", "period",
    "server_managed", "nulls_not_distinct", "comment", "collation", "unlogged",
    "opclasses", "include", "exprs", "storage_params", "excludes",
    "preserved_constraints", "rls_enabled", "rls_forced", "policies",
})
# fmt: on


class _DataclassProto(Protocol):
    __dataclass_fields__: ClassVar[dict[str, Field[object]]]


class _FromDictProto[T](Protocol):
    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> T: ...


# typing-boundary: stdlib dataclasses.is_dataclass/fields accepts arbitrary dataclass instances
def to_json_data(obj: object) -> JsonData:
    if is_dataclass(obj) and not isinstance(obj, type):
        return dataclass_to_json_dict(obj)
    if isinstance(obj, Mapping):
        return {str(k): to_json_data(v) for k, v in sorted(obj.items())}
    if isinstance(obj, (tuple, list)):
        return [to_json_data(item) for item in obj]
    if isinstance(obj, StrEnum):
        return obj.value
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    raise TypeError(f"Unsupported value in migration JSON data: {type(obj).__name__}")


def dataclass_to_json_dict(obj: _DataclassProto) -> JsonDict:
    return {
        f.name: to_json_data(getattr(obj, f.name))
        for f in fields(obj)
        if not (f.name in _SPARSE_DEFAULTS and not getattr(obj, f.name))
        and not (f.name == "using" and f.default == "btree" and getattr(obj, f.name) == "btree")
        and not (f.name == "enforced" and f.default is True and getattr(obj, f.name) is True)
    }


def _opt_str(val: JsonData) -> str | None:
    return None if val is None else str(val)


def _req(data: Mapping[str, JsonData], key: str) -> JsonData:
    return data[key]


def _as_seq(val: JsonData, field_name: str) -> Sequence[JsonData]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
        return val
    raise TypeError(f"Expected sequence for {field_name!r}, got {type(val).__name__}")


def _str_tuple(val: JsonData) -> tuple[str, ...]:
    if isinstance(val, Sequence) and not isinstance(val, (str, bytes)):
        return tuple(str(x) for x in val)
    raise TypeError(f"Expected sequence of strings, got {type(val).__name__}")


def _as_mapping(val: JsonData, field_name: str) -> Mapping[str, JsonData]:
    if isinstance(val, Mapping):
        return val
    raise TypeError(f"Expected mapping for {field_name!r}, got {type(val).__name__}")


def _as_mapping_seq(val: JsonData, field_name: str) -> tuple[Mapping[str, JsonData], ...]:
    return tuple(_as_mapping(item, field_name) for item in _as_seq(val, field_name))


def _from_seq[T](
    data: Mapping[str, JsonData], key: str, cls: type[_FromDictProto[T]]
) -> tuple[T, ...]:
    return tuple(cls.from_dict(d) for d in _as_mapping_seq(data.get(key, ()), key))


def _as_str_pairs(val: JsonData, field_name: str) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    for item in _as_seq(val, field_name):
        seq = _as_seq(item, field_name)
        if len(seq) != 2:
            raise TypeError(f"Expected 2-item pair in {field_name!r}, got {item!r}")
        pairs.append((str(seq[0]), str(seq[1])))
    return tuple(pairs)


class MigrationModeEnum(IntEnum):
    SYNC = 1
    VERSIONED = 2
    BASELINE = 3


class MigrationStatusEnum(IntEnum):
    RUNNING = 1
    APPLIED = 2
    FAILED = 3


class MigrationEventTypeEnum(IntEnum):
    START = 1
    STEP_OK = 2
    STEP_FAIL = 3
    COMPLETE = 4
    BASELINE = 5
    DRIFT = 6
    STEP_SKIP = 7


class HazardLevel(IntEnum):
    SAFE = 1
    LOCK_SENSITIVE = 2
    BREAKING = 3
    DESTRUCTIVE = 4

    @property
    def label(self) -> str:
        return self.name.lower()


class LockMode(IntEnum):
    NONE = 1
    SHARE_UPDATE_EXCLUSIVE = 2
    SHARE = 3
    SHARE_ROW_EXCLUSIVE = 4
    ACCESS_EXCLUSIVE = 5

    @property
    def label(self) -> str:
        return self.name.replace("_", " ")


@dataclass(frozen=True, kw_only=True, slots=True)
class LockPolicy:
    """Lock timeout, retry, and lease settings for online migration execution."""

    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2
    lease_seconds: int = 300


class MigrationError(PgdormError, RuntimeError):
    pass


class MigrationLockError(MigrationError):
    pass


class ChecksumMismatchError(MigrationError):
    pass


class HistoryDivergenceError(MigrationError):
    pass


type _SnapDecoder = Callable[[Mapping[str, JsonData]], object]


def _snap_field_decoder(name: str, ann: object, default: object) -> _SnapDecoder:
    if ann is str:
        return lambda d: str(d[name])
    if ann == str | None:
        return lambda d: _opt_str(d.get(name))
    if ann is bool:
        return (
            (lambda d: bool(d.get(name, default)))
            if default is not MISSING
            else (lambda d: bool(d[name]))
        )
    if ann == tuple[str, ...]:
        return (
            (lambda d: _str_tuple(d.get(name, ())))
            if default is not MISSING
            else (lambda d: _str_tuple(d[name]))
        )
    raise TypeError(f"Unsupported snapshot field {name!r}: {ann!r}")  # pragma: no cover


@cache
def _snap_decoders(cls: type[object]) -> tuple[tuple[str, _SnapDecoder], ...]:
    hints = get_type_hints(cls)
    return tuple(
        (f.name, _snap_field_decoder(f.name, hints[f.name], f.default))
        for f in fields(cls)  # ty: ignore[invalid-argument-type]
    )


class _ToDictMixin:
    __slots__ = ()

    def to_dict(self: _DataclassProto) -> JsonDict:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> Self:
        return cls(**{name: dec(data) for name, dec in _snap_decoders(cls)})


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlColSpec:
    name: str
    pg_type: str
    nullable: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False
    collation: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlCheckSpec:
    name: str
    expr_sql: str
    enforced: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class CreatePolicyDdlSpec:
    schema: str
    table: str
    name: str
    using_sql: str | None = None
    with_check_sql: str | None = None
    cmd: PolicyCmd = PolicyCmd.ALL
    permissive: bool = True
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateCollationDdlSpec:
    schema: str
    name: str
    provider: CollationProvider
    locale: str
    deterministic: bool = True
    if_not_exists: bool = True
