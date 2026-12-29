# Everyday column edits (add, update, delete), baseline adoption, _pgdm ledger, and drift.

import asyncio
from datetime import date, time
from decimal import Decimal

import pgdorm as pgd
import pgdorm.migrate as pgdm
from _variants import replace_tables
from schema import DATABASE_URL, Code, Country, Dormitory, Money, Region, Room, RoomCategoryType

SCHEMA = "ex_mig_blueprints_and_sync"

# In a real app you edit models.py in place and run `pgdorm plan` / `pgdorm sync`.
# This self-contained script keeps each stage's Dormitory snapshot in memory so it runs in one file.
BASE_TABLES: tuple[pgd.AnyTable, ...] = (Region, RoomCategoryType, Dormitory, Room)


class MaintenanceNote(pgd.Table, schema="ops"):
    maintenance_note_id: pgd.Col[int] = pgd.pk()
    room_id: pgd.Col[int] = pgd.fk(Room, on_delete=pgd.enums.OnDelete.CASCADE)
    summary: pgd.Col[str] = pgd.col()


class AfterAdd:
    class Dormitory(pgd.Table, schema="core"):
        dormitory_id: pgd.Col[int] = pgd.pk()
        region_id: pgd.Col[int | None] = pgd.fk(
            Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
        )
        code: pgd.Col[Code] = pgd.col(unique=True)
        name: pgd.Col[str]
        city: pgd.Col[str]
        country: pgd.Col[Country]
        timezone: pgd.Col[str]
        check_in: pgd.Col[time] = pgd.col(default=time(15, 0))
        check_out: pgd.Col[time] = pgd.col(default=time(11, 0))
        city_tax: pgd.Col[Money] = pgd.col(default=Decimal("2.50"))
        opened_on: pgd.Col[date]
        quiet_hours: pgd.Col[bool] = pgd.col(default=True)


class AfterUpdate:
    class Dormitory(pgd.Table, schema="core"):
        dormitory_id: pgd.Col[int] = pgd.pk()
        region_id: pgd.Col[int | None] = pgd.fk(
            Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
        )
        code: pgd.Col[str] = pgd.col(unique=True)
        name: pgd.Col[str]
        city: pgd.Col[str]
        country: pgd.Col[Country]
        timezone: pgd.Col[str]
        check_in: pgd.Col[time] = pgd.col(default=time(15, 0))
        check_out: pgd.Col[time] = pgd.col(default=time(11, 0))
        city_tax: pgd.Col[Money] = pgd.col(default=Decimal("3.00"))
        opened_on: pgd.Col[date]
        quiet_hours: pgd.Col[bool] = pgd.col(default=True)


class AfterDrop:
    class Dormitory(pgd.Table, schema="core"):
        dormitory_id: pgd.Col[int] = pgd.pk()
        region_id: pgd.Col[int | None] = pgd.fk(
            Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
        )
        code: pgd.Col[str] = pgd.col(unique=True)
        name: pgd.Col[str]
        city: pgd.Col[str]
        country: pgd.Col[Country]
        timezone: pgd.Col[str]
        check_in: pgd.Col[time] = pgd.col(default=time(15, 0))
        check_out: pgd.Col[time] = pgd.col(default=time(11, 0))
        city_tax: pgd.Col[Money] = pgd.col(default=Decimal("3.00"))
        opened_on: pgd.Col[date]


class ScratchTempLog(pgd.Table, schema="ops"):
    scratch_temp_log_id: pgd.Col[int] = pgd.pk()
    note: pgd.Col[str] = pgd.col()


AFTER_ADD = replace_tables(BASE_TABLES, AfterAdd.Dormitory, MaintenanceNote)
AFTER_UPDATE = replace_tables(BASE_TABLES, AfterUpdate.Dormitory, MaintenanceNote)
AFTER_DROP = replace_tables(BASE_TABLES, AfterDrop.Dormitory, MaintenanceNote)


