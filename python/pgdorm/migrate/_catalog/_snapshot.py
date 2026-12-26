"""Top-level `SchemaSnapshot`, canonical SHA-256 hashing, migration steps, and drift reports."""

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import assert_never

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.enums import Privilege
from pgdorm.migrate._catalog._ident_norm import normalize_collation, normalize_opclass
from pgdorm.migrate._catalog._models import (
    HazardLevel,
    JsonData,
    JsonDict,
    LockMode,
    MigrationError,
    _as_mapping,
    _from_seq,
    _str_tuple,
    dataclass_to_json_dict,
)
from pgdorm.migrate._catalog._models_objects import (
    ColumnSnapshot,
    GrantSnapshot,
    IndexSnapshot,
    RoleSnapshot,
    TableSnapshot,
)
from pgdorm.migrate._catalog._sql_norm import normalize_pg_type_for_schema, normalize_sql_sig
from pgdorm.migrate.enums import GrantTargetKind
from pgdorm.runtime import Pool, Transaction

_OMIT_WHEN_EMPTY = ("extensions", "schemas", "roles", "grants")
_STORAGE_BOOL_NORM = frozendict({"on": "true", "off": "false"})
_ALL_TABLE_PRIVS: tuple[Privilege, ...] = (
    Privilege.DELETE,
    Privilege.INSERT,
    Privilege.REFERENCES,
    Privilege.SELECT,
    Privilege.TRIGGER,
    Privilege.TRUNCATE,
    Privilege.UPDATE,
)
_ALL_SEQ_PRIVS: tuple[Privilege, ...] = (Privilege.SELECT, Privilege.UPDATE, Privilege.USAGE)


def normalize_storage_param_value(val: str) -> str:
    """Canonicalize index `WITH (...)` values so PG `reloptions` match Python IR."""
    s = val.strip()
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        s = s[1:-1].replace("''", "'")
    return _STORAGE_BOOL_NORM.get(s.lower(), s)


def _norm_on_delete(action: str | None) -> str | None:
    if not action:
        return None
    head, sep, tail = action.strip().partition("(")
    return f"{head.upper()}{sep}{tail}" if sep else head.upper()


def _norm_grants(grants: Sequence[GrantSnapshot]) -> list[JsonDict]:
    merged: dict[tuple[str, GrantTargetKind, str, str | None], set[str]] = {}
    for g in grants:
        bucket = merged.setdefault((g.role, g.target_kind, g.schema, g.table), set())
        for p in g.privileges:
            if p is Privilege.ALL:
                expanded = _ALL_TABLE_PRIVS if "table" in g.target_kind else _ALL_SEQ_PRIVS
                bucket.update(x.value for x in expanded)
            else:
                bucket.add(p.upper())
    return [
        {
            "role": role,
            "target_kind": kind,
            "schema": sch,
            "table": tbl,
            "privileges": sorted(privs),
        }
        for (role, kind, sch, tbl), privs in sorted(
            merged.items(),
            key=lambda item: (item[0][0], item[0][1], item[0][2], item[0][3] or ""),
        )
    ]


def _norm_column(c: ColumnSnapshot, *, table_schema: str) -> JsonDict:
    norm_coll = normalize_collation(c.collation, table_schema=table_schema)
    return {
        "name": c.name,
        "pg_type": normalize_pg_type_for_schema(c.pg_type, table_schema=table_schema),
        "nullable": c.nullable,
        "primary_key": c.primary_key,
        "identity": c.identity,
        "default_sql": normalize_sql_sig(c.default_sql),
        "generated_expr": normalize_sql_sig(c.generated_expr),
        "generated_stored": c.generated_stored,
        **({"collation": norm_coll} if norm_coll is not None else {}),
        **({"comment": c.comment} if c.comment is not None else {}),
    }


