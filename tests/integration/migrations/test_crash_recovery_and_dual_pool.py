"""Live PG + PgBouncer integration tests for crash recovery and DualPool migrations."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.runtime import DualPool
from pgdorm.testing import PgContainerInfo, SqlCoverageConfig, SqlCoverageRecorder, TestDB
from tests.test_support.dorm import Dormitory, Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def test_stale_running_lease_recovery_via_migration_app(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    m_add_col = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_region_summary",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="summary", pg_type="text", nullable=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m_add_col,))
    init_rec = await app.sync(pg_db, title="init_region")
    assert init_rec is not None
    assert type(init_rec).__name__ == "MigrationRecord"
    assert repr(init_rec).startswith("MigrationRecord(")

    stale_ver = pgdm.new_migration_version()
    stale_row = await pg_db.one(
        pgd.insert(pgdm.MigrationRecord)
        .values(
            pgdm.MigrationRecord(
                target_schema="core",
                version=stale_ver,
                title="crashed_runner",
                migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
                migration_status_type_id=pgdm.MigrationStatus.RUNNING,
                checksum=UUID(int=7),
                locked_by="crashed-pod:42",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
        .returning(pgdm.MigrationRecord)
    )

    # An unexpired RUNNING lease blocks MigrationApp.upgrade().
    with pytest.raises(pgdm.MigrationLockError):
        await app.upgrade(pg_db)

    # Once the lease expires, MigrationApp.upgrade() atomically marks it FAILED and applies cleanly.
    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=10))
        .where(pgdm.MigrationRecord.migration_record_id == stale_row.migration_record_id)
    )

    applied = await app.upgrade(pg_db)
    assert len(applied) == 1
    fresh = applied[0]
    assert fresh.version == m_add_col.version
    assert fresh.migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert fresh.locked_by is None
    assert fresh.lease_expires_at is None

    reclaimed = await pg_db.one(
        pgd.select(pgdm.MigrationRecord).where(
            pgdm.MigrationRecord.migration_record_id == stale_row.migration_record_id
        )
    )
    assert reclaimed.migration_status_type_id is pgdm.MigrationStatus.FAILED
    assert reclaimed.finished_at is not None
    assert reclaimed.error_detail == "Migration lease expired and was reclaimed"

    steps = await pgdm.migration_steps(pg_db, migration_record_id=fresh.migration_record_id)
    events = await pgdm.migration_events(pg_db, migration_record_id=fresh.migration_record_id)
    assert len(steps) == 1
    assert steps[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
    assert [e.migration_event_type_id for e in events] == [
        pgdm.MigrationEventType.START,
        pgdm.MigrationEventType.STEP_OK,
        pgdm.MigrationEventType.COMPLETE,
    ]

    live_snap = await pgdm.introspect_schema(pg_db, "core")
    assert "summary" in live_snap.tables["region"].column_map()


async def test_interrupted_concurrent_index_invalid_recovery(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    idx_name = "ix_region_name_uq"
    m_unique_idx = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="add_unique_region_name",
        ops=(
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name=idx_name, columns=("name",), unique=True),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m_unique_idx,))
    await app.sync(pg_db, title="init_region")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="R1", name="Savanna"),
                Region(code="R2", name="Savanna"),
            ],
        )
    )

    with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
        # Step 1: CREATE UNIQUE INDEX CONCURRENTLY fails on duplicates -> leaves an INVALID index.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await app.upgrade(pg_db)

        drift = await app.check_drift(pg_db)
        assert not drift.in_sync
        assert ("region", idx_name) in drift.invalid_indexes

        with pytest.raises(pgdm.DriftError) as drift_exc:
            await app.sync(pg_db, title="blocked_by_invalid_index")
        assert ("region", idx_name) in drift_exc.value.report.invalid_indexes

        # Step 2: deduplicate data and retry MigrationApp.upgrade() -> drops INVALID and rebuilds!
        await pg_db.execute(pgd.update(Region).set(name="Highlands").where(Region.code == "R2"))
        applied = await app.upgrade(pg_db)
        assert len(applied) == 1
        assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED

        indisvalid = await pg_db.scalar(
            pgd.select(pgm_catalog.PgIndex)
            .columns(pgm_catalog.PgIndex.indisvalid)
            .join(pgdm.PgClass, via=pgm_catalog.PgIndex.indexrelid)
            .join(pgdm.PgNamespace)
            .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relname == idx_name))
        )
        assert indisvalid is True
        assert (await app.check_drift(pg_db)).invalid_indexes == ()

        # Uniqueness is genuinely enforced by the rebuilt valid index.
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pg_db.execute(pgd.insert(Region).values(Region(code="R3", name="Savanna")))

        # Step 3: re-applying CreateIndex on an already-VALID index is an idempotent no-op.
        await pgdm.apply_ddl(pg_db, *m_unique_idx.ops, schema="core", online=True)
        still_valid = await pg_db.scalar(
            pgd.select(pgm_catalog.PgIndex)
            .columns(pgm_catalog.PgIndex.indisvalid)
            .join(pgdm.PgClass, via=pgm_catalog.PgIndex.indexrelid)
            .join(pgdm.PgNamespace)
            .where((pgdm.PgNamespace.nspname == "core") & (pgdm.PgClass.relname == idx_name))
        )
        assert still_valid is True

        # Step 4: Mode A sync(allow_drift=True) also cleans up a leftover INVALID index.
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="R4", name="Basin", parent_region_id=1))
        )
        await pg_db.execute(
            pgd.insert(Region).values(Region(code="R5", name="Delta", parent_region_id=1))
        )
        broken_parent_idx = "ix_region_parent_broken"
        with pytest.raises(pgd.errors.UniqueViolationError):
            await pgdm.apply_ddl(
                pg_db,
                pgdm.CreateIndex(
                    table="region",
                    index=pgdm.IndexSnapshot(
                        name=broken_parent_idx, columns=("parent_region_id",), unique=True
                    ),
                ),
                schema="core",
                online=True,
            )
        assert ("region", broken_parent_idx) in (await app.check_drift(pg_db)).invalid_indexes

        sync_rec = await app.sync(
            pg_db, title="recover_invalid_via_sync", policy=pgdm.MigrationPolicy(allow_drift=True)
        )
        assert sync_rec is not None
        assert sync_rec.migration_status_type_id is pgdm.MigrationStatus.APPLIED
        final_drift = await app.check_drift(pg_db)
        assert final_drift.in_sync
        assert final_drift.invalid_indexes == ()

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()


async def test_dual_pool_concurrent_migrations_and_tx_app_queries(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    db_name = pg_db.dsn.rsplit("/", 1)[1]
    direct_dsn = (
        f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}" if pg_info.admin_dsn else pg_db.dsn
    )

    m_evolve = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="dual_pool_online_ddl",
        ops=(
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="climate_zone", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_region_climate_zone", columns=("climate_zone",)),
            ),
            pgdm.CreateIndex(
                table="dormitory",
                index=pgdm.IndexSnapshot(name="ix_dormitory_opened_on", columns=("opened_on",)),
            ),
        ),
    )
    app = pgdm.MigrationApp(pgd.Registry(Region, Dormitory), migrations=(m_evolve,))

    async with await DualPool.connect(
        pg_db.dsn,
        direct_dsn,
        tx_max_size=4,
        direct_max_size=2,
    ) as dual:
        assert dual.tx.pool_mode is pgd.enums.PoolMode.TRANSACTION
        assert dual.direct.pool_mode is pgd.enums.PoolMode.DIRECT

        await dual.direct.create_schema("core", if_not_exists=True)
        init_rec = await app.sync(dual.direct, title="init_dual_dorm")
        assert init_rec is not None

        reg = await dual.tx.one(
            pgd.insert(Region).values(Region(code="DUAL", name="Dual Savanna")).returning(Region)
        )

        ddl_done = asyncio.Event()

        async def _run_admin_migrations() -> list[pgdm.MigrationRecord]:
            try:
                return await app.upgrade(dual.direct)
            finally:
                ddl_done.set()

        async def _run_tx_app_traffic() -> int:
            iterations = 0
            while not ddl_done.is_set() or iterations < 5:
                iterations += 1
                async with dual.tx.transaction() as tx:
                    await tx.execute(
                        pgd.insert(Dormitory).values(
                            Dormitory(
                                region_id=reg.region_id,
                                code=f"DORM-{iterations}",
                                name=f"Hall {iterations}",
                                city="Nairobi",
                                country="KE",
                                timezone="Africa/Nairobi",
                                opened_on=date(2026, 1, 1),
                            )
                        )
                    )
                    cnt = await tx.scalar(
                        pgd.select(Dormitory)
                        .columns(pgd.fn.count())
                        .where(Dormitory.region_id == reg.region_id)
                    )
                    assert cnt == iterations
                async with dual.tx.pipeline() as pipe:
                    h_reg = pipe.add(pgd.select(Region).where(Region.code == "DUAL"))
                    h_cnt = pipe.scalar(pgd.select(Dormitory).columns(pgd.fn.count()))
                assert h_reg.one().name == "Dual Savanna"
                assert h_cnt.scalar() == iterations
                if iterations >= 25:
                    break
            return iterations

        applied, tx_iters = await asyncio.gather(_run_admin_migrations(), _run_tx_app_traffic())
        assert len(applied) == 1
        assert applied[0].migration_status_type_id is pgdm.MigrationStatus.APPLIED
        assert tx_iters >= 5

        stats = dual.stats()
        assert stats.tx.queries_executed > 0
        assert stats.direct.queries_executed > 0

        hist = await pgdm.migration_history(dual.direct, schema="core")
        assert [r.title for r in hist] == ["init_dual_dorm", "dual_pool_online_ddl"]

        snap = await pgdm.introspect_schema(dual.direct, "core")
        assert "climate_zone" in snap.tables["region"].column_map()
        assert {i.name for i in snap.tables["region"].indexes if i.valid} >= {
            "ix_region_climate_zone"
        }
        assert {i.name for i in snap.tables["dormitory"].indexes if i.valid} >= {
            "ix_dormitory_opened_on"
        }

        total_dorms = await dual.tx.scalar(pgd.select(Dormitory).columns(pgd.fn.count()))
        assert total_dorms == tx_iters
