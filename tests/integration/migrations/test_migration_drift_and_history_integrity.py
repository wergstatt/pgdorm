import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region, RoomCategoryType
from tests.test_support.onboarding import load_sql_schema


async def test_after_snapshot_hash_mismatch_does_not_persist_ddl_or_mark_applied(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    mig = pgm.Migration(
        version="20990101_000101",
        title="add_note_verified",
        ops=(
            pgm.AddColumn(
                table="region",
                column=pgm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
            ),
        ),
        after_snapshot_hash="0" * 64,
    )

    with pytest.raises(pgm.DriftError):
        await pgm.upgrade_schema(pg_db, [mig], schema="core")

    snap = await pgm.introspect_schema(pg_db, "core")
    hist = await pgm.migration_history(pg_db, schema="core")
    applied_versions = [
        r.version for r in hist if r.migration_status_type_id is pgm.MigrationStatus.APPLIED
    ]
    assert "note" not in [c.name for c in snap.tables["region"].columns]
    assert "20990101_000101" not in applied_versions


async def test_online_migration_preserves_dependency_order_across_concurrent_unique_and_fk(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region, Dormitory), title="init_core", schema="core")
    mig = pgm.Migration(
        version="20990101_000102",
        title="add_unique_then_fk",
        ops=(
            pgm.AddUnique(
                table="region",
                unique=pgm.UniqueSnapshot(name="uq_region_name", columns=("name",)),
            ),
            pgm.AddForeignKey(
                table="dormitory",
                fk=pgm.FkSnapshot(
                    name="fk_dormitory_region_name",
                    columns=("name",),
                    ref_schema="core",
                    ref_table="region",
                    ref_columns=("name",),
                ),
            ),
        ),
    )

    applied = await pgm.upgrade_schema(
        pg_db, [mig], schema="core", policy=pgm.MigrationPolicy(online=True)
    )
    assert [r.version for r in applied] == ["20990101_000102"]

    snap = await pgm.introspect_schema(pg_db, "core")
    assert any(u.name == "uq_region_name" for u in snap.tables["region"].unique_constraints)
    assert any(
        f.name == "fk_dormitory_region_name" and f.validated
        for f in snap.tables["dormitory"].foreign_keys
    )


async def test_drift_detection_catches_case_sensitive_string_literal_changes(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    mig = pgm.Migration(
        version="20990101_000103",
        title="add_upper_constraints",
        ops=(
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(name="ck_code_upper", expr_sql="code = 'ACTIVE'"),
            ),
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(
                    name="idx_region_active_name",
                    columns=("name",),
                    unique=True,
                    where_sql="code = 'ACTIVE'",
                ),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, [mig], schema="core")

    await pgm.apply_ddl(
        pg_db,
        pgm.DropConstraint(table="region", name="ck_code_upper"),
        pgm.AddCheck(
            table="region",
            check=pgm.CheckSnapshot(name="ck_code_upper", expr_sql="code = 'active'"),
        ),
        pgm.DropIndex(table="region", name="idx_region_active_name"),
        pgm.CreateIndex(
            table="region",
            index=pgm.IndexSnapshot(
                name="idx_region_active_name",
                columns=("name",),
                unique=True,
                where_sql="code = 'active'",
            ),
        ),
        schema="core",
        online=False,
    )

    report = await pgm.check_drift(pg_db, schema="core")
    assert not report.in_sync
    assert report.items


@pytest.mark.pg(">=19")
async def test_canonical_snapshot_hash_reflects_constraint_enforced_state(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    mig1 = pgm.Migration(
        version="20990101_000104",
        title="add_enforced_check",
        ops=(
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(
                    name="ck_code_nonempty",
                    expr_sql="length(code) > 0",
                    enforced=True,
                ),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, [mig1], schema="core")
    snap_enforced = await pgm.introspect_schema(pg_db, "core")

    await pgm.apply_ddl(
        pg_db,
        pgm.AlterConstraintEnforced(table=Region, name="ck_code_nonempty", enforced=False),
        schema="core",
    )
    snap_not_enforced = await pgm.introspect_schema(pg_db, "core")

    assert snap_enforced.tables["region"].checks[0].enforced is True
    assert snap_not_enforced.tables["region"].checks[0].enforced is False
    assert snap_enforced.canonical_hash() != snap_not_enforced.canonical_hash()


async def test_drift_detection_catches_wiped_type_table_rows(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (RoomCategoryType,), title="init_type_table", schema="core")
    load_sql_schema(pg_db, pg_info, 'TRUNCATE "core"."room_category_type";')

    assert await pg_db.all(pg.select(RoomCategoryType)) == []
    report = await pgm.check_drift(pg_db, schema="core", tables=(RoomCategoryType,))
    assert not report.in_sync
    assert report.items


async def test_drift_detection_catches_disabled_rls_and_dropped_policy(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    mig = pgm.Migration(
        version="20990101_000105",
        title="enable_rls_and_policy",
        ops=(
            pgm.EnableRls(table=Region, force=True),
            pgm.CreatePolicy(
                table=Region,
                name="tenant_region_iso",
                using=Region.code == pg.func("current_setting", "app.code", True, returns=str),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, [mig], schema="core")

    load_sql_schema(
        pg_db,
        pg_info,
        'ALTER TABLE "core"."region" DISABLE ROW LEVEL SECURITY;\n'
        'DROP POLICY tenant_region_iso ON "core"."region";\n',
    )

    report = await pgm.check_drift(pg_db, schema="core")
    assert not report.in_sync
    assert report.items


async def test_sync_schema_allow_drift_false_blocks_on_unvalidated_constraints(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    add_ck = pgm.Migration(
        version="20990101_000106",
        title="add_check",
        ops=(
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(
                    name="ck_region_code_nonempty",
                    expr_sql="length(code) > 0",
                ),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, [add_ck], schema="core")

    nv_plan = pgm.compile_plan(
        [
            pgm.DropConstraint(table="region", name="ck_region_code_nonempty"),
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(
                    name="ck_region_code_nonempty",
                    expr_sql="length(code) > 0",
                ),
            ),
        ],
        schema="core",
        online=True,
    )
    await pgm.execute_step(pg_db, nv_plan.steps[0])
    await pgm.execute_step(pg_db, nv_plan.steps[1])

    report = await pgm.check_drift(pg_db, schema="core", tables=(Region,))
    assert not report.in_sync
    assert report.unvalidated_constraints == (("region", "ck_region_code_nonempty"),)

    with pytest.raises(pgm.DriftError):
        await pgm.sync_schema(
            pg_db,
            (Region,),
            title="sync_under_unvalidated_drift",
            schema="core",
            policy=pgm.MigrationPolicy(allow_drift=False),
        )


async def test_baseline_schema_validates_as_of_after_snapshot_hash(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pg_db.create_all(Region)
    live = await pgm.introspect_schema(pg_db, "core", type_tables=())
    wrong = pgm.Migration(
        version="20990101_000200",
        title="baseline_mismatch",
        ops=(),
        after_snapshot_hash="0" * 64,
    )
    with pytest.raises(pgm.DriftError, match="Snapshot hash mismatch"):
        await pgm.baseline_schema(pg_db, (Region,), schema="core", as_of=wrong)

    matched = pgm.Migration(
        version="20990101_000201",
        title="baseline_match",
        ops=(),
        after_snapshot_hash=live.canonical_hash(),
    )
    rec = await pgm.baseline_schema(pg_db, (Region,), schema="core", as_of=matched)
    assert rec.version == matched.version
