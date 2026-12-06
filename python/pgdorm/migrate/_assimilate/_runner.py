import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import _require_enum
from pgdorm.migrate._assimilate._adoption import (
    AdoptionMap,
    AdoptionPlan,
    suggest_adoption_map,
)
from pgdorm.migrate._assimilate._adoption_ops import (
    build_adoption_ops,
    detect_rename_impacts,
)
from pgdorm.migrate._assimilate._audit import TypeTableCandidate, analyze_onboarding
from pgdorm.migrate._assimilate._audit_pg import (
    discover_required_extensions,
    introspect_catalog_extras,
    recover_catalog_objects,
)
from pgdorm.migrate._assimilate._codegen import ScaffoldResult, scaffold_models
from pgdorm.migrate._assimilate._external import split_plan_phases
from pgdorm.migrate._assimilate._sequences import (
    apply_serial_conversions,
    introspect_serial_conversions,
)
from pgdorm.migrate._catalog import (
    MigrationEventTypeEnum,
    MigrationModeEnum,
    MigrationStatusEnum,
    SchemaSnapshot,
    as_int,
    canonicalize_snapshot_with_pg,
    introspect_schema,
    introspect_schemas,
    normalize_pg_type,
    snapshot_from_tables,
)
from pgdorm.migrate._exec import (
    MigrationRecord,
    acquire_running,
    complete_migration,
    execute_step,
    fail_migration,
    latest_applied,
    record_step,
    type_tables,
)
from pgdorm.migrate._plan import MigrationPlan, compile_plan
from pgdorm.migrate.enums import ScaffoldMode, SurrogatePkType
from pgdorm.model import AnyTable, BigInt, Col, Int2, Int4, Table, col
from pgdorm.query import func, lit, select
from pgdorm.runtime import Pool, Transaction


async def fetch_type_table_rows(
    pool: Pool,
    schema: str,
    table_name: str,
    pk_col_name: str,
    pk_pg_type: str,
    code_col_name: str,
) -> tuple[tuple[str, str], ...]:
    """Read `(pk, code)` rows from a legacy lookup table via a dynamic read-only `Table`."""
    norm_pk = normalize_pg_type(pk_pg_type)
    pk_ann: object = {
        "smallint": Col[Int2],
        "integer": Col[Int4],
        "bigint": Col[BigInt],
        "uuid": Col[UUID],
    }.get(norm_pk, Col[str])

    ns: dict[str, object] = {
        "__annotations__": {pk_col_name: pk_ann, code_col_name: Col[str]},
        pk_col_name: col(),
        code_col_name: col(),
    }
    dyn_cls: type[Table] = type(
        "_LegacyLookupProbe",
        (Table,),
        ns,
        read_only=True,
        schema=schema,
    )
    dyn_cls.__pg_table__ = table_name
    pk_desc = dyn_cls.__pg_columns__[pk_col_name]
    code_desc = dyn_cls.__pg_columns__[code_col_name]
    rows = await pool.all(select(dyn_cls).columns(pk_desc, code_desc).order_by(pk_desc.asc()))
    return tuple((str(r[0]), str(r[1])) for r in rows)


async def collect_type_table_rows(
    pool: Pool,
    target_schema: str,
    live: SchemaSnapshot,
    eff_adoption: AdoptionMap,
    cand_by_table: Mapping[str, TypeTableCandidate],
) -> dict[str, tuple[tuple[str, str], ...]]:
    tt_rows: dict[str, tuple[tuple[str, str], ...]] = {}
    for src, mapping in eff_adoption.tables.items():
        if not mapping.as_type_table or src not in live.tables:
            continue
        tbl = live.tables[src]
        pk_cols = [c for c in tbl.columns if c.primary_key]
        if len(pk_cols) != 1:
            continue
        code_col = (
            cand_by_table[src].code_column
            if src in cand_by_table
            else next(
                (
                    c.name
                    for c in tbl.columns
                    if not c.primary_key
                    and normalize_pg_type(c.pg_type).startswith(("text", "character varying"))
                ),
                None,
            )
        )
        if code_col is not None:
            tt_rows[src] = await fetch_type_table_rows(
                pool, target_schema, src, pk_cols[0].name, pk_cols[0].pg_type, code_col
            )
    return tt_rows


