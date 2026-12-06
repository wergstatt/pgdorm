from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import pgdorm.migrate._catalog._json_serde as _js
from pgdorm.migrate._catalog._json_serde import dataclass_to_json_dict
from pgdorm.migrate._catalog._models_objects import _ToDictMixin, normalize_pg_type
from pgdorm.model import JsonObject, JsonValue

_as_mapping = _js.as_mapping
_as_mapping_seq = _js.as_mapping_seq
_as_str_pairs = _js.as_str_pairs
_opt_str = _js.opt_str
_str_tuple = _js.str_tuple


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlColSpec:
    name: str
    pg_type: str
    nullable: bool = False
    identity: bool = False
    default_sql: str | None = None
    generated_expr: str | None = None
    generated_stored: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlCheckSpec:
    name: str
    expr_sql: str
    enforced: bool = True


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
    server_managed: bool = False
    comment: str | None = None

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> ColumnSnapshot:
        return cls(
            name=str(data["name"]),
            pg_type=normalize_pg_type(str(data["pg_type"])),
            nullable=bool(data.get("nullable", False)),
            not_null_constraint=_opt_str(data.get("not_null_constraint")),
            not_null_validated=bool(data.get("not_null_validated", True)),
            primary_key=bool(data.get("primary_key", False)),
            identity=bool(data.get("identity", False)),
            default_sql=_opt_str(data.get("default_sql")),
            generated_expr=_opt_str(data.get("generated_expr")),
            generated_stored=bool(data.get("generated_stored", False)),
            server_managed=bool(data.get("server_managed", False)),
            comment=_opt_str(data.get("comment")),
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
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> FkSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            ref_schema=_opt_str(data.get("ref_schema")),
            ref_table=str(data["ref_table"]),
            ref_columns=_str_tuple(data["ref_columns"]),
            on_delete=_opt_str(data.get("on_delete")),
            validated=bool(data.get("validated", True)),
            deferrable=bool(data.get("deferrable", False)),
            initially_deferred=bool(data.get("initially_deferred", False)),
            enforced=bool(data.get("enforced", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> UniqueSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot(_ToDictMixin):
    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> CheckSnapshot:
        return cls(
            name=str(data["name"]),
            expr_sql=str(data["expr_sql"]),
            validated=bool(data.get("validated", True)),
            enforced=bool(data.get("enforced", True)),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TemporalSnapshot:
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            range_column=str(data["range_column"]),
            is_primary_key=bool(data["is_primary_key"]),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[str, ...] = ()
    unique: bool = False
    nulls_not_distinct: bool = False
    where_sql: str | None = None
    valid: bool = True
    using: str = "btree"
    opclass: str | None = None
    exprs: tuple[str | None, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> IndexSnapshot:
        raw_exprs = data.get("exprs")
        exprs = (
            tuple(_opt_str(e) for e in raw_exprs)
            if isinstance(raw_exprs, Sequence) and not isinstance(raw_exprs, (str, bytes))
            else ()
        )
        return cls(
            name=str(data["name"]),
            columns=_str_tuple(data["columns"]),
            column_orders=_str_tuple(data["column_orders"]) if "column_orders" in data else (),
            unique=bool(data.get("unique", False)),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
            where_sql=_opt_str(data.get("where_sql")),
            valid=bool(data.get("valid", True)),
            using=str(data.get("using", "btree")),
            opclass=_opt_str(data.get("opclass")),
            exprs=exprs,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot(_ToDictMixin):
    """Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE)."""

    name: str
    access_method: str
    indexdef: str
    reason: str

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> UnmanagedIndexSnapshot:
        return cls(
            name=str(data["name"]),
            access_method=str(data["access_method"]),
            indexdef=str(data["indexdef"]),
            reason=str(data["reason"]),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot:
    strategy: str
    columns: tuple[str, ...]

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> PartitionSnapshot:
        return cls(strategy=str(data["strategy"]).upper(), columns=_str_tuple(data["columns"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot:
    name: str
    schema: str | None = None
    columns: tuple[ColumnSnapshot, ...]
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    unmanaged_indexes: tuple[UnmanagedIndexSnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionSnapshot | None = None
    type_seeds: tuple[tuple[str, str], ...] = ()
    unlogged: bool = False
    comment: str | None = None

    def pk_columns(self) -> tuple[str, ...]:
        return self.primary_key_columns or tuple(c.name for c in self.columns if c.primary_key)

    def column_map(self) -> frozendict[str, ColumnSnapshot]:
        return frozendict({c.name: c for c in self.columns})

    def to_dict(self) -> JsonObject:
        return dataclass_to_json_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> TableSnapshot:
        part_val = data.get("partition_by")
        raw_cols = _as_mapping_seq(data.get("columns", ()), "columns")
        raw_fks = _as_mapping_seq(data.get("foreign_keys", ()), "foreign_keys")
        raw_uqs = _as_mapping_seq(data.get("unique_constraints", ()), "unique_constraints")
        raw_chks = _as_mapping_seq(data.get("checks", ()), "checks")
        raw_tcs = _as_mapping_seq(data.get("temporal_constraints", ()), "temporal_constraints")
        raw_idxs = _as_mapping_seq(data.get("indexes", ()), "indexes")
        raw_unmanaged = _as_mapping_seq(data.get("unmanaged_indexes", ()), "unmanaged_indexes")
        seeds = _as_str_pairs(data.get("type_seeds", ()), "type_seeds")
        cols = tuple(ColumnSnapshot.from_dict(c) for c in raw_cols)
        raw_pk_cols = data.get("primary_key_columns")
        pk_cols = (
            _str_tuple(raw_pk_cols)
            if raw_pk_cols is not None
            else tuple(c.name for c in cols if c.primary_key)
        )
        raw_preserved = data.get("preserved_constraints")
        preserved = _str_tuple(raw_preserved) if raw_preserved is not None else ()
        return cls(
            name=str(data["name"]),
            schema=_opt_str(data.get("schema")),
            columns=cols,
            primary_key_columns=pk_cols,
            primary_key_name=_opt_str(data.get("primary_key_name")),
            foreign_keys=tuple(FkSnapshot.from_dict(f) for f in raw_fks),
            unique_constraints=tuple(UniqueSnapshot.from_dict(u) for u in raw_uqs),
            checks=tuple(CheckSnapshot.from_dict(c) for c in raw_chks),
            temporal_constraints=tuple(TemporalSnapshot.from_dict(t) for t in raw_tcs),
            indexes=tuple(IndexSnapshot.from_dict(i) for i in raw_idxs),
            unmanaged_indexes=tuple(UnmanagedIndexSnapshot.from_dict(u) for u in raw_unmanaged),
            preserved_constraints=preserved,
            partition_by=PartitionSnapshot.from_dict(_as_mapping(part_val, "partition_by"))
            if part_val
            else None,
            type_seeds=seeds,
            unlogged=bool(data.get("unlogged", False)),
            comment=_opt_str(data.get("comment")),
        )
