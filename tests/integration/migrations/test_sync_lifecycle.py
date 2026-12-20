from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
import pgdorm.migrate._plan as pgm_plan
from pgdorm.testing import (
    TestDB,
    normalize_sql_for_docs,
)
from tests.integration.migrations.schema import (
    Account,
    AccountV2,
    AuditLog,
    Order,
    OrderStatus,
    OrderStatusType,
    OrderStatusTypeV2,
    OrderV2,
)
from tests.test_support.dorm import (
    Dormitory,
    Rate,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    SecurityShift,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_sync_lifecycle_idempotency_and_online_v2_evolution(
    pg_db: TestDB,
    pg_snapshot: Any,
    request: pytest.FixtureRequest,
) -> None:
    v1_tables: tuple[pg.AnyTable, ...] = (
        OrderStatusType,
        Account,
        Order,
        Region,
        Dormitory,
        RoomCategoryType,
        Rate,
    )

    plan_v1 = await pgm.plan_migration(pg_db, v1_tables, title="initial")
    assert not plan_v1.is_empty
    assert not plan_v1.hazards
    assert pgm_plan.parse_migration_version(plan_v1.version) is not None

    rec1 = await pgm.sync_schema(pg_db, v1_tables, title="initial")
    assert isinstance(rec1, pgm.MigrationRecord)
    assert rec1.migration_status_type_id is pgm.MigrationStatus.APPLIED
    assert rec1.migration_mode_type_id is pgm.MigrationMode.SYNC
    assert rec1.title == "initial"
    assert rec1.slug.endswith("_initial")

    # Golden rule of diffing: immediate re-plan after sync must yield 0 ops!
    replan = await pgm.plan_migration(pg_db, v1_tables)
    assert replan.ops == ()
    assert await pgm.sync_schema(pg_db, v1_tables, title="noop") is None
    assert (await pgm.check_drift(pg_db, tables=v1_tables)).in_sync

    # Verify normalized `_pgdorm` ORM models return real slotted pg.Table rows directly!
    steps_v1 = await pgm.migration_steps(pg_db, migration_record_id=rec1.migration_record_id)
    events_v1 = await pgm.migration_events(pg_db, migration_record_id=rec1.migration_record_id)
    assert len(steps_v1) == len(plan_v1.steps)
    assert all(isinstance(s, pgm.MigrationStepRecord) for s in steps_v1)
    assert all(s.migration_status_type_id is pgm.MigrationStatus.APPLIED for s in steps_v1)
    assert all(isinstance(e, pgm.MigrationEventRecord) for e in events_v1)
    assert events_v1[0].migration_event_type_id is pgm.MigrationEventType.START
    assert events_v1[-1].migration_event_type_id is pgm.MigrationEventType.COMPLETE

    # Direct ORM JOIN across `_pgdorm` tables works out of the box!
    joined = await pg_db.all(
        pg.select(pgm.MigrationStepRecord)
        .columns(
            pgm.MigrationStepRecord.op_kind,
            pgm_exec.LockModeType.code,
            pgm_exec.HazardLevelType.code,
        )
        .join(pgm_exec.LockModeType)
        .join(pgm_exec.HazardLevelType)
        .where(pgm.MigrationStepRecord.migration_record_id == rec1.migration_record_id)
    )
    assert len(joined) == len(plan_v1.steps)

    # Self-hosted `_pgdorm` schema is itself 0-op idempotent & introspects in 2 pipelined RTTs!
    await pgm.ensure_pgdorm_schema(pg_db)
    async with pg_db.trace() as tr_introspect:
        pgdorm_live = await pgm.introspect_schema(
            pg_db,
            pgm_catalog.PGDORM_SCHEMA,
            type_tables=tuple(t for t in pgm_exec.PGDORM_LEDGER_TABLES if t.__pg_is_type_table__),
        )
    assert tr_introspect.rtts == 2
    pgdorm_desired = pgm.snapshot_from_tables(
        *pgm_exec.PGDORM_LEDGER_TABLES, schema=pgm_catalog.PGDORM_SCHEMA
    )
    assert pgm.diff_snapshots(pgdorm_live, pgdorm_desired) == ()

    # Seed v1 rows to prove additive online evolution preserves data.
    acc = await pg_db.one(
        pg.insert(Account)
        .values(Account(email="ada@example.com", full_name="Ada"))
        .returning(Account)
    )
    await pg_db.execute(
        pg.insert(Order).values(
            Order(
                account_id=acc.account_id,
                order_status_type_id=OrderStatus.OPEN,
                amount=Decimal("50.00"),
            )
        )
    )

    # Evolve v1 -> v2 online!
    v2_tables: tuple[pg.AnyTable, ...] = (
        OrderStatusTypeV2,
        AccountV2,
        OrderV2,
        AuditLog,
        Region,
        Dormitory,
        RoomCategoryType,
        Rate,
    )
    plan_v2 = await pgm.plan_migration(pg_db, v2_tables, title="v2_online")
    assert not plan_v2.has_destructive
    assert not plan_v2.has_breaking

    v2_sqls = [normalize_sql_for_docs(s.sql) for s in plan_v2.steps if s.sql]
    assert v2_sqls == pg_snapshot(name="v2_online_sql")

    uniq_idx = [s for s in plan_v2.steps if s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql]
    uniq_attach = [s for s in plan_v2.steps if s.sql and "UNIQUE USING INDEX" in s.sql]
    assert len(uniq_idx) == 1
    assert not uniq_idx[0].transactional
    assert len(uniq_attach) == 1
    assert uniq_attach[0].transactional

    chk_add = [
        i
        for i, s in enumerate(plan_v2.steps)
        if s.sql and "CHECK (" in s.sql and "NOT VALID" in s.sql
    ]
    chk_name = OrderV2.__pg_resolved_checks__[0].name
    assert chk_name is not None
    chk_val = [
        i
        for i, s in enumerate(plan_v2.steps)
        if s.sql and "VALIDATE CONSTRAINT" in s.sql and chk_name in s.sql
    ]
    assert len(chk_add) == 1
    assert len(chk_val) == 1
    assert chk_val[0] > chk_add[0]
    assert plan_v2.steps[chk_val[0]].separate_tx is True

    rec2 = await pgm.sync_schema(pg_db, v2_tables, title="v2_online")
    assert rec2 is not None
    assert rec2.parent_version == rec1.version
    assert (await pgm.plan_migration(pg_db, v2_tables)).ops == ()
    assert (await pgm.check_drift(pg_db, tables=v2_tables)).in_sync

    statuses = await pg_db.all(pg.select(OrderStatusTypeV2).order_by(OrderStatusTypeV2.pk.asc()))
    assert [s.code for s in statuses] == ["draft", "open", "shipped"]

    acc_v2 = await pg_db.one(pg.select(AccountV2).where(AccountV2.account_id == acc.account_id))
    assert acc_v2.updated_at is not None
    assert acc_v2.nickname is None

    stmt = pg.select(OrderV2).join(AccountV2).order_by(OrderV2.customer_order_id.asc())
    async with pg_db.trace() as tr:
        await pg_db.all(stmt)
    assert tr.rtts == 1
    assert await pg_db.explain(stmt, pg.ExplainOptions(disable_seqscan=True)) is not None


# ---------------------------------------------------------------------------
# Read-only `pg_catalog` ORM models (System tables as first-class pg.Table)
# ---------------------------------------------------------------------------


async def test_readonly_pg_catalog_system_tables_as_orm_models(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (OrderStatusType, Account, Order), title="init_catalog")

    # Query `pg_catalog.pg_namespace` directly via ReadPool -> hydrated slotted PgNamespace!
    ro = pg_db.read_only()
    ns = await ro.one(pg.select(pgm.PgNamespace).where(pgm.PgNamespace.nspname == pg_db.schema))
    assert isinstance(ns, pgm.PgNamespace)
    assert ns.nspname == pg_db.schema
    assert ns.oid > 0

    # ORM JOIN across `pg_class` -> `pg_namespace` (using declared FK, zero raw SQL!).
    rel_rows = await ro.all(
        pg.select(pgm.PgClass)
        .join(pgm.PgNamespace)
        .where((pgm.PgNamespace.nspname == pg_db.schema) & (pgm.PgClass.relkind == "r"))
        .order_by(pgm.PgClass.relname.asc())
    )
    assert [r.relname for r in rel_rows] == ["account", "customer_order", "order_status_type"]

    # Query PG 18 `pg_constraint` (`contype = 'n'` NOT NULL) & `pg_index` directly!
    nn_rows = await ro.all(
        pg.select(pgm_catalog.PgConstraint)
        .join(pgm.PgClass)
        .where(
            (pgm.PgClass.relnamespace == ns.oid)
            & (pgm.PgClass.relname == "account")
            & (pgm_catalog.PgConstraint.contype == "n")
        )
    )
    assert len(nn_rows) >= 4
    assert all(c.convalidated for c in nn_rows)

    # `read_only=True` tables reject both DML mutations AND DDL generation loudly!
    with pytest.raises(pg.UnsafeDmlError):
        pg.insert(pgm.PgClass)
    with pytest.raises(pg.UnsafeDmlError):
        pg.update(pgm.PgNamespace)
    with pytest.raises(pg.UnsafeDmlError):
        pg.delete(pgm_catalog.PgConstraint)
    with pytest.raises(pg.SchemaLintError):
        await pg_db.create_all(pgm.PgNamespace)

    # Passing read_only=True tables to snapshot_from_tables safely ignores them.
    snap = pgm.snapshot_from_tables(Account, pgm.PgClass, pgm.PgNamespace, schema=pg_db.schema)
    assert list(snap.tables) == ["account"]


# ---------------------------------------------------------------------------
# Scenarios 3 & 4: PG 18 Online NOT NULL (contype='n') + separate-tx boundary
# ---------------------------------------------------------------------------


async def test_three_way_drift_detection(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account")
    assert (await pgm.check_drift(pg_db, tables=(Account,))).in_sync

    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="account",
            column=pgm.ColumnSnapshot(name="rogue", pg_type="text", nullable=True),
        ),
    )
    report = await pgm.check_drift(pg_db, tables=(Account,))
    assert not report.in_sync
    assert any(item.table == "account" and item.kind == "add_column" for item in report.items)

    with pytest.raises(pgm.DriftError):
        await pgm.sync_schema(pg_db, (Account,), title="drift_blocked")

    await pgm.sync_schema(
        pg_db,
        (Account,),
        title="reconcile_drift",
        policy=pgm.MigrationPolicy(allow_drift=True, allow_destructive=True),
    )
    assert (await pgm.check_drift(pg_db, tables=(Account,))).in_sync


