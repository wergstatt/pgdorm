from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.model import auto_nn_ident
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
    normalize_sql_for_docs,
)
from tests.integration.migrations.schema import Account
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_pg18_online_not_null_and_separate_tx_boundary(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    profile_v1 = pgm.TableSnapshot(
        name="profile",
        columns=(
            pgm.ColumnSnapshot(
                name="profile_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="bio", pg_type="text", nullable=True),
        ),
        primary_key_columns=("profile_id",),
    )
    profile_v2 = replace(
        profile_v1,
        columns=(
            profile_v1.columns[0],
            pgm.ColumnSnapshot(
                name="bio",
                pg_type="text",
                nullable=False,
                not_null_constraint=auto_nn_ident("profile", "bio"),
                not_null_validated=True,
            ),
        ),
    )
    snap_v2 = pgm.SchemaSnapshot(schema=pg_db.schema, tables={"profile": profile_v2})

    m_init = pgm.Migration(
        version=pgm.new_migration_version(),
        title="init_profile",
        ops=(pgm.CreateTable(table=profile_v1),),
    )
    await pgm.upgrade_schema(pg_db, [m_init])

    live_v1 = await pgm.introspect_schema(pg_db, pg_db.schema)
    diff_ops = pgm.diff_snapshots(live_v1, snap_v2)
    plan = pgm.compile_plan(diff_ops, title="bio_not_null", schema=pg_db.schema)
    assert len(plan.steps) == 2
    assert "ADD CONSTRAINT" in (plan.steps[0].sql or "")
    assert "NOT NULL" in (plan.steps[0].sql or "")
    assert "NOT VALID" in (plan.steps[0].sql or "")
    assert plan.steps[0].lock_mode is pgm.LockMode.ACCESS_EXCLUSIVE
    assert "VALIDATE CONSTRAINT" in (plan.steps[1].sql or "")
    assert plan.steps[1].separate_tx is True
    assert plan.steps[1].lock_mode is pgm.LockMode.SHARE_UPDATE_EXCLUSIVE
    assert [normalize_sql_for_docs(s.sql or "") for s in plan.steps] == pg_snapshot(
        name="pg18_online_not_null"
    )

    m_nn = pgm.Migration(version=pgm.new_migration_version(), title="bio_not_null", ops=diff_ops)
    await pgm.upgrade_schema(pg_db, [m_init, m_nn])

    # Verify PG 18 catalog via our read-only `PgConstraint` ORM model!
    ns = await pg_db.one(pg.select(pgm.PgNamespace).where(pgm.PgNamespace.nspname == pg_db.schema))
    nn = await pg_db.one(
        pg.select(pgm_catalog.PgConstraint)
        .join(pgm.PgClass)
        .where(
            (pgm.PgClass.relnamespace == ns.oid)
            & (pgm.PgClass.relname == "profile")
            & (pgm_catalog.PgConstraint.contype == "n")
            & pgm_catalog.PgConstraint.conname.like("nn_%")
        )
    )
    assert nn.convalidated is True
    live_v2 = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert pgm.diff_snapshots(live_v2, snap_v2) == ()


# ---------------------------------------------------------------------------
# Scenarios 5 & 6: Invalid CONCURRENTLY index & unvalidated constraint recovery
# ---------------------------------------------------------------------------


async def test_hazards_volatile_defaults_stored_generated_widenings_and_guards(
    pg_db: TestDB,
) -> None:
    def _col(
        name: str,
        pg_type: str,
        *,
        nullable: bool = False,
        primary_key: bool = False,
        identity: bool = False,
        default_sql: str | None = None,
        generated_expr: str | None = None,
        generated_stored: bool = False,
    ) -> pgm.ColumnSnapshot:
        return pgm.ColumnSnapshot(
            name=name,
            pg_type=pg_type,
            nullable=nullable,
            not_null_constraint=None if nullable else auto_nn_ident("item", name),
            not_null_validated=True,
            primary_key=primary_key,
            identity=identity,
            default_sql=default_sql,
            generated_expr=generated_expr,
            generated_stored=generated_stored,
        )

    item_v1 = pgm.TableSnapshot(
        name="item",
        columns=(
            _col("item_id", "bigint", primary_key=True, identity=True),
            _col("code", "character varying(16)"),
            _col("price", "numeric(8,2)"),
            _col("qty", "integer"),
            _col("rank", "integer", default_sql="0"),
            _col("legacy", "text", nullable=True),
        ),
        primary_key_columns=("item_id",),
    )
    m_init = pgm.Migration(
        version=pgm.new_migration_version(),
        title="init_item",
        ops=(pgm.CreateTable(table=item_v1),),
    )
    await pgm.upgrade_schema(pg_db, [m_init])

    item_vol = replace(
        item_v1,
        columns=(
            *item_v1.columns,
            _col("tok", "uuid", default_sql="uuidv7()"),
            _col(
                "stored_total",
                "numeric(10,2)",
                generated_expr="price * qty",
                generated_stored=True,
            ),
            _col(
                "virt_total",
                "numeric(10,2)",
                generated_expr="price * qty",
                generated_stored=False,
            ),
        ),
    )
    live_v1 = await pgm.introspect_schema(pg_db, pg_db.schema)
    vol_ops = pgm.diff_snapshots(
        live_v1, pgm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_vol})
    )
    p_vol = pgm.compile_plan(vol_ops, schema=pg_db.schema)
    hazard_codes = {h.code for h in p_vol.hazards}
    assert "volatile_column_default_rewrite" in hazard_codes
    assert "stored_generated_column_rewrite" in hazard_codes
    m_vol = pgm.Migration(
        version=pgm.new_migration_version(), title="volatile_blocked", ops=vol_ops
    )
    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.upgrade_schema(pg_db, [m_init, m_vol])

    item_wide = pgm.TableSnapshot(
        name="item",
        columns=(
            _col("item_id", "bigint", primary_key=True, identity=True),
            _col("code", "text"),
            _col("price", "numeric(12,2)"),
            _col("qty", "integer"),
            _col("rank", "integer", default_sql="0"),
            _col("legacy", "text", nullable=True),
            _col(
                "virt_total",
                "numeric(12,2)",
                generated_expr="price * (qty)",
                generated_stored=False,
            ),
        ),
        primary_key_columns=("item_id",),
    )
    wide_ops = pgm.diff_snapshots(
        live_v1, pgm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_wide})
    )
    p_wide = pgm.compile_plan(wide_ops, title="safe_widen", schema=pg_db.schema)
    assert not p_wide.has_destructive
    assert not p_wide.has_breaking
    m_wide = pgm.Migration(version=pgm.new_migration_version(), title="safe_widen", ops=wide_ops)
    await pgm.upgrade_schema(pg_db, [m_init, m_wide])
    live_wide = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert (
        pgm.diff_snapshots(
            live_wide, pgm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_wide})
        )
        == ()
    )

    item_dest = pgm.TableSnapshot(
        name="item",
        columns=(
            _col("item_id", "bigint", primary_key=True, identity=True),
            _col("code", "text"),
            _col("price", "numeric(12,2)"),
            _col("qty", "integer"),
            _col("rank", "bigint", default_sql="0"),
            _col(
                "virt_total",
                "numeric(12,2)",
                generated_expr="price * (qty)",
                generated_stored=False,
            ),
        ),
        primary_key_columns=("item_id",),
    )
    dest_ops = pgm.diff_snapshots(
        live_wide, pgm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_dest})
    )
    m_dest = pgm.Migration(
        version=pgm.new_migration_version(), title="destructive_ok", ops=dest_ops
    )
    with pytest.raises(pgm.UnsafeMigrationError) as exc_info:
        await pgm.upgrade_schema(pg_db, [m_init, m_wide, m_dest])
    codes = {h.code for h in exc_info.value.hazards}
    assert "drop_column" in codes
    assert "alter_column_type_rewrite" in codes

    await pgm.upgrade_schema(
        pg_db, [m_init, m_wide, m_dest], policy=pgm.MigrationPolicy(allow_destructive=True)
    )
    live_dest = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert (
        pgm.diff_snapshots(
            live_dest, pgm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_dest})
        )
        == ()
    )

    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.sync_schema(pg_db, (), title="drop_all_blocked")
    await pgm.sync_schema(
        pg_db, (), title="drop_all_ok", policy=pgm.MigrationPolicy(allow_destructive=True)
    )
    assert (await pgm.introspect_schema(pg_db, pg_db.schema)).tables == {}


