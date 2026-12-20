"""Live PG 19 tests for offline incremental render chain and SnapshotTables RunPython backfills."""

from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategoryType

pytestmark = pytest.mark.integration


async def test_offline_rendered_chain_and_historical_table_run_python_backfill_live(
    pg_db: TestDB,
    tmp_path: Path,
) -> None:
    for sch in ("ops", "core"):
        await pg_db.drop_schema(sch, cascade=True)

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()

    # Step 1 (offline): v1 creates Region with a `label_note` column (simulated historical schema).
    reg_v1 = pgm.snapshot_from_tables(Region, schema="core").tables["region"]
    reg_v1_with_legacy = pgm.TableSnapshot(
        name=reg_v1.name,
        schema="core",
        columns=(
            *reg_v1.columns,
            pgm.ColumnSnapshot(name="legacy_tag", pg_type="text", nullable=True),
            pgm.ColumnSnapshot(
                name="meta",
                pg_type="jsonb",
                nullable=False,
                default_sql="'{}'::jsonb",
            ),
        ),
        primary_key_columns=reg_v1.primary_key_columns,
        primary_key_name=reg_v1.primary_key_name,
        unique_constraints=reg_v1.unique_constraints,
        checks=reg_v1.checks,
        indexes=reg_v1.indexes,
    )
    m1_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="core", tables={}),
        pgm.SchemaSnapshot(schema="core", schemas=("core",), tables={"region": reg_v1_with_legacy}),
    )
    p1 = pgm.compile_plan(m1_ops, schema="core", version="20261210_000001", title="v1_region")
    m1 = pgm.Migration(version=p1.version, title=p1.title, ops=p1.ops)
    (mig_dir / f"{p1.slug}.py").write_text(pgm.render_python_migration(p1), encoding="utf-8")

    # Step 2 (RunPython backfill using frozen SnapshotTables — ZERO imports of live models!):
    # Even though Step 3 will later DROP `legacy_tag` and `meta`, m2 remains 100% self-contained!
    hist_v1 = pgm.SnapshotTables.from_migrations((m1,), schema="core")
    RegionV1 = hist_v1["region"]

    async def _seed_and_backfill_regions(tx: pg.Transaction) -> None:
        await tx.execute(
            pg.insert_many(
                RegionV1,
                [
                    {"code": "SAV", "name": "savanna", "legacy_tag": "north", "meta": {"tier": 1}},
                    {"code": "FOR", "name": "forest", "legacy_tag": "south", "meta": {"tier": 2}},
                ],
                by_name=True,
            )
        )
        c_code = hist_v1.col("region", "code")
        c_tag = hist_v1.col("region", "legacy_tag")
        c_meta = hist_v1.col("region", "meta")
        rows = await tx.all(pg.select(RegionV1).columns(c_code, c_tag, c_meta).order_by(c_code))
        assert len(rows) == 2
        assert tuple(rows[0]) == ("FOR", "south", {"tier": 2})
        assert tuple(rows[1]) == ("SAV", "north", {"tier": 1})

        # Typed UPDATE using historical Table columns (zero raw SQL)
        await tx.execute(pg.update(RegionV1).set(name="Savanna Prime").where(c_tag == "north"))

    m2 = pgm.Migration(
        version="20261210_000002",
        title="backfill_regions",
        ops=(pgm.RunPython(name="seed_and_backfill_regions", fn=_seed_and_backfill_regions),),
    )

    # Step 3 (offline incremental diff): replay (m1, m2) -> current models (Region, Dormitory, Room)
    # Automatically drops `legacy_tag` & `meta` and adds `dormitory` + `room`!
    app_v3 = pgm.MigrationApp(
        pg.Registry(Region, Dormitory, RoomCategoryType, Room),
        schemas=("core", "ops"),
        schema="core",
        migrations=(m1, m2),
    )
    p3 = app_v3.plan_offline(title="v3_converge_models")
    m3 = pgm.Migration(version="20261210_000003", title=p3.title, ops=p3.ops)

    # Apply full chain (m1 -> m2 -> m3) from scratch on live PG 19!
    applied = await pgm.upgrade_schema(
        pg_db,
        (m1, m2, m3),
        schema="core",
        schemas=("core", "ops"),
        policy=pgm.MigrationPolicy(allow_destructive=True, allow_breaking=True),
    )
    assert [r.version for r in applied] == [m1.version, m2.version, m3.version]

    # Backfilled data survived the schema evolution and live PG matches current models with 0 drift!
    live_regions = await pg_db.all(pg.select(Region).order_by(Region.code))
    assert [(r.code, r.name) for r in live_regions] == [("FOR", "forest"), ("SAV", "Savanna Prime")]

    follow_up = await pgm.plan_migration(
        pg_db,
        pg.Registry(Region, Dormitory, RoomCategoryType, Room),
        schema="core",
        schemas=("core", "ops"),
    )
    assert follow_up.is_empty