async def test_create_all_qualifies_fks_with_the_referenced_tables_schema(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region, Dormitory, RoomCategoryType, Room)
    dorm = await pg_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                code="BER",
                name="Berlin Dorm",
                city="Berlin",
                country="DE",
                timezone="Europe/Berlin",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    room = await pg_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.BUNK,
                max_guests=2,
            )
        )
        .returning(Room)
    )
    assert room.dormitory_id == dorm.dormitory_id

    # Transactional create_all rolls back earlier tables if a later table fails DDL
    class MigAtomicBad(pg.Table, schema="public"):
        mig_atomic_bad_id: pg.Col[int] = pg.pk()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(pg.func("nonexistent_fn", cls.mig_atomic_bad_id, returns=int) > 0),)

    with pytest.raises(pg.PostgresError):
        await pg_db.create_all(SecurityShift, MigAtomicBad)
    live = await pgm.introspect_schema(pg_db, "security")
    assert "security_shift" not in live.tables


async def test_one_sync_apply_has_a_pinned_round_trip_budget(pg_db: TestDB) -> None:
    await pgm.ensure_pgdorm_schema(pg_db)  # this pool now knows the ledger layout stamp
    pgm_catalog.clear_canon_cache()
    async with pg_db.trace() as tr:
        await pgm.sync_schema(pg_db, (Account,), title="init")
    # live introspection (1, empty schema) + latest applied (1) + fused canonicalization (1) +
    # lease, RUNNING row & START event (1) + BEGIN..DDL..ledger rows..COMMIT (1) +
    # after-introspection (2) + APPLIED row & COMPLETE event (1).
    assert tr.rtts == 8
    # The step row rides the same flush as the DDL it records, ending in COMMIT.
    (group,) = [
        [s.sql.split(" (")[0] for s in ev.statements]
        for ev in tr.events
        if any(s.sql.startswith("INSERT INTO _pgdorm.migration_step_record") for s in ev.statements)
    ]
    assert any(sql.startswith("CREATE TABLE") for sql in group)
    assert group[-1] == "COMMIT"

    # Second canonicalization & plan on unchanged tables hit the cache (0 canon RTTs).
    async with pg_db.trace() as tr_canon:
        await pgm.canonicalize_snapshot_with_pg(
            pg_db, pgm.snapshot_from_tables(Account, schema=pg_db.schema)
        )
    assert tr_canon.rtts == 0
    async with pg_db.trace() as tr_warm:
        replan = await pgm.plan_migration(pg_db, (Account,))
    assert replan.is_empty
    assert not any("_pgdorm_canon_" in s.sql for s in tr_warm.statements)


async def test_a_failing_group_commits_none_of_its_ledger_rows(pg_db: TestDB) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init")
    clash = pgm.Migration(
        version=pgm.new_migration_version(),
        title="duplicate_column",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="nickname", pg_type="text", nullable=True),
            ),
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="nickname", pg_type="text", nullable=True),
            ),
        ),
    )
    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [clash])

    failed = (await pgm.migration_history(pg_db))[-1]
    assert failed.migration_status_type_id is pgm.MigrationStatus.FAILED
    steps = await pgm.migration_steps(pg_db, migration_record_id=failed.migration_record_id)
    assert [s.migration_status_type_id for s in steps] == [pgm.MigrationStatus.FAILED]
    assert [s.step_index for s in steps] == [1]
    events = await pgm.migration_events(pg_db, migration_record_id=failed.migration_record_id)
    assert [e.migration_event_type_id for e in events] == [
        pgm.MigrationEventType.START,
        pgm.MigrationEventType.STEP_FAIL,
    ]
    assert "nickname" not in {
        c.name for c in (await pgm.introspect_schema(pg_db, pg_db.schema)).tables["account"].columns
    }
