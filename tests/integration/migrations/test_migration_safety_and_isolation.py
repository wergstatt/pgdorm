from dataclasses import replace

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Dormitory, Region, RoomCategoryType
from tests.test_support.onboarding import load_sql_schema
from tests.test_support.sql import clean_sql


async def test_apply_ddl_rejects_multi_statement_payloads_in_index_opclass_and_check(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    await pg_db.execute(pgd.insert(Region).values(Region(code="NA", name="North America")))

    with pytest.raises((ValueError, pgdm.MigrationError, pgd.errors.PostgresError)):
        await pgdm.apply_ddl(
            pg_db,
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(
                    name="idx_region_name_expr",
                    columns=("name",),
                    opclasses=('text_pattern_ops); DELETE FROM "core"."region"; --',),
                ),
            ),
            schema="core",
            online=False,
        )

    assert len(await pg_db.all(pgd.select(Region))) == 1

    with pytest.raises((ValueError, pgdm.MigrationError, pgd.errors.PostgresError)):
        await pgdm.apply_ddl(
            pg_db,
            pgdm.AddCheck(
                table="region",
                check=pgdm.CheckSnapshot(
                    name="ck_region_expr",
                    expr_sql='true); DELETE FROM "core"."region"; --',
                ),
            ),
            schema="core",
            online=False,
        )

    assert len(await pg_db.all(pgd.select(Region))) == 1


async def test_upgrade_schema_rejects_reserved_pgdorm_target_schema(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")

    mig = pgdm.Migration(
        version="20990101_000002",
        title="alter_internal_ledger",
        ops=(
            pgdm.AddColumn(
                table="migration_record",
                column=pgdm.ColumnSnapshot(name="extra_meta", pg_type="text", nullable=True),
            ),
        ),
    )
    with pytest.raises((ValueError, pgd.errors.SchemaLintError, pgdm.MigrationError)):
        await pgdm.upgrade_schema(pg_db, [mig], schema="_pgdm")
    with pytest.raises((ValueError, pgd.errors.SchemaLintError, pgdm.MigrationError)):
        await pgdm.upgrade_schema(pg_db, [mig], schema="_pgdm")

    ledger_snap = await pgdm.introspect_schema(pg_db, "_pgdm")
    col_names = [c.name for c in ledger_snap.tables["migration_record"].columns]
    assert "extra_meta" not in col_names


async def test_multi_schema_same_table_name_mutation_targets_only_intended_schema(
    pg_db: TestDB,
) -> None:
    s1, s2 = "tenant_a", "tenant_b"
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema=s1), pgdm.CreateSchema(schema=s2))
    base_cols = (
        pgdm.ColumnSnapshot(name="region_id", pg_type="bigint", primary_key=True, identity=True),
        pgdm.ColumnSnapshot(name="code", pg_type="text"),
        pgdm.ColumnSnapshot(name="extra_note", pg_type="text", nullable=True),
    )
    t1 = pgdm.TableSnapshot(name="region", schema=s1, columns=base_cols)
    t2 = pgdm.TableSnapshot(name="region", schema=s2, columns=base_cols)
    await pgdm.apply_ddl(pg_db, pgdm.CreateTable(table=t1), pgdm.CreateTable(table=t2), schema=s1)

    cur = pgdm.SchemaSnapshot(
        schema=s1,
        schemas=(s1, s2),
        tables={f"{s1}.region": t1, f"{s2}.region": t2},
    )
    t1_trimmed = replace(t1, columns=base_cols[:2])
    des = pgdm.SchemaSnapshot(
        schema=s1,
        schemas=(s1, s2),
        tables={f"{s1}.region": t1_trimmed, f"{s2}.region": t2},
    )

    ops = pgdm.diff_snapshots(cur, des)
    plan = pgdm.compile_plan(ops, schema=s1, current_snapshot=cur, target_snapshot=des)
    for step in plan.steps:
        await pgdm.execute_step(pg_db, step)

    snap_a = await pgdm.introspect_schema(pg_db, s1)
    snap_b = await pgdm.introspect_schema(pg_db, s2)
    assert [c.name for c in snap_a.tables["region"].columns] == ["region_id", "code"]
    assert [c.name for c in snap_b.tables["region"].columns] == ["region_id", "code", "extra_note"]


