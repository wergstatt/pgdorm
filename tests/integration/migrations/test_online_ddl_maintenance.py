"""Online DDL barriers, rename overrides, collation/index introspection, and maintenance ops."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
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
    await pgdm.sync_schema(pg_db, (Account,), title="init_account_barriers")
    mig = pgdm.Migration(
        version="20261208_000001",
        title="index_and_check_then_rename",
        ops=(
            pgdm.CreateIndex(
                table="account",
                index=pgdm.IndexSnapshot(name="idx_account_full_name", columns=("full_name",)),
            ),
            pgdm.AddCheck(
                table="account",
                check=pgdm.CheckSnapshot(
                    name="ck_account_full_name_nonempty", expr_sql="length(full_name) > 0"
                ),
            ),
            pgdm.RenameColumn(table="account", old_name="full_name", new_name="display_name"),
            pgdm.RenameTable(old_name="account", new_name="member_account"),
        ),
    )
    applied = await pgdm.upgrade_schema(
        pg_db,
        [mig],
        policy=pgdm.MigrationPolicy(online=True, allow_breaking=True),
    )
    assert len(applied) == 1
    snap = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert "member_account" in snap.tables
    tbl = snap.tables["member_account"]
    assert "display_name" in tbl.column_map()
    assert any(i.name == "idx_account_full_name" and i.valid for i in tbl.indexes)
    assert any(c.name == "ck_account_full_name_nonempty" and c.validated for c in tbl.checks)


async def test_rename_override_with_dependent_index_executes_in_order(pg_db: TestDB) -> None:
    assert pg_db.schema is not None
    from pgdorm.migrate._plan import apply_rename_overrides

    await pgdm.sync_schema(pg_db, (Account,), title="init_account_rename_override")
    cur = await pgdm.introspect_schema(pg_db, pg_db.schema)
    ops = apply_rename_overrides(
        (
            pgdm.DropColumn(table="account", column="full_name"),
            pgdm.AddColumn(
                table="account",
                column=pgdm.ColumnSnapshot(name="display_name", pg_type="text", nullable=False),
            ),
            pgdm.CreateIndex(
                table="account",
                index=pgdm.IndexSnapshot(
                    name="idx_account_display_name", columns=("display_name",)
                ),
            ),
        ),
        schema=pg_db.schema,
        current=cur,
        renames=("account.full_name=display_name",),
    )
    mig = pgdm.Migration(version="20261208_000002", title="rename_and_index", ops=ops)
    await pgdm.upgrade_schema(
        pg_db,
        [mig],
        policy=pgdm.MigrationPolicy(online=True, allow_breaking=True),
    )
    snap = await pgdm.introspect_schema(pg_db, pg_db.schema)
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
    coll_plan = pgdm.compile_plan(
        (
            pgdm.CreateCollation(
                schema="core",
                name="ci_name",
                provider=pgdm.enums.CollationProvider.ICU,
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
        snap = await pgdm.introspect_schema(pg_db, "core")
    # Pass 1 (schemas/rels/exts) + Pass 2 (fused attrs+collations/defs/cons/idxs/...) = 2 RTTs
    assert tr.rtts == 2
    tbl = snap.tables["catalog_item"]
    cols = tbl.column_map()
    assert cols["catalog_item_id"].collation is None
    assert cols["slug"].collation is None
    assert cols["code"].collation == "C"
    assert cols["title"].collation == "core.ci_name"
    by_name = {ix.name: ix for ix in tbl.indexes}
    assert by_name["ix_item_inc"].columns == ("code", "slug")
    assert by_name["ix_item_inc"].include == ("title",)
    assert by_name["ix_item_inc"].opclasses == ("text_pattern_ops", None)
    assert by_name["ix_item_expr_oc"].exprs == ("lower(code)", None)
    assert by_name["ix_item_expr_oc"].opclasses == ("text_pattern_ops", None)
    roundtrip = pgdm.SchemaSnapshot.from_dict(snap.to_dict())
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
    await pgdm.sync_schema(pg_db, (Region,), title="init_region", schema="core")
    # `region.name` is already validated NOT NULL from CREATE TABLE -> must succeed idempotently.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.SetNotNull(table="region", column="name"),
        schema="core",
        online=True,
    )
    mig = pgdm.Migration(
        version="20261209_000001",
        title="idempotent_set_not_null",
        ops=(pgdm.SetNotNull(table="region", column="name"),),
    )
    applied = await pgdm.upgrade_schema(
        pg_db,
        [mig],
        schema="core",
        policy=pgdm.MigrationPolicy(online=True),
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
    with pytest.raises(pgd.errors.PostgresError) as exc_info:
        await pgdm.apply_ddl(
            pg_db,
            pgdm.SetNotNull(table="unval_item", column="label"),
            schema="core",
            online=True,
        )
    assert exc_info.value.sqlstate == "55000"

    # With a sibling table holding a nullable column, direct execute_step skips the validated
    # NOT NULL column cleanly even when SKIPPED_NN_CONSTRAINTS is unbound.
    step_nn = pgdm.compile_plan(
        (pgdm.SetNotNull(table="region", column="name"),), schema="core", online=True
    ).steps[0]
    await pgdm.execute_step(pg_db, step_nn)


async def test_online_maintenance_collations_unique_using_index_and_cyclic_fks(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pg_db.create_schema("core", if_not_exists=True)

    # CreateCollation + ColumnSnapshot.collation + natural sort + DropCollation
    nat_table = pgdm.TableSnapshot(
        name="nat_label",
        schema="core",
        primary_key_columns=("nat_label_id",),
        columns=(
            pgdm.ColumnSnapshot(name="nat_label_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="label", pg_type="text", collation="core.nat_sort"),
        ),
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateCollation(
            schema="core",
            name="nat_sort",
            provider=pgdm.enums.CollationProvider.ICU,
            locale="und-u-kn-true",
            deterministic=False,
        ),
        pgdm.CreateTable(table=nat_table),
        schema="core",
    )
    nat_snap = await pgdm.introspect_schema(pg_db, "core")
    assert nat_snap.tables["nat_label"].column_map()["label"].collation == "core.nat_sort"

    from tests.test_support.onboarding import load_sql_schema, run_external_sql_tx

    load_sql_schema(
        pg_db,
        pg_info,
        "INSERT INTO core.nat_label (nat_label_id, label) "
        "VALUES (1, 'Room 10'), (2, 'Room 2'), (3, 'Room 1');",
    )

    sorted_out = run_external_sql_tx(
        pg_db,
        pg_info,
        ("SELECT string_agg(label, ',' ORDER BY label ASC) FROM core.nat_label",),
    )
    assert "Room 1,Room 2,Room 10" in sorted_out

    # CreateTable primary_key_name + mutual cyclic FKs ordered cleanly
    node_a = pgdm.TableSnapshot(
        name="cycle_a",
        schema="core",
        primary_key_name="pk_custom_cycle_a",
        primary_key_columns=("cycle_a_id",),
        columns=(
            pgdm.ColumnSnapshot(name="cycle_a_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="cycle_b_id", pg_type="bigint", nullable=True),
            pgdm.ColumnSnapshot(name="code", pg_type="text"),
            pgdm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_cycle_a_b",
                columns=("cycle_b_id",),
                ref_schema="core",
                ref_table="cycle_b",
                ref_columns=("cycle_b_id",),
            ),
        ),
    )
    node_b = pgdm.TableSnapshot(
        name="cycle_b",
        schema="core",
        primary_key_columns=("cycle_b_id",),
        columns=(
            pgdm.ColumnSnapshot(name="cycle_b_id", pg_type="bigint", primary_key=True),
            pgdm.ColumnSnapshot(name="cycle_a_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_cycle_b_a",
                columns=("cycle_a_id",),
                ref_schema="core",
                ref_table="cycle_a",
                ref_columns=("cycle_a_id",),
            ),
        ),
    )
    cyclic_mig = pgdm.Migration(
        version="20261210_000001",
        title="cyclic_and_custom_pk",
        ops=tuple(
            pgdm.order_ops_by_dependencies(
                (pgdm.CreateTable(table=node_a), pgdm.CreateTable(table=node_b)),
                schema="core",
            )
        ),
    )
    await pgdm.upgrade_schema(pg_db, [cyclic_mig], schema="core")
    snap = await pgdm.introspect_schema(pg_db, "core")
    assert snap.tables["cycle_a"].primary_key_name == "pk_custom_cycle_a"
    assert snap.tables["cycle_a"].foreign_keys[0].name == "fk_cycle_a_b"
    assert snap.tables["cycle_b"].foreign_keys[0].name == "fk_cycle_b_a"

    # AddUnique(using_index=...) + ReindexIndex(concurrently=True) + PG 19 RepackTable
    uniq_idx = pgdm.IndexSnapshot(
        name="uix_cycle_a_code_inc",
        columns=("code",),
        unique=True,
        include=("note",),
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.CreateIndex(table="core.cycle_a", index=uniq_idx),
        pgdm.AddUnique(
            table="core.cycle_a",
            unique=pgdm.UniqueSnapshot(name="uq_cycle_a_code", columns=("code",)),
            using_index="uix_cycle_a_code_inc",
        ),
        pgdm.ReindexIndex(name="uq_cycle_a_code", concurrently=True, schema="core"),
        schema="core",
        online=True,
    )
    if pg_db.is_pg19:
        await pgdm.apply_ddl(
            pg_db,
            pgdm.RepackTable(table="core.cycle_a", concurrently=True, analyze=True),
            schema="core",
            online=True,
        )

    await pgdm.apply_ddl(
        pg_db,
        pgdm.DropTable(table="core.cycle_b", cascade=True),
        pgdm.DropTable(table="core.cycle_a", cascade=True),
        pgdm.DropTable(table="core.nat_label"),
        pgdm.DropCollation(name="nat_sort", schema="core", if_exists=True),
        schema="core",
    )


async def test_pg_truncate_temp_table_and_1rtt_create_partitions(pg_db: TestDB) -> None:
    from datetime import UTC, datetime

    from schema.core import StageRegionDepth, StageRegionDepthSession

    if pg_db.pool_mode == pgd.enums.PoolMode.DIRECT:
        await pg_db.create_all(StageRegionDepthSession)
        async with pg_db.transaction() as tx:
            await tx.execute(
                pgd.insert_many(
                    StageRegionDepthSession,
                    [{"region_id": 1, "depth": 0}, {"region_id": 2, "depth": 1}],
                    by_name=True,
                )
            )
            assert len(await tx.all(pgd.select(StageRegionDepthSession))) == 2
            await tx.execute(pgd.truncate(StageRegionDepthSession))
            assert await tx.all(pgd.select(StageRegionDepthSession)) == []
    else:
        async with pg_db.transaction() as tx:
            await tx.stage(
                StageRegionDepth,
                [{"region_id": 1, "depth": 0}, {"region_id": 2, "depth": 1}],
                pgd.StageOptions(by_name=True),
            )
            assert len(await tx.all(pgd.select(StageRegionDepth))) == 2
            await tx.execute(pgd.truncate(StageRegionDepth))
            assert await tx.all(pgd.select(StageRegionDepth)) == []

    # 1-RTT batch create_partitions on both Pool and Transaction
    for sch in ("security", "desk", "core"):
        await pg_db.drop_schema(sch, cascade=True)
    await pg_db.create_all(Region, Dormitory, RoomCategoryType, Room, SpeciesType, DoorEvent)
    specs = [
        (
            "door_event_2026_05",
            pgd.PartitionBounds.range(
                datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
            ),
        ),
        (
            "door_event_2026_06",
            pgd.PartitionBounds.range(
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
            [("door_event_default", pgd.PartitionBounds.default())],
            if_not_exists=True,
        )
    assert len(created_tx) == 1
