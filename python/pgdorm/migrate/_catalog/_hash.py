"""Deterministic canonical SHA-256 hashing of `SchemaSnapshot` for multi-cluster verification."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm.migrate._catalog._models_objects import normalize_pg_type, normalize_sql_expr
from pgdorm.migrate._catalog._models_programmable import (
    EnumSnapshot,
    FunctionSnapshot,
    SequenceSnapshot,
    TriggerSnapshot,
    ViewSnapshot,
    sql_body_sha256,
)
from pgdorm.migrate._catalog._models_table import TableSnapshot
from pgdorm.model import JsonObject, JsonValue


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
