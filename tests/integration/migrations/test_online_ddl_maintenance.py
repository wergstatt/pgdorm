"""Online DDL barriers, rename overrides, collation/index introspection, and maintenance ops."""

from typing import Annotated

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.migrations.schema import Account
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)


async def test_online_ddl_barriers_preserve_index_and_validate_before_renames(
    pg_db: TestDB,
) -> None:
    await pgm.sync_schema(pg_db, (Account,), title="init_account_barriers")
    mig = pgm.Migration(
        version="20261208_000001",
        title="index_and_check_then_rename",
        ops=(
            pgm.CreateIndex(
                table="account",
                index=pgm.IndexSnapshot(name="idx_account_full_name", columns=("full_name",)),
            ),
            pgm.AddCheck(
                table="account",
                check=pgm.CheckSnapshot(
                    name="ck_account_full_name_nonempty", expr_sql="length(full_name) > 0"
                ),
            ),
            pgm.RenameColumn(table="account", old_name="full_name", new_name="display_name"),
            pgm.RenameTable(old_name="account", new_name="member_account"),
        ),
    )
    applied = await pgm.upgrade_schema(
        pg_db,
        [mig],
        policy=pgm.MigrationPolicy(online=True, allow_breaking=True),
    )
    assert len(applied) == 1
    snap = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "member_account" in snap.tables
    tbl = snap.tables["member_account"]
    assert "display_name" in tbl.column_map()
    assert any(i.name == "idx_account_full_name" and i.valid for i in tbl.indexes)
    assert any(c.name == "ck_account_full_name_nonempty" and c.validated for c in tbl.checks)


async def test_rename_override_with_dependent_index_executes_in_order(pg_db: TestDB) -> None:
    from pgdorm.migrate._plan import apply_rename_overrides

    await pgm.sync_schema(pg_db, (Account,), title="init_account_rename_override")
    cur = await pgm.introspect_schema(pg_db, pg_db.schema)
    ops = apply_rename_overrides(
        (
            pgm.DropColumn(table="account", column="full_name"),
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="display_name", pg_type="text", nullable=False),
            ),
            pgm.CreateIndex(
                table="account",
                index=pgm.IndexSnapshot(name="idx_account_display_name", columns=("display_name",)),
            ),
        ),
        schema=pg_db.schema,
        current=cur,
        renames=("account.full_name=display_name",),
    )
    mig = pgm.Migration(version="20261208_000002", title="rename_and_index", ops=ops)
    await pgm.upgrade_schema(
        pg_db,
        [mig],
        policy=pgm.MigrationPolicy(online=True, allow_breaking=True),
    )
    snap = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "display_name" in snap.tables["account"].column_map()
    assert any(
        i.name == "idx_account_display_name" and i.valid for i in snap.tables["account"].indexes
    )