def _norm_index(idx: IndexSnapshot, *, table_schema: str) -> JsonDict:
    norm_ocs = [normalize_opclass(oc, table_schema=table_schema) for oc in idx.opclasses]
    raw_exprs = [normalize_sql_sig(e) if e is not None else None for e in idx.exprs]
    norm_exprs = raw_exprs if any(e is not None for e in raw_exprs) else []
    norm_cols = [
        "" if (i < len(norm_exprs) and norm_exprs[i] is not None) else c
        for i, c in enumerate(idx.columns)
    ]
    raw_orders = [o.value for o in idx.column_orders]
    norm_orders = raw_orders if any(raw_orders) else []
    return {
        "name": idx.name,
        "columns": norm_cols,
        "column_orders": norm_orders,
        "unique": idx.unique,
        "nulls_not_distinct": idx.nulls_not_distinct,
        "where_sql": normalize_sql_sig(idx.where_sql),
        "using": idx.using.lower(),
        **({"opclasses": norm_ocs} if any(norm_ocs) else {}),
        **({"include": list(idx.include)} if idx.include else {}),
        "exprs": norm_exprs,
        **(
            {
                "storage_params": [
                    [k.lower(), normalize_storage_param_value(v)]
                    for k, v in sorted(idx.storage_params, key=lambda kv: kv[0].lower())
                ]
            }
            if idx.storage_params
            else {}
        ),
    }


def _norm_table(tbl: TableSnapshot, default_schema: str) -> JsonDict:
    eff_schema = tbl.schema or default_schema
    return {
        "schema": eff_schema,
        "name": tbl.name,
        "columns": [
            _norm_column(c, table_schema=eff_schema)
            for c in sorted(tbl.columns, key=lambda c: c.name)
        ],
        "primary_key_columns": list(tbl.pk_columns()),
        "foreign_keys": [
            {
                "name": fk.name,
                "columns": list(fk.columns),
                "ref_schema": fk.ref_schema or eff_schema,
                "ref_table": fk.ref_table,
                "ref_columns": list(fk.ref_columns),
                "on_delete": _norm_on_delete(fk.on_delete),
                "deferrable": fk.deferrable,
                "initially_deferred": fk.initially_deferred,
                "enforced": fk.enforced,
                **({"period": True} if fk.period else {}),
            }
            for fk in sorted(tbl.foreign_keys, key=lambda f: f.name)
        ],
        "unique_constraints": [
            {
                "name": u.name,
                "columns": list(u.columns),
                "nulls_not_distinct": u.nulls_not_distinct,
            }
            for u in sorted(tbl.unique_constraints, key=lambda u: u.name)
        ],
        "checks": [
            {"name": ck.name, "expr_sql": normalize_sql_sig(ck.expr_sql), "enforced": ck.enforced}
            for ck in sorted(tbl.checks, key=lambda c: c.name)
        ],
        "temporal_constraints": [
            {
                "name": tc.name,
                "columns": list(tc.columns),
                "range_column": tc.range_column,
                "is_primary_key": tc.is_primary_key,
            }
            for tc in sorted(tbl.temporal_constraints, key=lambda t: t.name)
        ],
        **(
            {
                "excludes": [
                    {
                        "name": ex.name,
                        "using": ex.using.lower(),
                        "elements": [[col, op] for col, op in ex.elements],
                        "where_sql": normalize_sql_sig(ex.where_sql),
                    }
                    for ex in sorted(tbl.excludes, key=lambda e: e.name)
                ]
            }
            if tbl.excludes
            else {}
        ),
        "indexes": [
            _norm_index(idx, table_schema=eff_schema)
            for idx in sorted(tbl.indexes, key=lambda i: i.name)
        ],
        "partition_by": (
            {
                "strategy": tbl.partition_by.strategy.upper(),
                "columns": list(tbl.partition_by.columns),
            }
            if tbl.partition_by is not None
            else None
        ),
        "unlogged": tbl.unlogged,
        **({"comment": tbl.comment} if tbl.comment is not None else {}),
        **({"rls_enabled": True} if tbl.rls_enabled else {}),
        **({"rls_forced": True} if tbl.rls_forced else {}),
        **(
            {
                "policies": [
                    {
                        "name": p.name,
                        "permissive": p.permissive,
                        "cmd": p.cmd.upper(),
                        "roles": (
                            ["PUBLIC"]
                            if (not p.roles or "PUBLIC" in {r.upper() for r in p.roles})
                            else sorted(set(p.roles))
                        ),
                        "using_sql": normalize_sql_sig(p.using_sql),
                        "with_check_sql": normalize_sql_sig(p.with_check_sql),
                    }
                    for p in sorted(tbl.policies, key=lambda p: p.name)
                ]
            }
            if tbl.policies
            else {}
        ),
    }


