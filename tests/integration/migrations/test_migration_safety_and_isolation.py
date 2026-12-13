from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region, RoomCategoryType
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql


async def test_programmable_ops_reject_arbitrary_raw_sql_and_enforce_hazards(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    await pg_db.execute(pg.insert(Region).values(Region(code="EU", name="Europe")))

    mig = pgm.Migration(
        version="20990101_000001",
        title="add_helper_routine",
        ops=(
            pgm.CreateOrReplaceFunction(
                schema="core",
                name="region_helper",
                definition='DELETE FROM "core"."region"',
            ),
        ),
    )
    with pytest.raises((ValueError, pgm.MigrationError, pgm.UnsafeMigrationError)):
        await pgm.upgrade_schema(
            pg_db,
            [mig],
            schema="core",
            allow_destructive=False,
            allow_breaking=False,
        )

    remaining = await pg_db.all(pg.select(Region))
    assert len(remaining) == 1


async def test_apply_ddl_rejects_multi_statement_payloads_in_index_opclass_and_check(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    await pg_db.execute(pg.insert(Region).values(Region(code="NA", name="North America")))

    with pytest.raises((ValueError, pgm.MigrationError, pg.PostgresError)):
        await pgm.apply_ddl(
            pg_db,
            pgm.CreateIndex(
                table="region",
                index=pgm.IndexSnapshot(
                    name="idx_region_name_expr",
                    columns=("name",),
                    opclass='text_pattern_ops); DELETE FROM "core"."region"; --',
                ),
            ),
            schema="core",
            online=False,
        )

    assert len(await pg_db.all(pg.select(Region))) == 1

    with pytest.raises((ValueError, pgm.MigrationError, pg.PostgresError)):
        await pgm.apply_ddl(
            pg_db,
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(
                    name="ck_region_expr",
                    expr_sql='true); DELETE FROM "core"."region"; --',
                ),
            ),
            schema="core",
            online=False,
        )

    assert len(await pg_db.all(pg.select(Region))) == 1


async def test_upgrade_schema_rejects_reserved_pgdorm_target_schema(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")

    mig = pgm.Migration(
        version="20990101_000002",
        title="alter_internal_ledger",
        ops=(
            pgm.AddColumn(
                table="migration",
                column=pgm.ColumnSnapshot(name="extra_meta", pg_type="text", nullable=True),
            ),
        ),
    )
    with pytest.raises((ValueError, pg.SchemaLintError, pgm.MigrationError)):
        await pgm.upgrade_schema(pg_db, [mig], schema="_pgdorm")

    ledger_snap = await pgm.introspect_schema(pg_db, "_pgdorm")
    col_names = [c.name for c in ledger_snap.tables["migration"].columns]
    assert "extra_meta" not in col_names


async def test_multi_schema_same_table_name_mutation_targets_only_intended_schema(
    pg_db: TestDB,
) -> None:
    s1, s2 = "tenant_a", "tenant_b"
    await pgm.apply_ddl(pg_db, pgm.CreateSchema(schema=s1), pgm.CreateSchema(schema=s2))
    base_cols = (
        pgm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True, identity=True),
        pgm.ColumnSnapshot(name="code", pg_type="text"),
        pgm.ColumnSnapshot(name="extra_note", pg_type="text", nullable=True),
    )
    t1 = pgm.TableSnapshot(name="region", schema=s1, columns=base_cols)
    t2 = pgm.TableSnapshot(name="region", schema=s2, columns=base_cols)
    await pgm.apply_ddl(pg_db, pgm.CreateTable(table=t1), pgm.CreateTable(table=t2), schema=s1)

    cur = pgm.SchemaSnapshot(
        schema=s1,
        schemas=(s1, s2),
        tables={f"{s1}.region": t1, f"{s2}.region": t2},
    )
    t1_trimmed = replace(t1, columns=base_cols[:2])
    des = pgm.SchemaSnapshot(
        schema=s1,
        schemas=(s1, s2),
        tables={f"{s1}.region": t1_trimmed, f"{s2}.region": t2},
    )

    ops = pgm.diff_snapshots(cur, des)
    plan = pgm.compile_plan(ops, schema=s1, current_snapshot=cur, target_snapshot=des)
    for step in plan.steps:
        await pgm.execute_step(pg_db, step)

    snap_a = await pgm.introspect_schema(pg_db, s1)
    snap_b = await pgm.introspect_schema(pg_db, s2)
    assert [c.name for c in snap_a.tables["region"].columns] == ["region_id", "code"]
    assert [c.name for c in snap_b.tables["region"].columns] == ["region_id", "code", "extra_note"]


async def test_hazard_gates_block_integrity_and_durability_downgrades(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region, Dormitory, RoomCategoryType), title="init", schema="core")
    add_ck = pgm.Migration(
        version="20990101_000010",
        title="add_region_code_check",
        ops=(
            pgm.AddCheck(
                table="region",
                check=pgm.CheckSnapshot(
                    name="ck_region_code_len",
                    expr_sql="length(code) > 0",
                    enforced=True,
                ),
            ),
        ),
    )
    await pgm.upgrade_schema(pg_db, [add_ck], schema="core")

    snap = await pgm.introspect_schema(pg_db, "core")
    fk_name = snap.tables["dormitory"].foreign_keys[0].name
    unlogged_snap = replace(
        snap,
        tables={
            **snap.tables,
            "dormitory": replace(snap.tables["dormitory"], unlogged=True),
        },
    )
    unlogged_ops = pgm.diff_snapshots(snap, unlogged_snap)

    unsafe_ops: tuple[tuple[str, tuple[pgm.MigrationOp, ...]], ...] = (
        ("drop_fk_default_kind", (pgm.DropConstraint(table="dormitory", name=fk_name),)),
        (
            "drop_check_constraint",
            (
                pgm.DropConstraint(
                    table="region",
                    name="ck_region_code_len",
                    constraint_kind=pgm.enums.ConstraintKind.CHECK,
                ),
            ),
        ),
        (
            "disable_check_enforced",
            (
                pgm.AlterConstraintEnforced(
                    table="region",
                    name="ck_region_code_len",
                    enforced=False,
                ),
            ),
        ),
        (
            "prune_type_table_rows",
            (
                pgm.SyncTypeTable(
                    table="room_category_type",
                    pk_column="room_category_type_id",
                    pk_pg_type="integer",
                    seeds=(("1", "standard"),),
                    prune=True,
                ),
            ),
        ),
        ("downgrade_to_unlogged", unlogged_ops),
    )

    for idx, (label, ops) in enumerate(unsafe_ops, start=11):
        mig = pgm.Migration(version=f"20990101_0000{idx}", title=label, ops=ops)
        with pytest.raises(pgm.UnsafeMigrationError):
            await pgm.upgrade_schema(
                pg_db,
                [add_ck, mig],
                schema="core",
                allow_destructive=False,
                allow_breaking=False,
            )