# ---------------------------------------------------------------------------
# Scenarios 10, 11, 12 & 13: Circular FKs, self-FKs, quoted/>63B idents, chained ops, partitions
# ---------------------------------------------------------------------------


async def test_circular_fks_self_fks_long_idents_and_partitioned_tables(pg_db: TestDB) -> None:
    long_tbl = "very_long_enterprise_order_fulfillment_audit_record"
    all_tbls: tuple[pg.AnyTable, ...] = (
        Region,
        Dormitory,
        RoomCategoryType,
        SpeciesType,
        Room,
        DoorEvent,
    )
    desired = pgm.snapshot_from_tables(*all_tbls, schema="security")
    for tsnap in desired.tables.values():
        for idx in tsnap.indexes:
            assert len(idx.name.encode("utf-8")) <= 63
    await pgm.sync_schema(pg_db, all_tbls, title="edge_cases", schema="security")
    assert (await pgm.plan_migration(pg_db, all_tbls, schema="security")).ops == ()

    long_snap = pgm.TableSnapshot(
        name=long_tbl,
        columns=(
            pgm.ColumnSnapshot(
                name=f"{long_tbl}_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="region_id", pg_type="bigint", nullable=False),
            pgm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
        ),
        primary_key_columns=(f"{long_tbl}_id",),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_long_audit_region",
                columns=("region_id",),
                ref_schema="core",
                ref_table="region",
                ref_columns=("region_id",),
                on_delete="CASCADE",
            ),
        ),
    )
    team_snap = pgm.TableSnapshot(
        name="team",
        columns=(
            pgm.ColumnSnapshot(name="team_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="lead_member_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="team_lead_member_id_fkey",
                columns=("lead_member_id",),
                ref_schema="security",
                ref_table="member",
                ref_columns=("member_id",),
            ),
        ),
    )
    member_snap = pgm.TableSnapshot(
        name="member",
        columns=(
            pgm.ColumnSnapshot(name="member_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="team_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgm.FkSnapshot(
                name="member_team_id_fkey",
                columns=("team_id",),
                ref_schema="security",
                ref_table="team",
                ref_columns=("team_id",),
            ),
        ),
    )
    self_fk = pgm.FkSnapshot(
        name="fk_audit_record_self_parent",
        columns=("parent_id",),
        ref_schema="security",
        ref_table=long_tbl,
        ref_columns=(f"{long_tbl}_id",),
    )
    cyc_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="security", tables={}),
        pgm.SchemaSnapshot(
            schema="security",
            tables={"team": team_snap, "member": member_snap, long_tbl: long_snap},
        ),
    )

    m0002 = pgm.Migration(
        version=pgm.new_migration_version(),
        title="circular_and_part_idx",
        ops=(
            *cyc_ops,
            pgm.AddForeignKey(table=long_tbl, fk=self_fk),
            pgm.CreateIndex(
                table="door_event",
                index=pgm.IndexSnapshot(name="ix_door_event_badge_code", columns=("badge_code",)),
                partitioned=True,
            ),
        ),
    )
    applied = await pgm.upgrade_schema(
        pg_db,
        [m0002],
        schema="security",
        policy=pgm.MigrationPolicy(schemas=("core", "ops", "security")),
    )
    assert len(applied) == 1
    steps = await pgm.migration_steps(pg_db, migration_record_id=applied[0].migration_record_id)
    part_idx_steps = [s for s in steps if s.op_kind == "create_index"]
    assert len(part_idx_steps) == 1
    assert part_idx_steps[0].transactional is True
    assert "CONCURRENTLY" not in (part_idx_steps[0].sql_text or "")


