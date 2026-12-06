"""Top-level `SchemaSnapshot`, canonical SHA-256 hashing, migration steps, and drift reports."""

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import assert_never

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.migrate._catalog._models import (
    EnumSnapshot,
    FunctionSnapshot,
    HazardLevel,
    LockMode,
    MigrationError,
    SequenceSnapshot,
    TableSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
    _as_mapping,
    _as_mapping_seq,
    _str_tuple,
    dataclass_to_json_dict,
    normalize_pg_type,
    normalize_sql_expr,
    sql_body_sha256,
)
from pgdorm.migrate._catalog._view_deps import ViewDependencySnapshot
from pgdorm.model import JsonObject, JsonValue
from pgdorm.runtime import Transaction


def _norm_table(tbl: TableSnapshot, default_schema: str) -> JsonObject:
    eff_schema = tbl.schema or default_schema
    cols: list[JsonValue] = [
        {
            "name": c.name,
            "pg_type": normalize_pg_type(c.pg_type),
            "nullable": c.nullable,
            "primary_key": c.primary_key,
            "identity": c.identity,
            "default_sql": normalize_sql_expr(c.default_sql),
            "generated_expr": normalize_sql_expr(c.generated_expr),
            "generated_stored": c.generated_stored,
        }
        for c in tbl.columns
    ]
    fks: list[JsonValue] = [
        {
            "name": fk.name,
            "columns": list(fk.columns),
            "ref_schema": fk.ref_schema or eff_schema,
            "ref_table": fk.ref_table,
            "ref_columns": list(fk.ref_columns),
            "on_delete": fk.on_delete,
            "deferrable": fk.deferrable,
            "initially_deferred": fk.initially_deferred,
        }
        for fk in sorted(tbl.foreign_keys, key=lambda f: f.name)
    ]
    uniques: list[JsonValue] = [
        {
            "name": u.name,
            "columns": list(u.columns),
            "nulls_not_distinct": u.nulls_not_distinct,
        }
        for u in sorted(tbl.unique_constraints, key=lambda u: u.name)
    ]
    checks: list[JsonValue] = [
        {"name": ck.name, "expr_sql": normalize_sql_expr(ck.expr_sql)}
        for ck in sorted(tbl.checks, key=lambda c: c.name)
    ]
    temporals: list[JsonValue] = [
        {
            "name": tc.name,
            "columns": list(tc.columns),
            "range_column": tc.range_column,
            "is_primary_key": tc.is_primary_key,
        }
        for tc in sorted(tbl.temporal_constraints, key=lambda t: t.name)
    ]
    indexes: list[JsonValue] = [
        {
            "name": idx.name,
            "columns": list(idx.columns),
            "column_orders": list(idx.column_orders),
            "unique": idx.unique,
            "nulls_not_distinct": idx.nulls_not_distinct,
            "where_sql": normalize_sql_expr(idx.where_sql),
            "using": idx.using,
            "opclass": idx.opclass,
            "exprs": [normalize_sql_expr(e) if e is not None else None for e in idx.exprs],
        }
        for idx in sorted(tbl.indexes, key=lambda i: i.name)
    ]
    part: JsonValue = (
        {"strategy": tbl.partition_by.strategy.upper(), "columns": list(tbl.partition_by.columns)}
        if tbl.partition_by is not None
        else None
    )
    return {
        "schema": eff_schema,
        "name": tbl.name,
        "columns": cols,
        "primary_key_columns": list(tbl.pk_columns()),
        "foreign_keys": fks,
        "unique_constraints": uniques,
        "checks": checks,
        "temporal_constraints": temporals,
        "indexes": indexes,
        "partition_by": part,
        "unlogged": tbl.unlogged,
    }


@dataclass(frozen=True, kw_only=True, slots=True)
class _HashProgrammables:
    sequences: tuple[SequenceSnapshot, ...] = ()
    enums: tuple[EnumSnapshot, ...] = ()
    views: tuple[ViewSnapshot, ...] = ()
    functions: tuple[FunctionSnapshot, ...] = ()
    triggers: tuple[TriggerSnapshot, ...] = ()


