"""Catalog snapshot dataclasses for tables, columns, constraints, indexes, and RBAC objects."""

from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm.enums import (
    IndexMethod,
    IndexOrder,
    PartitionStrategy,
    PolicyCmd,
    Privilege,
    _require_enum,
)
from pgdorm.migrate._catalog._models import (
    JsonData,
    _as_mapping,
    _as_seq,
    _as_str_pairs,
    _from_seq,
    _opt_str,
    _req,
    _str_tuple,
    _ToDictMixin,
)
from pgdorm.migrate._catalog._sql_norm import (
    normalize_index_order_enum,
    normalize_index_using,
    normalize_pg_type,
)
from pgdorm.migrate.enums import GrantTargetKind


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnSnapshot(_ToDictMixin):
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
    collation: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> ColumnSnapshot:
        return cls(
            name=str(_req(data, "name")),
            pg_type=normalize_pg_type(str(_req(data, "pg_type"))),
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
            collation=_opt_str(data.get("collation")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class FkSnapshot(_ToDictMixin):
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
    period: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class UniqueSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    nulls_not_distinct: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class CheckSnapshot(_ToDictMixin):
    name: str
    expr_sql: str
    validated: bool = True
    enforced: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    range_column: str
    is_primary_key: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class ExcludeSnapshot(_ToDictMixin):
    name: str
    using: IndexMethod | str = IndexMethod.GIST
    elements: tuple[tuple[str, str], ...]
    where_sql: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "using", normalize_index_using(self.using))

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> ExcludeSnapshot:
        return cls(
            name=str(_req(data, "name")),
            using=normalize_index_using(str(data.get("using", IndexMethod.GIST))),
            elements=_as_str_pairs(_req(data, "elements"), "elements"),
            where_sql=_opt_str(data.get("where_sql")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class IndexSnapshot(_ToDictMixin):
    name: str
    columns: tuple[str, ...]
    column_orders: tuple[IndexOrder, ...] = ()
    unique: bool = False
    nulls_not_distinct: bool = False
    where_sql: str | None = None
    valid: bool = True
    using: IndexMethod | str = IndexMethod.BTREE
    opclasses: tuple[str | None, ...] = ()
    include: tuple[str, ...] = ()
    exprs: tuple[str | None, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "using", normalize_index_using(self.using))
        if self.column_orders:
            object.__setattr__(
                self,
                "column_orders",
                tuple(
                    _require_enum(o, IndexOrder, param="column_orders") for o in self.column_orders
                ),
            )

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> IndexSnapshot:
        raw_exprs = data.get("exprs", ())
        exprs = tuple(_opt_str(e) for e in _as_seq(raw_exprs, "exprs")) if raw_exprs else ()
        raw_opclasses = data.get("opclasses", ())
        opclasses = (
            tuple(_opt_str(o) for o in _as_seq(raw_opclasses, "opclasses")) if raw_opclasses else ()
        )
        raw_include = data.get("include", ())
        include = _str_tuple(raw_include) if raw_include else ()
        raw_params = data.get("storage_params", ())
        storage_params = _as_str_pairs(raw_params, "storage_params") if raw_params else ()
        return cls(
            name=str(_req(data, "name")),
            columns=_str_tuple(_req(data, "columns")),
            column_orders=tuple(
                normalize_index_order_enum(o) for o in _str_tuple(data.get("column_orders", ()))
            ),
            unique=bool(data.get("unique", False)),
            nulls_not_distinct=bool(data.get("nulls_not_distinct", False)),
            where_sql=_opt_str(data.get("where_sql")),
            valid=bool(data.get("valid", True)),
            using=normalize_index_using(str(data.get("using", IndexMethod.BTREE))),
            opclasses=opclasses,
            include=include,
            exprs=exprs,
            storage_params=storage_params,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class UnmanagedIndexSnapshot(_ToDictMixin):
    """Index preserved untouched by `pgdorm.migrate` (non-B-tree, expression, or INCLUDE)."""

    name: str
    access_method: str
    indexdef: str
    reason: str


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionSnapshot(_ToDictMixin):
    strategy: PartitionStrategy
    columns: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_enum(self.strategy, PartitionStrategy, param="strategy")

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> PartitionSnapshot:
        return cls(
            strategy=PartitionStrategy(str(_req(data, "strategy")).strip().lower()),
            columns=_str_tuple(_req(data, "columns")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicySnapshot(_ToDictMixin):
    """PostgreSQL row-level security policy snapshot."""

    name: str
    permissive: bool = True
    cmd: PolicyCmd = PolicyCmd.ALL
    roles: tuple[str, ...] = ("PUBLIC",)
    using_sql: str | None = None
    with_check_sql: str | None = None

    def __post_init__(self) -> None:
        _require_enum(self.cmd, PolicyCmd, param="cmd")

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> PolicySnapshot:
        return cls(
            name=str(_req(data, "name")),
            permissive=bool(data.get("permissive", True)),
            cmd=PolicyCmd(str(data.get("cmd", PolicyCmd.ALL)).strip().upper()),
            roles=_str_tuple(data.get("roles", ("PUBLIC",))),
            using_sql=_opt_str(data.get("using_sql")),
            with_check_sql=_opt_str(data.get("with_check_sql")),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class RoleSnapshot(_ToDictMixin):
    """Declarative PostgreSQL capability role snapshot."""

    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class GrantSnapshot(_ToDictMixin):
    """PostgreSQL privilege grant snapshot for a role on a schema, table, sequence, or default."""

    role: str
    target_kind: GrantTargetKind
    schema: str
    table: str | None = None
    privileges: tuple[Privilege, ...]

    def __post_init__(self) -> None:
        _require_enum(self.target_kind, GrantTargetKind, param="target_kind")
        object.__setattr__(
            self,
            "privileges",
            tuple(_require_enum(p, Privilege, param="privileges") for p in self.privileges),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> GrantSnapshot:
        return cls(
            role=str(_req(data, "role")),
            target_kind=GrantTargetKind(str(_req(data, "target_kind")).strip().lower()),
            schema=str(_req(data, "schema")),
            table=_opt_str(data.get("table")),
            privileges=tuple(
                Privilege(p.strip().upper()) for p in _str_tuple(_req(data, "privileges"))
            ),
        )


def _parse_policies(raw: JsonData) -> tuple[PolicySnapshot, ...]:
    out: list[PolicySnapshot] = []
    for item in _as_seq(raw, "policies"):
        if isinstance(item, str):
            out.append(PolicySnapshot(name=item))
        else:
            out.append(PolicySnapshot.from_dict(_as_mapping(item, "policies")))
    return tuple(sorted(out, key=lambda p: p.name))


@dataclass(frozen=True, kw_only=True, slots=True)
class TableSnapshot(_ToDictMixin):
    name: str
    schema: str | None = None
    columns: tuple[ColumnSnapshot, ...]
    primary_key_columns: tuple[str, ...] = ()
    primary_key_name: str | None = None
    foreign_keys: tuple[FkSnapshot, ...] = ()
    unique_constraints: tuple[UniqueSnapshot, ...] = ()
    checks: tuple[CheckSnapshot, ...] = ()
    temporal_constraints: tuple[TemporalSnapshot, ...] = ()
    excludes: tuple[ExcludeSnapshot, ...] = ()
    indexes: tuple[IndexSnapshot, ...] = ()
    unmanaged_indexes: tuple[UnmanagedIndexSnapshot, ...] = ()
    preserved_constraints: tuple[str, ...] = ()
    partition_by: PartitionSnapshot | None = None
    type_seeds: tuple[tuple[str, str], ...] = ()
    unlogged: bool = False
    comment: str | None = None
    rls_enabled: bool = False
    rls_forced: bool = False
    policies: tuple[PolicySnapshot, ...] = ()

    def pk_columns(self) -> tuple[str, ...]:
        return self.primary_key_columns or tuple(c.name for c in self.columns if c.primary_key)

    def column_map(self) -> frozendict[str, ColumnSnapshot]:
        return frozendict({c.name: c for c in self.columns})

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> TableSnapshot:
        part_val = data.get("partition_by")
        cols = _from_seq(data, "columns", ColumnSnapshot)
        raw_pk_cols = data.get("primary_key_columns")
        pk_cols = (
            _str_tuple(raw_pk_cols)
            if raw_pk_cols is not None
            else tuple(c.name for c in cols if c.primary_key)
        )
        return cls(
            name=str(_req(data, "name")),
            schema=_opt_str(data.get("schema")),
            columns=cols,
            primary_key_columns=pk_cols,
            primary_key_name=_opt_str(data.get("primary_key_name")),
            foreign_keys=_from_seq(data, "foreign_keys", FkSnapshot),
            unique_constraints=_from_seq(data, "unique_constraints", UniqueSnapshot),
            checks=_from_seq(data, "checks", CheckSnapshot),
            temporal_constraints=_from_seq(data, "temporal_constraints", TemporalSnapshot),
            excludes=_from_seq(data, "excludes", ExcludeSnapshot),
            indexes=_from_seq(data, "indexes", IndexSnapshot),
            unmanaged_indexes=_from_seq(data, "unmanaged_indexes", UnmanagedIndexSnapshot),
            preserved_constraints=_str_tuple(data.get("preserved_constraints", ())),
            partition_by=PartitionSnapshot.from_dict(_as_mapping(part_val, "partition_by"))
            if part_val
            else None,
            type_seeds=_as_str_pairs(data.get("type_seeds", ()), "type_seeds"),
            unlogged=bool(data.get("unlogged", False)),
            comment=_opt_str(data.get("comment")),
            rls_enabled=bool(data.get("rls_enabled", False)),
            rls_forced=bool(data.get("rls_forced", False)),
            policies=_parse_policies(data.get("policies", ())),
        )