def _compute_canonical_hash(snap: SchemaSnapshot) -> str:
    schema = snap.schema
    obj_schemas = {tbl.schema or schema for tbl in snap.tables.values()}
    eff_schemas = (
        sorted(obj_schemas)
        if obj_schemas
        else sorted(set(snap.schemas) if snap.schemas else {schema})
    )
    payload: JsonDict = {
        "schemas": eff_schemas,
        "tables": [
            _norm_table(tbl, schema)
            for tbl in sorted(snap.tables.values(), key=lambda t: (t.schema or schema, t.name))
        ],
        "extensions": sorted(e for e in set(snap.extensions) if e != "plpgsql"),
        **({"roles": sorted({r.name for r in snap.roles})} if snap.roles else {}),
        **({"grants": _norm_grants(snap.grants)} if snap.grants else {}),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot]
    schemas: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    roles: tuple[RoleSnapshot, ...] = ()
    grants: tuple[GrantSnapshot, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))

    def canonical_hash(self) -> str:
        """Return a deterministic SHA-256 hex digest over normalized catalog state."""
        return _compute_canonical_hash(self)

    @property
    def invalid_indexes(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            (t, i.name) for t in sorted(self.tables) for i in self.tables[t].indexes if not i.valid
        )

    @property
    def unvalidated_constraints(self) -> tuple[tuple[str, str], ...]:
        found: list[tuple[str, str]] = []
        for tname in sorted(self.tables):
            tbl = self.tables[tname]
            found.extend(
                (tname, c.not_null_constraint)
                for c in tbl.columns
                if not c.not_null_validated and c.not_null_constraint
            )
            found.extend((tname, fk.name) for fk in tbl.foreign_keys if not fk.validated)
            found.extend((tname, ck.name) for ck in tbl.checks if not ck.validated)
        return tuple(found)

    def to_dict(self) -> JsonDict:
        # Omit empty `extensions` / `schemas` so single-schema snapshots keep their old format.
        out = dataclass_to_json_dict(self)
        omit = {k for k in _OMIT_WHEN_EMPTY if not getattr(self, k)}
        return {k: v for k, v in out.items() if k not in omit} if omit else out

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonData]) -> SchemaSnapshot:
        raw_tables = _as_mapping(data.get("tables", {}), "tables")
        tables = {
            k: TableSnapshot.from_dict(_as_mapping(v, f"tables[{k!r}]"))
            for k, v in sorted(raw_tables.items())
        }
        return cls(
            schema=str(data.get("schema", "public")),
            schemas=_str_tuple(data.get("schemas", ())),
            tables=tables,
            extensions=_str_tuple(data.get("extensions", ())),
            roles=_from_seq(data, "roles", RoleSnapshot),
            grants=_from_seq(data, "grants", GrantSnapshot),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationHazard:
    level: HazardLevel
    code: str
    table: str | None = None
    message: str
    suggestion: str | None = None


class UnsafeMigrationError(MigrationError):
    def __init__(self, message: str, *, hazards: tuple[MigrationHazard, ...]) -> None:
        super().__init__(message)
        self.hazards = hazards


@dataclass(frozen=True, kw_only=True, slots=True)
class PartitionedIndexSpec:
    schema: str
    table: str
    index: IndexSnapshot


@dataclass(frozen=True, kw_only=True, slots=True)
class DdlAction:
    ddl: RustCompiledDdl
    concurrent_index: tuple[str, str] | None = None
    partitioned_index: PartitionedIndexSpec | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryAction:
    query: RustCompiledQuery


type PythonMigrationFn = (
    Callable[[Transaction], Awaitable[None]] | Callable[[Pool], Awaitable[None]]
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonAction:
    name: str
    fn: PythonMigrationFn
    atomic: bool = True


type StepAction = DdlAction | QueryAction | PythonAction


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationStep:
    action: StepAction
    description: str
    op_kind: str
    target_table: str | None = None
    transactional: bool = True
    separate_tx: bool = False
    lock_mode: LockMode = LockMode.NONE
    hazard_level: HazardLevel = HazardLevel.SAFE
    retry_on_lock_timeout: bool = False

    @property
    def sql(self) -> str | None:
        match self.action:
            case DdlAction(ddl=d):
                return d.sql
            case QueryAction(query=q):
                return q.sql
            case PythonAction():
                return None
            case _:
                assert_never(self.action)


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
    has_baseline: bool = True

    @property
    def in_sync(self) -> bool:
        return not (self.items or self.invalid_indexes or self.unvalidated_constraints)


class DriftError(MigrationError):
    def __init__(self, message: str, *, report: DriftReport) -> None:
        super().__init__(message)
        self.report = report
