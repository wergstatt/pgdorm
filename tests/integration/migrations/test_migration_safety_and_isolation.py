from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, RoomCategoryType


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CreateOrReplaceFunction executes arbitrary raw SQL with HazardLevel.SAFE, "
        "deleting all rows from core.region under allow_destructive=False"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "apply_ddl executes multi-statement payloads via IndexSnapshot.opclass and "
        "CheckSnapshot.expr_sql, deleting all rows from core.region"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason="upgrade_schema accepts schema='_pgdorm' and alters _pgdorm.migration directly",
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "diff_snapshots and compile_plan key table schemas by bare name, compiling "
        "ALTER TABLE tenant_b.region DROP COLUMN instead of tenant_a.region"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Default hazard gates allow DropConstraint (UNKNOWN/CHECK), "
        "AlterConstraintEnforced(enforced=False), SyncTypeTable(prune=True), "
        "and LOGGED->UNLOGGED table persistence downgrade"
    ),
)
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "object_mirror_path interpolates unvalidated PG view names directly into Path, "
        "writing SQL mirror files outside migrations_dir"
    ),
)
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

    await pgm.scaffold_from_db(pg_db, schema=sch, migrations_dir=mig_dir)
    assert _sql_files_outside(tmp_path, mig_dir) == []