def _sql_files_outside(root: Path, boundary: Path) -> list[Path]:
    resolved_boundary = boundary.resolve()
    return [
        p.resolve()
        for p in root.rglob("*.sql")
        if not p.resolve().is_relative_to(resolved_boundary)
    ]


async def test_object_mirror_and_scaffold_reject_path_traversal_in_pg_identifiers(
    pg_db: TestDB,
    tmp_path: Path,
) -> None:
    sch = "mirror_scope"
    await pgm.apply_ddl(
        pg_db,
        pgm.CreateSchema(schema=sch),
        pgm.CreateOrReplaceView(
            schema=sch,
            name="../../../../escaped_view",
            definition="SELECT 1 AS val",
        ),
        schema=sch,
    )
    mig_dir = tmp_path / "nested" / "migrations"
    mig_dir.mkdir(parents=True)

    await pgm.scaffold_from_db(
        pg_db, schema=sch, options=pgm.ScaffoldOptions(migrations_dir=mig_dir)
    )
    assert _sql_files_outside(tmp_path, mig_dir) == []


async def test_ledger_history_steps_and_events_isolate_rows_by_target_schema(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    rec_core = await pgm.sync_schema(pg_db, (Region,), title="init_core_region", schema="core")
    assert rec_core is not None

    other_schema = pg_db.schema
    other_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="init_other_schema",
        ops=(
            pgm.CreateTable(
                table=pgm.TableSnapshot(
                    name="region",
                    schema=other_schema,
                    columns=(
                        pgm.ColumnSnapshot(
                            name="region_id", pg_type="bigint", primary_key=True, identity=True
                        ),
                        pgm.ColumnSnapshot(name="code", pg_type="text"),
                    ),
                )
            ),
        ),
    )
    applied_other = await pgm.upgrade_schema(pg_db, [other_mig], schema=other_schema)
    assert len(applied_other) == 1

    core_history = await pgm.migration_history(pg_db, schema="core")
    assert [r.target_schema for r in core_history] == ["core"]
    core_ids = {r.migration_id for r in core_history}

    core_steps = await pgm.migration_steps(pg_db, schema="core")
    assert core_steps
    assert all(s.migration_id in core_ids for s in core_steps)

    core_events = await pgm.migration_events(pg_db, schema="core")
    assert core_events
    assert all(e.migration_id in core_ids for e in core_events)


async def test_baseline_schema_succeeds_after_failed_migration_attempt(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pg_db.create_all(Region)

    bad_mig = pgm.Migration(
        version=pgm.new_migration_version(),
        title="failed_before_baseline",
        ops=(pgm.DropColumn(table="nonexistent_region_tbl", column="x"),),
    )
    with pytest.raises(pg.PostgresError):
        await pgm.upgrade_schema(pg_db, [bad_mig], schema="core", allow_destructive=True)

    base = await pgm.baseline_schema(pg_db, (Region,), schema="core", title="adopt_after_fail")
    assert base.migration_status_type_id is pgm.MigrationStatus.APPLIED
    hist = await pgm.migration_history(pg_db, schema="core")
    assert [h.migration_status_type_id for h in hist] == [
        pgm.MigrationStatus.FAILED,
        pgm.MigrationStatus.APPLIED,
    ]


async def test_introspect_and_audit_handle_rules_dropped_columns_and_cross_schema_enums(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region_audit", schema="core")
    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="region",
            column=pgm.ColumnSnapshot(name="legacy_note", pg_type="text", nullable=True),
        ),
        pgm.DropColumn(table="region", column="legacy_note"),
        schema="core",
    )
    load_sql_schema(
        pg_db,
        pg_info,
        clean_sql(
            f"""
            CREATE TYPE core.region_tier AS ENUM ('primary', 'secondary');
            CREATE TYPE "{pg_db.schema}".unrelated_mood AS ENUM ('calm', 'sleepy');
            CREATE RULE region_noop_rule AS ON INSERT TO core.region
                DO ALSO UPDATE core.region SET name = name WHERE false;
            """
        ),
    )

    live = await pgm.introspect_schema(pg_db, "core")
    assert live.view_dependencies == ()
    assert "legacy_note" not in {c.name for c in live.tables["region"].columns}

    report = await pgm.audit_schema(pg_db, schema="core")
    assert report.schema == "core"