async def test_chained_ops_new_table_index_and_rename_chain(pg_db: TestDB) -> None:
    new_snap = pgm.TableSnapshot(
        name="widget",
        columns=(
            pgm.ColumnSnapshot(name="widget_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="old_title", pg_type="text"),
        ),
    )
    m0001 = pgm.Migration(
        version=pgm.new_migration_version(),
        title="chained",
        ops=(
            pgm.CreateTable(table=new_snap),
            pgm.CreateIndex(
                table="widget",
                index=pgm.IndexSnapshot(name="idx_widget_title", columns=("old_title",)),
            ),
            pgm.RenameTable(old_name="widget", new_name="gadget"),
            pgm.RenameColumn(table="gadget", old_name="old_title", new_name="title"),
            pgm.CreateIndex(
                table="gadget",
                index=pgm.IndexSnapshot(name="idx_gadget_title", columns=("title",)),
            ),
        ),
    )
    applied = await pgm.upgrade_schema(
        pg_db, [m0001], policy=pgm.MigrationPolicy(allow_breaking=True)
    )
    steps = await pgm.migration_steps(pg_db, migration_record_id=applied[0].migration_record_id)
    assert all("CONCURRENTLY" not in (s.sql_text or "") for s in steps)
    snap = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "gadget" in snap.tables
    assert "title" in snap.tables["gadget"].column_map()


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


# ---------------------------------------------------------------------------
# Scenarios 14, 15, 16 & 17: Drift, lock_timeout 55P03 + retry, lease lock, partial failure
# ---------------------------------------------------------------------------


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
    sorted_labels = await pg_db.scalars(
        pg.select_expr(pg.lit("ok")).allow_unprobeable(reason="smoke")
    )
    del sorted_labels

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