def compute_canonical_snapshot_hash(
    *,
    schema: str,
    schemas: tuple[str, ...],
    tables: Mapping[str, TableSnapshot],
    extensions: tuple[str, ...],
    programmables: _HashProgrammables,
) -> str:
    """Return a deterministic SHA-256 hex digest over normalized catalog state."""
    obj_schemas = (
        {tbl.schema or schema for tbl in tables.values()}
        | {v.schema for v in programmables.views}
        | {f.schema for f in programmables.functions}
        | {t.schema for t in programmables.triggers}
        | {s.schema for s in programmables.sequences}
        | {e.schema for e in programmables.enums}
    )
    eff_schemas = (
        sorted(obj_schemas) if obj_schemas else sorted(set(schemas) if schemas else {schema})
    )
    norm_tables = [
        _norm_table(tbl, schema)
        for tbl in sorted(tables.values(), key=lambda t: (t.schema or schema, t.name))
    ]
    norm_seqs: list[JsonValue] = [
        {
            "schema": s.schema,
            "name": s.name,
            "data_type": normalize_pg_type(s.data_type),
            "start_value": s.start_value,
            "increment_by": s.increment_by,
            "cycle": s.cycle,
        }
        for s in sorted(programmables.sequences, key=lambda s: (s.schema, s.name))
    ]
    norm_enums: list[JsonValue] = [
        {"schema": e.schema, "name": e.name, "labels": list(e.labels)}
        for e in sorted(programmables.enums, key=lambda e: (e.schema, e.name))
    ]
    norm_views: list[JsonValue] = [
        {
            "schema": v.schema,
            "name": v.name,
            "materialized": v.materialized,
            "body_sha256": v.body_sha256 or sql_body_sha256(v.definition),
        }
        for v in sorted(programmables.views, key=lambda v: (v.schema, v.name))
    ]
    norm_funcs: list[JsonValue] = [
        {
            "schema": f.schema,
            "name": f.name,
            "identity_args": " ".join(f.identity_args.strip().lower().split()),
            "body_sha256": f.body_sha256 or sql_body_sha256(f.definition),
        }
        for f in sorted(programmables.functions, key=lambda f: f.key)
    ]
    norm_trgs: list[JsonValue] = [
        {
            "schema": tr.schema,
            "table": tr.table,
            "name": tr.name,
            "body_sha256": tr.body_sha256 or sql_body_sha256(tr.definition),
        }
        for tr in sorted(programmables.triggers, key=lambda tr: tr.key)
    ]
    payload: JsonObject = {
        "schemas": list(eff_schemas),
        "tables": list(norm_tables),
        "sequences": norm_seqs,
        "enums": norm_enums,
        "extensions": sorted(e for e in set(extensions) if e != "plpgsql"),
        "views": norm_views,
        "functions": norm_funcs,
        "triggers": norm_trgs,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaSnapshot:
    schema: str
    tables: Mapping[str, TableSnapshot]
    schemas: tuple[str, ...] = ()
    view_dependencies: tuple[ViewDependencySnapshot, ...] = ()
    extensions: tuple[str, ...] = ()
    schema_comment: str | None = None
    functions: tuple[FunctionSnapshot, ...] = ()
    views: tuple[ViewSnapshot, ...] = ()
    triggers: tuple[TriggerSnapshot, ...] = ()
    sequences: tuple[SequenceSnapshot, ...] = ()
    enums: tuple[EnumSnapshot, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.tables, frozendict):
            object.__setattr__(self, "tables", frozendict(self.tables))

    def canonical_hash(self) -> str:
        """Return a deterministic SHA-256 hex digest over normalized catalog state."""
        return compute_canonical_snapshot_hash(
            schema=self.schema,
            schemas=self.schemas,
            tables=self.tables,
            extensions=self.extensions,
            programmables=_HashProgrammables(
                sequences=self.sequences,
                enums=self.enums,
                views=self.views,
                functions=self.functions,
                triggers=self.triggers,
            ),
        )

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

    def to_dict(self) -> JsonObject:
        # Omit empty `extensions` / `schemas` so single-schema snapshots keep their old format.
        out = dataclass_to_json_dict(self)
        omit = {
            k
            for k, v in (
                ("extensions", self.extensions),
                ("schemas", self.schemas),
                ("schema_comment", self.schema_comment),
                ("functions", self.functions),
                ("views", self.views),
                ("triggers", self.triggers),
                ("sequences", self.sequences),
                ("enums", self.enums),
            )
            if not v
        }
        return {k: v for k, v in out.items() if k not in omit} if omit else out

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue]) -> SchemaSnapshot:
        raw_tables = _as_mapping(data.get("tables", {}), "tables")
        raw_vdeps = _as_mapping_seq(data.get("view_dependencies", ()), "view_dependencies")
        tables = {
            k: TableSnapshot.from_dict(_as_mapping(v, f"tables[{k!r}]"))
            for k, v in sorted(raw_tables.items())
        }
        vdeps = tuple(ViewDependencySnapshot.from_dict(d) for d in raw_vdeps)
        exts, schema = _str_tuple(data.get("extensions", [])), str(data.get("schema", "public"))
        schemas = _str_tuple(data.get("schemas", []))
        raw_sc = data.get("schema_comment")
        schema_comment = str(raw_sc) if raw_sc is not None else None
        funcs = tuple(
            FunctionSnapshot.from_dict(d)
            for d in _as_mapping_seq(data.get("functions", ()), "functions")
        )
        views = tuple(
            ViewSnapshot.from_dict(d) for d in _as_mapping_seq(data.get("views", ()), "views")
        )
        trgs = tuple(
            TriggerSnapshot.from_dict(d)
            for d in _as_mapping_seq(data.get("triggers", ()), "triggers")
        )
        seqs = tuple(
            SequenceSnapshot.from_dict(d)
            for d in _as_mapping_seq(data.get("sequences", ()), "sequences")
        )
        enums = tuple(
            EnumSnapshot.from_dict(d) for d in _as_mapping_seq(data.get("enums", ()), "enums")
        )
        return cls(
            schema=schema,
            schemas=schemas,
            tables=tables,
            view_dependencies=vdeps,
            extensions=exts,
            schema_comment=schema_comment,
            functions=funcs,
            views=views,
            triggers=trgs,
            sequences=seqs,
            enums=enums,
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
class DdlAction:
    ddl: RustCompiledDdl


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryAction:
    query: RustCompiledQuery


@dataclass(frozen=True, kw_only=True, slots=True)
class PythonAction:
    name: str
    fn: Callable[[Transaction], Awaitable[None]]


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