async def test_introspect_include_opclasses_and_collations_zero_extra_rtts(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    from textwrap import dedent

    from tests.test_support.onboarding import load_sql_schema

    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_schema("core", if_not_exists=True)
    coll_plan = pgm.compile_plan(
        (
            pgm.CreateCollation(
                schema="core",
                name="ci_name",
                provider="icu",
                locale="und-u-ks-level2",
                deterministic=False,
            ),
        ),
        schema="core",
    )
    coll_sql = coll_plan.steps[0].sql or ""
    assert "CREATE COLLATION" in coll_sql
    load_sql_schema(
        pg_db,
        pg_info,
        dedent(
            f"""
            {coll_sql};
            CREATE TABLE core.catalog_item (
                catalog_item_id bigint PRIMARY KEY,
                slug text NOT NULL,
                code text COLLATE "C",
                title text COLLATE core.ci_name
            );
            CREATE INDEX ix_item_inc ON core.catalog_item
                (code text_pattern_ops, slug DESC NULLS LAST) INCLUDE (title);
            CREATE INDEX ix_item_expr_oc ON core.catalog_item
                ((lower(code)) text_pattern_ops, slug);
            """
        ),
    )
    async with pg_db.trace() as tr:
        snap = await pgm.introspect_schema(pg_db, "core")
    # Pass 1 (schemas/rels/exts) + Pass 2 (fused attrs+collations/defs/cons/idxs/...) = 2 RTTs
    assert tr.rtts == 2
    tbl = snap.tables["catalog_item"]
    cols = tbl.column_map()
    assert cols["catalog_item_id"].collation is None
    assert cols["slug"].collation is None
    assert cols["code"].collation == "C"
    assert cols["title"].collation == "core.ci_name"
    assert tbl.unmanaged_indexes == ()
    by_name = {ix.name: ix for ix in tbl.indexes}
    assert by_name["ix_item_inc"].columns == ("code", "slug")
    assert by_name["ix_item_inc"].include == ("title",)
    assert by_name["ix_item_inc"].opclasses == ("text_pattern_ops", None)
    assert by_name["ix_item_expr_oc"].exprs == ("lower(code)", None)
    assert by_name["ix_item_expr_oc"].opclasses == ("text_pattern_ops", None)
    roundtrip = pgm.SchemaSnapshot.from_dict(snap.to_dict())
    assert roundtrip == snap
    assert roundtrip.canonical_hash() == snap.canonical_hash()


async def test_online_set_not_null_is_idempotent_when_already_validated(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    from textwrap import dedent

    from tests.test_support.onboarding import load_sql_schema

    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_schema("core", if_not_exists=True)
    await pgm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    # `region.name` is already validated NOT NULL from CREATE TABLE -> must succeed idempotently.
    await pgm.apply_ddl(
        pg_db,
        pgm.SetNotNull(table="region", column="name"),
        schema="core",
        online=True,
    )
    mig = pgm.Migration(
        version="20261209_000001",
        title="idempotent_set_not_null",
        ops=(pgm.SetNotNull(table="region", column="name"),),
    )
    applied = await pgm.upgrade_schema(
        pg_db,
        [mig],
        schema="core",
        policy=pgm.MigrationPolicy(online=True),
    )
    assert len(applied) == 1

    # An unvalidated NOT NULL constraint must still fail closed on online SetNotNull!
    load_sql_schema(
        pg_db,
        pg_info,
        dedent(
            """
            CREATE TABLE core.unval_item (
                unval_item_id bigint PRIMARY KEY,
                name text,
                label text
            );
            ALTER TABLE core.unval_item ADD CONSTRAINT nn_unval_label NOT NULL label NOT VALID;
            """
        ),
    )
    with pytest.raises(pg.PostgresError) as exc_info:
        await pgm.apply_ddl(
            pg_db,
            pgm.SetNotNull(table="unval_item", column="label"),
            schema="core",
            online=True,
        )
    assert exc_info.value.sqlstate == "55000"

    # With a sibling table holding a nullable column, direct execute_step skips the validated
    # NOT NULL column cleanly even when SKIPPED_NN_CONSTRAINTS is unbound.
    step_nn = pgm.compile_plan(
        (pgm.SetNotNull(table="region", column="name"),), schema="core", online=True
    ).steps[0]
    await pgm.execute_step(pg_db, step_nn)


async def test_online_maintenance_collations_unique_using_index_and_cyclic_fks(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_schema("core", if_not_exists=True)

    # CreateCollation + ColumnSnapshot.collation + natural sort + DropCollation
    nat_table = pgm.TableSnapshot(
        name="nat_label",
        schema="core",
        primary_key_columns=("nat_label_id",),
        columns=(
            pgm.ColumnSnapshot(name="nat_label_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="label", pg_type="text", collation="core.nat_sort"),
        ),
    )
    await pgm.apply_ddl(
        pg_db,
        pgm.CreateCollation(
            schema="core",
            name="nat_sort",
            provider="icu",
            locale="und-u-kn-true",
            deterministic=False,
        ),
        pgm.CreateTable(table=nat_table),
        schema="core",
    )
    nat_snap = await pgm.introspect_schema(pg_db, "core")
    assert nat_snap.tables["nat_label"].column_map()["label"].collation == "core.nat_sort"

    from tests.test_support.onboarding import load_sql_schema

    load_sql_schema(
        pg_db,
        pg_info,
        "INSERT INTO core.nat_label (nat_label_id, label) "
        "VALUES (1, 'Room 10'), (2, 'Room 2'), (3, 'Room 1');",
    )

    class NatLabel(pg.Table, schema="core"):
        nat_label_id: pg.Col[int] = pg.pk()
        label: pg.Col[Annotated[str, pg.Collate("core.nat_sort")]] = pg.col()

    sorted_labels = await pg_db.scalars(
        pg.select(NatLabel).columns(NatLabel.label).order_by(NatLabel.label.asc())
    )
    assert sorted_labels == ["Room 1", "Room 2", "Room 10"]

    # CreateTable primary_key_name + mutual cyclic FKs ordered cleanly
    node_a = pgm.TableSnapshot(
        name="cycle_a",
        schema="core",
        primary_key_name="pk_custom_cycle_a",
        primary_key_columns=("cycle_a_id",),
        columns=(
            pgm.ColumnSnapshot(name="cycle_a_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="cycle_b_id", pg_type="bigint", nullable=True),
            pgm.ColumnSnapshot(name="code", pg_type="text"),
            pgm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_cycle_a_b",
                columns=("cycle_b_id",),
                ref_schema="core",
                ref_table="cycle_b",
                ref_columns=("cycle_b_id",),
            ),
        ),
    )
    node_b = pgm.TableSnapshot(
        name="cycle_b",
        schema="core",
        primary_key_columns=("cycle_b_id",),
        columns=(
            pgm.ColumnSnapshot(name="cycle_b_id", pg_type="bigint", primary_key=True),
            pgm.ColumnSnapshot(name="cycle_a_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_cycle_b_a",
                columns=("cycle_a_id",),
                ref_schema="core",
                ref_table="cycle_a",
                ref_columns=("cycle_a_id",),
            ),
        ),
    )
    cyclic_mig = pgm.Migration(
        version="20261210_000001",
        title="cyclic_and_custom_pk",
        ops=tuple(
            pgm.order_ops_by_dependencies(
                (pgm.CreateTable(table=node_a), pgm.CreateTable(table=node_b)),
                schema="core",
            )
        ),
    )
    await pgm.upgrade_schema(pg_db, [cyclic_mig], schema="core")
    snap = await pgm.introspect_schema(pg_db, "core")
    assert snap.tables["cycle_a"].primary_key_name == "pk_custom_cycle_a"
    assert snap.tables["cycle_a"].foreign_keys[0].name == "fk_cycle_a_b"
    assert snap.tables["cycle_b"].foreign_keys[0].name == "fk_cycle_b_a"

    # AddUnique(using_index=...) + ReindexIndex(concurrently=True) + PG 19 RepackTable
    uniq_idx = pgm.IndexSnapshot(
        name="uix_cycle_a_code_inc",
        columns=("code",),
        unique=True,
        include=("note",),
    )
    await pgm.apply_ddl(
        pg_db,
        pgm.CreateIndex(table="core.cycle_a", index=uniq_idx),
        pgm.AddUnique(
            table="core.cycle_a",
            unique=pgm.UniqueSnapshot(name="uq_cycle_a_code", columns=("code",)),
            using_index="uix_cycle_a_code_inc",
        ),
        pgm.ReindexIndex(name="uq_cycle_a_code", concurrently=True, schema="core"),
        schema="core",
        online=True,
    )
    if pg_db.is_pg19:
        await pgm.apply_ddl(
            pg_db,
            pgm.RepackTable(table="core.cycle_a", concurrently=True, analyze=True),
            schema="core",
            online=True,
        )

    await pgm.apply_ddl(
        pg_db,
        pgm.DropTable(table="core.cycle_b", cascade=True),
        pgm.DropTable(table="core.cycle_a", cascade=True),
        pgm.DropTable(table="core.nat_label"),
        pgm.DropCollation(name="nat_sort", schema="core", if_exists=True),
        schema="core",
    )


async def test_pg_truncate_temp_table_and_1rtt_create_partitions(pg_db: TestDB) -> None:
    from datetime import UTC, datetime

    from schema.core import StageRegionDepth, StageRegionDepthSession

    if pg_db.pool_mode == pg.enums.PoolMode.DIRECT:
        await pg_db.create_all(StageRegionDepthSession)
        async with pg_db.transaction() as tx:
            await tx.execute(
                pg.insert_many(
                    StageRegionDepthSession,
                    [{"region_id": 1, "depth": 0}, {"region_id": 2, "depth": 1}],
                    by_name=True,
                )
            )
            assert len(await tx.all(pg.select(StageRegionDepthSession))) == 2
            await tx.execute(pg.truncate(StageRegionDepthSession))
            assert await tx.all(pg.select(StageRegionDepthSession)) == []
    else:
        async with pg_db.transaction() as tx:
            await tx.stage(
                StageRegionDepth,
                [{"region_id": 1, "depth": 0}, {"region_id": 2, "depth": 1}],
                by_name=True,
            )
            assert len(await tx.all(pg.select(StageRegionDepth))) == 2
            await tx.execute(pg.truncate(StageRegionDepth))
            assert await tx.all(pg.select(StageRegionDepth)) == []

    # 1-RTT batch create_partitions on both Pool and Transaction
    for sch in ("security", "desk", "core"):
        await pg_db.drop_schema(sch, cascade=True)
    await pg_db.create_all(Region, Dormitory, RoomCategoryType, Room, SpeciesType, DoorEvent)
    specs = [
        (
            "door_event_2026_05",
            pg.PartitionBounds.range(
                datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
            ),
        ),
        (
            "door_event_2026_06",
            pg.PartitionBounds.range(
                datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC)
            ),
        ),
    ]
    async with pg_db.trace() as tr_pool:
        created = await pg_db.create_partitions(DoorEvent, specs, if_not_exists=True)
    assert len(created) == 2
    assert tr_pool.rtts == 1

    async with pg_db.transaction() as tx:
        created_tx = await tx.create_partitions(
            DoorEvent,
            [("door_event_default", pg.PartitionBounds.default())],
            if_not_exists=True,
        )
    assert len(created_tx) == 1