async def adopt_existing_schema(pool: pgd.Pool) -> None:
    # Existing app created its tables with pool.create_all() before turning on migrations.
    await pool.create_all(*BASE_TABLES)
    await pool.execute(
        pgd.insert(Dormitory).values(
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
    # Adopt existing tables into _pgdm without re-running DDL (`pgdorm baseline`).
    base = await pgdm.baseline_schema(pool, BASE_TABLES, title="adopt_existing")
    core_tables = (Region, RoomCategoryType, Dormitory)
    live = await pgdm.introspect_schema(pool, "core", type_tables=core_tables)
    canon = await pgdm.canonicalize_snapshot_with_pg(
        pool, pgdm.snapshot_from_tables(*core_tables, schema="core")
    )
    diff_ops = pgdm.diff_snapshots(live, canon)
    assert diff_ops == ()
    print(f"baseline={base.slug} mode={base.migration_mode_type_id.name} diff_ops={len(diff_ops)}")
    # => baseline=<UTC_VER>_adopt_existing mode=BASELINE diff_ops=0


async def add_column_and_table(pool: pgd.Pool) -> None:
    # Dry-run plan (`pgdorm plan`), then apply (`pgdorm sync --title "add_quiet_hours"`).
    plan = await pgdm.plan_migration(pool, AFTER_ADD, title="add_quiet_hours")
    print(f"add plan: ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => add plan: ops=['add_column', 'create_table'] hazards=0

    rec = await pgdm.sync_schema(pool, AFTER_ADD, title="add_quiet_hours")
    assert rec is not None
    # Golden rule: immediate re-plan is empty and sync_schema returns None.
    replan = await pgdm.plan_migration(pool, AFTER_ADD)
    noop = await pgdm.sync_schema(pool, AFTER_ADD, title="noop_check")
    is_idem = replan.is_empty and noop is None
    print(f"synced={rec.slug} parent={rec.parent_version} idempotent={is_idem}")
    # => synced=<UTC_VER>_add_quiet_hours parent=<UTC_VER> idempotent=True


async def update_columns(pool: pgd.Pool) -> None:
    # Widen VARCHAR(8) -> TEXT and update city_tax default (both metadata-only in PostgreSQL).
    plan = await pgdm.plan_migration(pool, AFTER_UPDATE, title="widen_code_and_tax")
    print(f"update plan: ops={[op.op_kind for op in plan.ops]} hazards={len(plan.hazards)}")
    # => update plan: ops=['alter_column_type', 'set_column_default'] hazards=0

    rec = await pgdm.sync_schema(pool, AFTER_UPDATE, title="widen_code_and_tax")
    assert rec is not None
    print(f"updated={rec.slug}")
    # => updated=<UTC_VER>_widen_code_and_tax


async def delete_column(pool: pgd.Pool) -> None:
    # Removing a column fails closed until you pass MigrationPolicy(allow_destructive=True).
    plan = await pgdm.plan_migration(pool, AFTER_DROP, title="drop_quiet_hours")
    levels = [h.level.name for h in plan.hazards]
    print(f"drop plan: ops={[op.op_kind for op in plan.ops]} hazards={levels}")
    # => drop plan: ops=['drop_column'] hazards=['DESTRUCTIVE']

    try:
        await pgdm.sync_schema(pool, AFTER_DROP, title="drop_quiet_hours")
    except pgdm.UnsafeMigrationError as exc:
        print(f"blocked drop: {exc.hazards[0].code}")
        # => blocked drop: drop_column

    rec = await pgdm.sync_schema(
        pool,
        AFTER_DROP,
        title="drop_quiet_hours",
        policy=pgdm.MigrationPolicy(allow_destructive=True),
    )
    assert rec is not None
    print(f"dropped={rec.slug}")
    # => dropped=<UTC_VER>_drop_quiet_hours


async def inspect_catalog_and_ledger(pool: pgd.Pool) -> None:
    # Read PostgreSQL's own pg_catalog with typed ORM models on a ReadPool (zero raw SQL!).
    ro = pool.read_only()
    rel_rows = await ro.all(
        pgd.select(pgdm.PgClass)
        .join(pgdm.PgNamespace)
        .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relkind == "r"))
        .order_by(pgdm.PgClass.relname.asc())
    )
    assert len(rel_rows) == 3
    print(f"catalog tables: {[r.relname for r in rel_rows]}")
    # => catalog tables: ['dormitory', 'region', 'room_category_type']

    # Inspect the self-hosted _pgdm ledger (`pgdorm migration history`).
    history = await pgdm.migration_history(pool)
    steps = await pgdm.migration_steps(pool, migration_record_id=history[-1].migration_record_id)
    events = await pgdm.migration_events(pool, migration_record_id=history[-1].migration_record_id)
    assert all(isinstance(s, pgdm.MigrationStepRecord) for s in steps)
    assert all(isinstance(e, pgdm.MigrationEventRecord) for e in events)
    assert any(e.migration_event_type_id == pgdm.MigrationEventType.COMPLETE for e in events)
    print(f"history: {[h.title for h in history]}")
    # => history: ['adopt_existing', 'add_quiet_hours', 'widen_code_and_tax', 'drop_quiet_hours']
    print(f"last migration steps: {[s.op_kind for s in steps]} ({len(events)} events)")
    # => last migration steps: ['drop_column'] (3 events)


async def detect_and_resolve_drift(pool: pgd.Pool) -> None:
    # Someone creates an out-of-band table directly in the schema behind the ledger's back!
    await pool.create_all(ScratchTempLog)

    report = await pgdm.check_drift(pool, tables=AFTER_DROP)
    items = [(d.kind, d.table) for d in report.items]
    print(f"drift: in_sync={report.in_sync} items={items}")
    # => drift: in_sync=False items=[('schema_hash_mismatch', ''), ('drop_table', 'scratch_temp_log')]

    # sync_schema refuses to overwrite a drifted schema unless you ignore it or pass allow_drift.
    try:
        await pgdm.sync_schema(pool, AFTER_DROP, title="blocked_by_drift")
    except pgdm.DriftError as exc:
        print(f"blocked by DriftError: {len(exc.report.items)} item(s)")
        # => blocked by DriftError: 2 item(s)

    # Option 1: isolate unmanaged/external tables with ignore_tables.
    ignored_report = await pgdm.check_drift(
        pool, tables=AFTER_DROP, ignore_tables=frozenset({"scratch_temp_log"})
    )
    print(f"with ignore_tables: in_sync={ignored_report.in_sync}")
    # => with ignore_tables: in_sync=True

    # Option 2: reconcile explicitly with MigrationPolicy(allow_drift=True, allow_destructive=True).
    cleaned = await pgdm.sync_schema(
        pool,
        AFTER_DROP,
        title="drop_scratch",
        policy=pgdm.MigrationPolicy(allow_drift=True, allow_destructive=True),
    )
    assert cleaned is not None
    final = await pgdm.check_drift(pool, tables=AFTER_DROP)
    print(f"reconciled={cleaned.slug} in_sync={final.in_sync}")
    # => reconciled=<UTC_VER>_drop_scratch in_sync=True


async def run(pool: pgd.Pool) -> None:
    await adopt_existing_schema(pool)
    await add_column_and_table(pool)
    await update_columns(pool)
    await delete_column(pool)
    await inspect_catalog_and_ledger(pool)
    await detect_and_resolve_drift(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgdm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