type ExternalSqlExecutor = Callable[[str], Awaitable[object]]


async def _introspect_managed(
    pool: Pool, target_schema: str, managed: tuple[str, ...]
) -> SchemaSnapshot:
    if len(managed) > 1:
        return await introspect_schemas(pool, managed, default_schema=target_schema)
    return await introspect_schema(pool, managed[0])


def _adoption_schemas(
    target_schema: str, tables: Sequence[AnyTable], schemas: Sequence[str] | None
) -> tuple[str, ...]:
    if schemas:
        return tuple(dict.fromkeys(schemas))
    found = tuple(
        dict.fromkeys(
            t.__pg_schema__ or target_schema
            for t in tables
            if not t.__pg_abstract__ and not t.__pg_read_only__ and t.__pg_temp_mode__ is None
        )
    )
    return found or (target_schema,)


async def plan_adoption(
    pool: Pool,
    tables: Sequence[AnyTable],
    *,
    adoption: AdoptionMap,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    title: str = "adopt",
    online: bool = True,
    allow_unmapped_drops: bool = False,
) -> AdoptionPlan:
    """Introspect live catalog, validate `adoption`, and compile an assimilation plan."""
    target_schema = schema or pool._search_path or "public"
    managed = _adoption_schemas(target_schema, tables, schemas)
    live = await _introspect_managed(pool, target_schema, managed)
    extras = await introspect_catalog_extras(pool, target_schema, include_definitions=True)
    raw_desired = snapshot_from_tables(*tables, schema=target_schema)
    canon_desired = await canonicalize_snapshot_with_pg(pool, raw_desired)

    ops = build_adoption_ops(
        live,
        raw_desired,
        adoption,
        canonical_desired=canon_desired,
        allow_unmapped_drops=allow_unmapped_drops,
    )
    conversions = await introspect_serial_conversions(pool, live, adoption)
    ops = apply_serial_conversions(ops, conversions)
    impacts = detect_rename_impacts(adoption, live, extras, desired=raw_desired)
    plan = compile_plan(
        ops,
        schema=target_schema,
        title=title,
        online=online,
        target_snapshot=canon_desired,
        current_snapshot=live,
    )
    unmanaged_idx_count = sum(len(t.unmanaged_indexes) for t in live.tables.values())
    preserved = (
        len(extras.views)
        + len(extras.routines)
        + len(extras.triggers)
        + len(extras.rls_policies)
        + len(extras.extensions)
        + unmanaged_idx_count
    )
    return AdoptionPlan(
        plan=plan,
        adoption=adoption,
        impact_warnings=impacts,
        ignored_tables=adoption.ignore_tables,
        preserved_unmanaged_count=preserved,
    )


async def execute_plan_tx(plan: MigrationPlan, execute_sql: ExternalSqlExecutor) -> int:
    """Feed compiled transactional DDL steps into a caller's external TX (e.g. `psycopg3`)."""
    phases = split_plan_phases(plan)
    executed = 0
    for stmt in phases.transactional_sql:
        await execute_sql(stmt)
        executed += 1
    return executed


