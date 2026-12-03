# Catalog introspection, baseline adoption, declarative sync, _pgdorm ledger, and three-way drift.

import asyncio
from datetime import date, time
from decimal import Decimal

import pgdorm as pg
import pgdorm.migrate as pgm
from _variants import replace_tables
from schema import DATABASE_URL, Code, Country, Dormitory, Money, Region, Room, RoomCategoryType

SCHEMA = "ex_mig_blueprints_and_sync"

V1_TABLES: tuple[type[pg.Table], ...] = (Region, RoomCategoryType, Dormitory, Room)


class V2:
    class Dormitory(pg.Table):
        dormitory_id: pg.Col[int] = pg.pk(default=pg.identity())
        region_id: pg.Col[int | None] = pg.fk(Region, default=None)
        code: pg.Col[Code] = pg.col(unique=True)
        name: pg.Col[str]
        city: pg.Col[str]
        country: pg.Col[Country]
        timezone: pg.Col[str]
        check_in: pg.Col[time] = pg.col(default=time(15, 0))
        check_out: pg.Col[time] = pg.col(default=time(11, 0))
        city_tax: pg.Col[Money] = pg.col(default=Decimal("2.50"))
        opened_on: pg.Col[date]
        quiet_hours: pg.Col[bool] = pg.col(default=True)


class MaintenanceNote(pg.Table):
    maintenance_note_id: pg.Col[int] = pg.pk(default=pg.identity())
    room_id: pg.Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    summary: pg.Col[str] = pg.col()


class ScratchTempLog(pg.Table):
    scratch_temp_log_id: pg.Col[int] = pg.pk(default=pg.identity())
    note: pg.Col[str] = pg.col()


V2_TABLES: tuple[type[pg.Table], ...] = replace_tables(V1_TABLES, V2.Dormitory, MaintenanceNote)


async def adopt_and_inspect_catalog(pool: pg.Pool) -> None:
    # Existing app created V1 Dormitory tables with pool.create_all() before turning on migrations.
    await pool.create_all(*V1_TABLES)
    await pool.execute(
        pg.insert(Dormitory).values(
            Dormitory(
                code="LIS-01",
                name="Tagus House",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2024, 5, 1),
            )
        )
    )

    # Read PostgreSQL's own pg_catalog with typed ORM models on a ReadPool (zero raw SQL!).
    (schema_name,) = await pool.one(pg.select_expr(pg.func("current_schema")))
    assert isinstance(schema_name, str)
    ro = pool.read_only()
    rel_rows = await ro.all(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == schema_name) & (pgm.PgClass.relkind == "r"))
        .order_by(pgm.PgClass.relname.asc())
    )
    print(f"catalog tables: {[r.relname for r in rel_rows]}")
    # => catalog tables: ['dormitory', 'region', 'room', 'room_category_type']

    # Adopt the existing schema into _pgdorm without re-running DDL.
    base = await pgm.baseline_schema(pool, V1_TABLES, version="0000_baseline", name="adopt_v1")
    live = await pgm.introspect_schema(pool, schema_name)
    desired = pgm.snapshot_from_tables(*V1_TABLES, schema=schema_name)
    canon = await pgm.canonicalize_snapshot_with_pg(pool, desired)
    diff_ops = pgm.diff_snapshots(live, canon)
    print(f"baseline={base.version} mode={base.migration_mode_id.name} diff_ops={len(diff_ops)}")
    # => baseline=0000_baseline mode=BASELINE diff_ops=1


async def declarative_sync_and_ledger(pool: pg.Pool) -> None:
    # Dry-run plan before touching PostgreSQL.
    plan = await pgm.plan_migration(pool, V2_TABLES, version="0001_add_notes", name="add_notes")
    print(f"planned ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => planned ops=['create_table', 'add_column'] hazards=0

    rec = await pgm.sync_schema(pool, V2_TABLES, version="0001_add_notes", name="add_notes")
    assert rec is not None
    # Golden rule: immediate re-plan is empty and sync_schema returns None.
    replan = await pgm.plan_migration(pool, V2_TABLES)
    noop = await pgm.sync_schema(pool, V2_TABLES)
    is_idem = replan.is_empty and noop is None
    print(f"synced={rec.version} parent={rec.parent_version} idempotent={is_idem}")
    # => synced=0001_add_notes parent=0000_baseline idempotent=True

    # Inspect the self-hosted _pgdorm ledger via helper functions!
    history = await pgm.migration_history(pool)
    steps = await pgm.migration_steps(pool, migration_id=rec.migration_id)
    events = await pgm.migration_events(pool, migration_id=rec.migration_id)
    print(f"ledger history: {[h.version for h in history]}")
    # => ledger history: ['0000_baseline', '0001_add_notes']
    print(f"ledger steps: {[s.op_kind for s in steps]} ({len(events)} events)")
    # => ledger steps: ['create_table', 'create_table', 'add_column'] (5 events)


async def detect_and_resolve_drift(pool: pg.Pool) -> None:
    # Someone creates an out-of-band table directly in the schema behind the ledger's back!
    await pool.create_all(ScratchTempLog)

    report = await pgm.check_drift(pool, tables=V2_TABLES)
    items = [(d.kind, d.table) for d in report.items]
    print(f"drift: in_sync={report.in_sync} items={items}")
    # => drift: in_sync=False items=[('create_table', 'scratch_temp_log')]

    # sync_schema refuses to overwrite a drifted schema unless you ignore it or pass allow_drift.
    try:
        await pgm.sync_schema(pool, V2_TABLES, version="0002_blocked")
    except pgm.DriftError as exc:
        print(f"blocked by DriftError: {len(exc.report.items)} item(s)")
        # => blocked by DriftError: 1 item(s)

    # Option 1: isolate unmanaged/external tables with ignore_tables.
    ignored_report = await pgm.check_drift(
        pool, tables=V2_TABLES, ignore_tables=frozenset({"scratch_temp_log"})
    )
    print(f"with ignore_tables: in_sync={ignored_report.in_sync}")
    # => with ignore_tables: in_sync=True

    # Option 2: reconcile explicitly with allow_drift=True + allow_destructive=True.
    cleaned = await pgm.sync_schema(
        pool,
        V2_TABLES,
        version="0002_reconcile",
        name="drop_scratch",
        allow_drift=True,
        allow_destructive=True,
    )
    assert cleaned is not None
    final = await pgm.check_drift(pool, tables=V2_TABLES)
    print(f"reconciled={cleaned.version} in_sync={final.in_sync}")
    # => reconciled=0002_reconcile in_sync=True


async def run(pool: pg.Pool) -> None:
    await adopt_and_inspect_catalog(pool)
    await declarative_sync_and_ledger(pool)
    await detect_and_resolve_drift(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
