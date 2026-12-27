"""Immutable snapshot dataclasses for indexes, partitions, and RLS policies."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog._snap_parts import (
    coerce_index_using,
    expect_str_pairs,
    expect_str_seq,
    opt_str,
    require_key,
    to_json_value,
)
from pgdorm.migrate.enums import IndexMethod, IndexOrder, PartitionStrategy, PolicyCmd
from pgdorm.model import JsonValue

_ORDER_PARSE_MAP: dict[str, IndexOrder] = {
    "": IndexOrder.ASC,
    "ASC": IndexOrder.ASC,
    "DESC": IndexOrder.DESC,
    "ASC NULLS FIRST": IndexOrder.ASC_NULLS_FIRST,
    "DESC NULLS LAST": IndexOrder.DESC_NULLS_LAST,
}


def _coerce_index_order(raw: object) -> IndexOrder:
    if isinstance(raw, IndexOrder):
        return raw
    norm = " ".join(str(raw).strip().upper().split())
    if norm in _ORDER_PARSE_MAP:
        return _ORDER_PARSE_MAP[norm]
    raise ValueError(f"Invalid IndexOrder value: {raw!r}")


def _expect_seq(val: object, field_name: str) -> Sequence[object]:
    if isinstance(val, (str, bytes)) or not isinstance(val, Sequence):
        raise TypeError(f"Expected sequence for '{field_name}'")
    return val


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot:
    """Normalized snapshot of a PostgreSQL index."""

    name: str
    columns: tuple[str, ...]
    unique: bool = False
    using: IndexMethod | str = IndexMethod.BTREE
    where_sql: str | None = None
    valid: bool = True
    nulls_not_distinct: bool = False
    column_orders: tuple[IndexOrder, ...] = ()
    opclasses: tuple[str | None, ...] = ()
    exprs: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "columns", tuple(self.columns))
        object.__setattr__(self, "using", coerce_index_using(self.using))
        for item in self.column_orders:
            if not isinstance(item, IndexOrder):
                msg = f"column_orders entries must be IndexOrder, got {type(item).__name__}"
                raise TypeError(msg)
        object.__setattr__(self, "column_orders", tuple(self.column_orders))
        object.__setattr__(self, "opclasses", tuple(self.opclasses))
        object.__setattr__(self, "exprs", tuple(self.exprs))
        object.__setattr__(self, "include", tuple(self.include))
        object.__setattr__(
            self,
            "storage_params",
            tuple((str(k), str(v)) for k, v in self.storage_params),
        )

    def to_dict(self) -> dict[str, JsonValue]:
        entries: list[tuple[str, JsonValue]] = [
            ("name", to_json_value(self.name)),
            ("columns", to_json_value(self.columns)),
            ("unique", to_json_value(self.unique)),
            ("using", to_json_value(self.using)),
            ("where_sql", to_json_value(self.where_sql)),
            ("valid", to_json_value(self.valid)),
        ]
        if self.nulls_not_distinct:
            entries.append(("nulls_not_distinct", True))
        if self.column_orders:
            entries.append(("column_orders", [o.value for o in self.column_orders]))
        if self.opclasses:
            entries.append(("opclasses", list(self.opclasses)))
        if self.exprs:
            entries.append(("exprs", list(self.exprs)))
        if self.include:
            entries.append(("include", list(self.include)))
        if self.storage_params:
            entries.append(("storage_params", [[k, v] for k, v in self.storage_params]))
        return dict(entries)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> IndexSnapshot:
        raw_orders = _expect_seq(data.get("column_orders", ()), "column_orders")
        orders = tuple(_coerce_index_order(o) for o in raw_orders)
        raw_opclasses = _expect_seq(data.get("opclasses", ()), "opclasses")
        opclasses = tuple(opt_str(x) for x in raw_opclasses)
        raw_exprs = _expect_seq(data.get("exprs", ()), "exprs")
        exprs = tuple(opt_str(x) for x in raw_exprs)
        raw_inc = data.get("include", ())
        include = expect_str_seq(raw_inc, "include") if raw_inc else ()
        raw_sp = data.get("storage_params", ())
        storage_params = expect_str_pairs(raw_sp, "storage_params") if raw_sp else ()
        return cls(
            name=str(require_key(data, "name")),
            columns=expect_str_seq(require_key(data, "columns"), "columns"),
            unique=bool(data.get("unique", False)),
            using=coerce_index_using(data.get("using", IndexMethod.BTREE)),
            where_sql=opt_str(data.get("where_sql")),
            valid=bool(data.get("valid", True)),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
            column_orders=orders,
            opclasses=opclasses,
            exprs=exprs,
            include=include,
            storage_params=storage_params,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    """Normalized snapshot of a partitioned table's strategy and key columns."""

    strategy: PartitionStrategy
    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.strategy, PartitionStrategy):
            msg = f"strategy must be a PartitionStrategy, got {type(self.strategy).__name__}"
            raise TypeError(msg)
        object.__setattr__(self, "columns", tuple(self.columns))

    def to_dict(self) -> dict[str, JsonValue]:
        return {"strategy": str(self.strategy.value), "columns": to_json_value(self.columns)}

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> PartitionSnapshot:
        raw_strat = require_key(data, "strategy")
        strat = (
            raw_strat
            if isinstance(raw_strat, PartitionStrategy)
            else PartitionStrategy(str(raw_strat).strip().lower())
        )
        return cls(
            strategy=strat,
            columns=expect_str_seq(require_key(data, "columns"), "columns"),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySnapshot:
    """Normalized snapshot of a PostgreSQL Row-Level Security policy."""

    name: str
    permissive: bool = True
    cmd: PolicyCmd = PolicyCmd.ALL
    roles: tuple[str, ...] = ("PUBLIC",)
    using_sql: str | None = None
    with_check_sql: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.cmd, PolicyCmd):
            raise TypeError(f"cmd must be a PolicyCmd, got {type(self.cmd).__name__}")
        roles = tuple("PUBLIC" if r.strip().upper() == "PUBLIC" else r.strip() for r in self.roles)
        object.__setattr__(self, "roles", roles or ("PUBLIC",))

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": to_json_value(self.name),
            "permissive": to_json_value(self.permissive),
            "cmd": str(self.cmd.value),
            "roles": to_json_value(self.roles),
            "using_sql": to_json_value(self.using_sql),
            "with_check_sql": to_json_value(self.with_check_sql),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> PolicySnapshot:
        raw_cmd = data.get("cmd", PolicyCmd.ALL)
        cmd = raw_cmd if isinstance(raw_cmd, PolicyCmd) else PolicyCmd(str(raw_cmd).strip().upper())
        roles = expect_str_seq(data.get("roles", ("PUBLIC",)), "roles")
        return cls(
            name=str(require_key(data, "name")),
            permissive=bool(data.get("permissive", True)),
            cmd=cmd,
            roles=roles,
            using_sql=opt_str(data.get("using_sql")),
            with_check_sql=opt_str(data.get("with_check_sql")),
        )