async def test_hazard_gates_block_integrity_and_durability_downgrades(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(
        pg_db, (Region, Dormitory, RoomCategoryType), title="init", schema="core"
    )
    add_ck = pgdm.Migration(
        version="20990101_000010",
        title="add_region_code_check",
        ops=(
            pgdm.AddCheck(
                table="region",
                check=pgdm.CheckSnapshot(
                    name="ck_region_code_len",
                    expr_sql="length(code) > 0",
                    enforced=True,
                ),
            ),
        ),
    )
    await pgdm.upgrade_schema(pg_db, [add_ck], schema="core")

    snap = await pgdm.introspect_schema(pg_db, "core")
    fk_name = snap.tables["dormitory"].foreign_keys[0].name

    unsafe_ops: tuple[tuple[str, tuple[pgdm.MigrationOp, ...]], ...] = (
        ("drop_fk_default_kind", (pgdm.DropConstraint(table="dormitory", name=fk_name),)),
        (
            "drop_check_constraint",
            (
                pgdm.DropConstraint(
                    table="region",
                    name="ck_region_code_len",
                    constraint_kind=pgdm.enums.ConstraintKind.CHECK,
                ),
            ),
        ),
        (
            "disable_check_enforced",
            (
                pgdm.AlterConstraintEnforced(
                    table=Region,
                    name="ck_region_code_len",
                    enforced=False,
                ),
            ),
        ),
        (
            "prune_type_table_rows",
            (
                pgdm.SyncTypeTable(
                    table="room_category_type",
                    pk_column="room_category_type_id",
                    pk_pg_type="integer",
                    seeds=(("1", "standard"),),
                    prune=True,
                ),
            ),
        ),
    )

    for idx, (label, ops) in enumerate(unsafe_ops, start=11):
        mig = pgdm.Migration(version=f"20990101_0000{idx}", title=label, ops=ops)
        with pytest.raises(pgdm.UnsafeMigrationError):
            await pgdm.upgrade_schema(
                pg_db,
                [add_ck, mig],
                schema="core",
                policy=pgdm.MigrationPolicy(allow_destructive=False, allow_breaking=False),
            )


async def test_ledger_history_steps_and_events_isolate_rows_by_target_schema(
    pg_db: TestDB,
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    rec_core = await pgdm.sync_schema(pg_db, (Region,), title="init_core_region", schema="core")
    assert rec_core is not None

    other_schema = pg_db.schema
    other_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="init_other_schema",
        ops=(
            pgdm.CreateTable(
                table=pgdm.TableSnapshot(
                    name="region",
                    schema=other_schema,
                    columns=(
                        pgdm.ColumnSnapshot(
                            name="region_id", pg_type="bigint", primary_key=True, identity=True
                        ),
                        pgdm.ColumnSnapshot(name="code", pg_type="text"),
                    ),
                )
            ),
        ),
    )
    applied_other = await pgdm.upgrade_schema(pg_db, [other_mig], schema=other_schema)
    assert len(applied_other) == 1

    core_history = await pgdm.migration_history(pg_db, schema="core")
    assert [r.target_schema for r in core_history] == ["core"]
    core_ids = {r.migration_record_id for r in core_history}

    core_steps = await pgdm.migration_steps(pg_db, schema="core")
    assert core_steps
    assert all(s.migration_record_id in core_ids for s in core_steps)

    core_events = await pgdm.migration_events(pg_db, schema="core")
    assert core_events
    assert all(e.migration_record_id in core_ids for e in core_events)


async def test_baseline_schema_succeeds_after_failed_migration_attempt(pg_db: TestDB) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pg_db.create_all(Region)

    bad_mig = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="failed_before_baseline",
        ops=(pgdm.DropColumn(table="nonexistent_region_tbl", column="x"),),
    )
    with pytest.raises(pgd.errors.PostgresError):
        await pgdm.upgrade_schema(
            pg_db, [bad_mig], schema="core", policy=pgdm.MigrationPolicy(allow_destructive=True)
        )

    base = await pgdm.baseline_schema(pg_db, (Region,), schema="core", title="adopt_after_fail")
    assert base.migration_status_type_id is pgdm.MigrationStatus.APPLIED
    hist = await pgdm.migration_history(pg_db, schema="core")
    assert [h.migration_status_type_id for h in hist] == [
        pgdm.MigrationStatus.FAILED,
        pgdm.MigrationStatus.APPLIED,
    ]


async def test_introspect_and_audit_handle_rules_dropped_columns_and_cross_schema_enums(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pg_db.create_schema("core", if_not_exists=True)
    await pgdm.sync_schema(pg_db, (Region,), title="init_region_audit", schema="core")
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddColumn(
            table="region",
            column=pgdm.ColumnSnapshot(name="legacy_note", pg_type="text", nullable=True),
        ),
        pgdm.DropColumn(table="region", column="legacy_note"),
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

    live = await pgdm.introspect_schema(pg_db, "core")
    assert "legacy_note" not in {c.name for c in live.tables["region"].columns}