async def finalize_external(
    pool: Pool,
    plan: MigrationPlan,
    *,
    tables: Sequence[AnyTable],
    schema: str | None = None,
    ignore_tables: frozenset[str] = frozenset(),
    lease_seconds: int = 300,
) -> MigrationRecord:
    """Run post-commit online steps (`CONCURRENTLY`/`VALIDATE`) and record ledger state."""
    target_schema = schema or pool._search_path or "public"
    phases = split_plan_phases(plan)
    latest = await latest_applied(pool, target_schema=target_schema)
    parent_version = latest[0].version if latest is not None else None
    started = time.monotonic()

    migration_id = await acquire_running(
        pool,
        target_schema=target_schema,
        plan=plan,
        mode=MigrationModeEnum.VERSIONED,
        parent_version=parent_version,
        start_detail=f"Finalizing external migration {plan.slug} ({plan.title})",
        lease_seconds=lease_seconds,
    )
    try:
        step_idx = 0
        for step in phases.transactional_steps:
            await record_step(
                pool,
                migration_id=migration_id,
                step_index=step_idx,
                step=step,
                status=MigrationStatusEnum.APPLIED,
                duration_ms=0,
            )
            step_idx += 1

        for step in phases.post_commit_steps:
            t0 = time.monotonic()
            await execute_step(pool, step)
            dur = int((time.monotonic() - t0) * 1000)
            await record_step(
                pool,
                migration_id=migration_id,
                step_index=step_idx,
                step=step,
                status=MigrationStatusEnum.APPLIED,
                duration_ms=dur,
                event=(MigrationEventTypeEnum.STEP_OK, step.description),
            )
            step_idx += 1

        live_after = await introspect_schema(
            pool,
            target_schema,
            ignore_tables=ignore_tables,
            type_tables=type_tables(tables),
        )
        total_ms = int((time.monotonic() - started) * 1000)
        return await complete_migration(
            pool,
            migration_id=migration_id,
            snapshot=live_after,
            duration_ms=total_ms,
            detail=f"Finalized external migration ({step_idx} step(s))",
        )
    except BaseException as exc:
        total_ms = int((time.monotonic() - started) * 1000)
        await fail_migration(
            pool,
            migration_id=migration_id,
            duration_ms=total_ms,
            error_detail=str(exc),
        )
        raise


async def sync_identity_from_max(
    conn: Pool | Transaction,
    table: AnyTable,
    column: str,
    *,
    schema: str | None = None,
) -> int:
    """Compute `MAX(column) + 1` via typed ORM and emit `ALTER COLUMN ... RESTART WITH`."""
    target_schema = schema or (conn._search_path if isinstance(conn, Pool) else None) or "public"
    col_desc = table.__pg_columns__[column]
    row = await conn.one(select(table).columns(func("coalesce", func("max", col_desc), lit(0))))
    next_val = as_int(row[0]) + 1
    ddl = RustCompiledDdl.restart_identity(target_schema, table.__pg_table__, column, next_val)
    await conn._execute_ddl(ddl)
    return next_val


async def scaffold_from_db(  # noqa: PLR0913
    pool: Pool,
    *,
    schema: str | None = None,
    schemas: Sequence[str] | None = None,
    adoption: AdoptionMap | None = None,
    type_tables: frozenset[str] = frozenset(),
    ignore_tables: frozenset[str] = frozenset(),
    mode: ScaffoldMode = ScaffoldMode.ASSIMILATE,
    assimilate_enums: bool = False,
    modernize: bool = False,
    surrogate_pk: SurrogatePkType = SurrogatePkType.BIGINT,
    emit_app: bool = True,
    migrations_dir: Path | str | None = None,
) -> ScaffoldResult:
    """Introspect live PostgreSQL and scaffold assimilated `pgdorm` models plus an `AdoptionMap`."""
    _require_enum(mode, ScaffoldMode, param="mode")
    _require_enum(surrogate_pk, SurrogatePkType, param="surrogate_pk")
    target_schema = schema or pool._search_path or "public"
    managed = tuple(dict.fromkeys(schemas)) if schemas else (target_schema,)
    live = await _introspect_managed(pool, target_schema, managed)
    extras = await introspect_catalog_extras(pool, target_schema, include_definitions=True)
    req_exts = await discover_required_extensions(pool, managed)
    report = analyze_onboarding(live, extras, ignore_tables=ignore_tables)
    eff_adoption = (
        adoption
        if adoption is not None
        else suggest_adoption_map(
            live,
            candidates=report.type_table_candidates,
            type_tables=type_tables,
            ignore_tables=ignore_tables,
            enum_types=extras.pg_enums if assimilate_enums else frozendict(),
            mode=mode,
            modernize=modernize,
            surrogate_pk=surrogate_pk,
        )
    )
    cand_by_table = {c.table: c for c in report.type_table_candidates}
    tt_rows = await collect_type_table_rows(pool, target_schema, live, eff_adoption, cand_by_table)
    res = scaffold_models(
        live,
        adoption=eff_adoption,
        type_table_rows=tt_rows,
        mode=mode,
        emit_app=emit_app,
        required_extensions=req_exts,
    )
    recovered = recover_catalog_objects(target_schema, extras, migrations_dir)
    return replace(res, recovered_objects=recovered) if recovered else res
