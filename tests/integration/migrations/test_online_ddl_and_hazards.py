from dataclasses import replace
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.model import auto_nn_ident
from pgdorm.testing import TestDB, normalize_sql_for_docs
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)


async def test_pg18_online_not_null_and_separate_tx_boundary(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    assert pg_db.schema is not None
    profile_v1 = pgdm.TableSnapshot(
        name="profile",
        columns=(
            pgdm.ColumnSnapshot(
                name="profile_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="bio", pg_type="text", nullable=True),
        ),
        primary_key_columns=("profile_id",),
    )
    profile_v2 = replace(
        profile_v1,
        columns=(
            profile_v1.columns[0],
            pgdm.ColumnSnapshot(
                name="bio",
                pg_type="text",
                nullable=False,
                not_null_constraint=auto_nn_ident("profile", "bio"),
                not_null_validated=True,
            ),
        ),
    )
    snap_v2 = pgdm.SchemaSnapshot(schema=pg_db.schema, tables={"profile": profile_v2})

    m_init = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="init_profile",
        ops=(pgdm.CreateTable(table=profile_v1),),
    )
    await pgdm.upgrade_schema(pg_db, [m_init])

    live_v1 = await pgdm.introspect_schema(pg_db, pg_db.schema)
    diff_ops = pgdm.diff_snapshots(live_v1, snap_v2)
    plan = pgdm.compile_plan(diff_ops, title="bio_not_null", schema=pg_db.schema)
    assert len(plan.steps) == 2
    assert "ADD CONSTRAINT" in (plan.steps[0].sql or "")
    assert "NOT NULL" in (plan.steps[0].sql or "")
    assert "NOT VALID" in (plan.steps[0].sql or "")
    assert plan.steps[0].lock_mode is pgdm.LockMode.ACCESS_EXCLUSIVE
    assert "VALIDATE CONSTRAINT" in (plan.steps[1].sql or "")
    assert plan.steps[1].separate_tx is True
    assert plan.steps[1].lock_mode is pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE
    assert [normalize_sql_for_docs(s.sql or "") for s in plan.steps] == pg_snapshot(
        name="pg18_online_not_null"
    )

    m_nn = pgdm.Migration(version=pgdm.new_migration_version(), title="bio_not_null", ops=diff_ops)
    await pgdm.upgrade_schema(pg_db, [m_init, m_nn])

    # Verify PG 18 catalog via our read-only `PgConstraint` ORM model!
    ns = await pg_db.one(
        pgd.select(pgdm.PgNamespace).where(pgdm.PgNamespace.nspname == pg_db.schema)
    )
    nn = await pg_db.one(
        pgd.select(pgm_catalog.PgConstraint)
        .join(pgdm.PgClass)
        .where(
            (pgdm.PgClass.relnamespace == ns.oid)
            & (pgdm.PgClass.relname == "profile")
            & (pgm_catalog.PgConstraint.contype == "n")
            & pgm_catalog.PgConstraint.conname.like("nn_%")
        )
    )
    assert nn.convalidated is True
    live_v2 = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert pgdm.diff_snapshots(live_v2, snap_v2) == ()


# ---------------------------------------------------------------------------
# Scenarios 5 & 6: Invalid CONCURRENTLY index & unvalidated constraint recovery
# ---------------------------------------------------------------------------


async def test_hazards_volatile_defaults_stored_generated_widenings_and_guards(
    pg_db: TestDB,
) -> None:
    assert pg_db.schema is not None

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
    ) -> pgdm.ColumnSnapshot:
        return pgdm.ColumnSnapshot(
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

    item_v1 = pgdm.TableSnapshot(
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
    m_init = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="init_item",
        ops=(pgdm.CreateTable(table=item_v1),),
    )
    await pgdm.upgrade_schema(pg_db, [m_init])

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
    live_v1 = await pgdm.introspect_schema(pg_db, pg_db.schema)
    vol_ops = pgdm.diff_snapshots(
        live_v1, pgdm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_vol})
    )
    p_vol = pgdm.compile_plan(vol_ops, schema=pg_db.schema)
    hazard_codes = {h.code for h in p_vol.hazards}
    assert "volatile_column_default_rewrite" in hazard_codes
    assert "stored_generated_column_rewrite" in hazard_codes
    m_vol = pgdm.Migration(
        version=pgdm.new_migration_version(), title="volatile_blocked", ops=vol_ops
    )
    with pytest.raises(pgdm.UnsafeMigrationError):
        await pgdm.upgrade_schema(pg_db, [m_init, m_vol])

    item_wide = pgdm.TableSnapshot(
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
    wide_ops = pgdm.diff_snapshots(
        live_v1, pgdm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_wide})
    )
    p_wide = pgdm.compile_plan(wide_ops, title="safe_widen", schema=pg_db.schema)
    assert not p_wide.has_destructive
    assert not p_wide.has_breaking
    m_wide = pgdm.Migration(version=pgdm.new_migration_version(), title="safe_widen", ops=wide_ops)
    await pgdm.upgrade_schema(pg_db, [m_init, m_wide])
    live_wide = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert (
        pgdm.diff_snapshots(
            live_wide, pgdm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_wide})
        )
        == ()
    )

    item_dest = pgdm.TableSnapshot(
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
    dest_ops = pgdm.diff_snapshots(
        live_wide, pgdm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_dest})
    )
    m_dest = pgdm.Migration(
        version=pgdm.new_migration_version(), title="destructive_ok", ops=dest_ops
    )
    with pytest.raises(pgdm.UnsafeMigrationError) as exc_info:
        await pgdm.upgrade_schema(pg_db, [m_init, m_wide, m_dest])
    codes = {h.code for h in exc_info.value.hazards}
    assert "drop_column" in codes
    assert "alter_column_type_rewrite" in codes

    await pgdm.upgrade_schema(
        pg_db, [m_init, m_wide, m_dest], policy=pgdm.MigrationPolicy(allow_destructive=True)
    )
    live_dest = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert (
        pgdm.diff_snapshots(
            live_dest, pgdm.SchemaSnapshot(schema=pg_db.schema, tables={"item": item_dest})
        )
        == ()
    )

    with pytest.raises(pgdm.UnsafeMigrationError):
        await pgdm.sync_schema(pg_db, (), title="drop_all_blocked")
    await pgdm.sync_schema(
        pg_db, (), title="drop_all_ok", policy=pgdm.MigrationPolicy(allow_destructive=True)
    )
    assert (await pgdm.introspect_schema(pg_db, pg_db.schema)).tables == {}


# ---------------------------------------------------------------------------
# Scenarios 10, 11, 12 & 13: Circular FKs, self-FKs, quoted/>63B idents, chained ops, partitions
# ---------------------------------------------------------------------------


async def test_circular_fks_self_fks_long_idents_and_partitioned_tables(pg_db: TestDB) -> None:
    long_tbl = "very_long_enterprise_order_fulfillment_audit_record"
    all_tbls: tuple[pgd.AnyTable, ...] = (
        Region,
        Dormitory,
        RoomCategoryType,
        SpeciesType,
        Room,
        DoorEvent,
    )
    desired = pgdm.snapshot_from_tables(*all_tbls, schema="security")
    for tsnap in desired.tables.values():
        for idx in tsnap.indexes:
            assert len(idx.name.encode("utf-8")) <= 63
    await pgdm.sync_schema(pg_db, all_tbls, title="edge_cases", schema="security")
    assert (await pgdm.plan_migration(pg_db, all_tbls, schema="security")).ops == ()

    long_snap = pgdm.TableSnapshot(
        name=long_tbl,
        columns=(
            pgdm.ColumnSnapshot(
                name=f"{long_tbl}_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="region_id", pg_type="bigint", nullable=False),
            pgdm.ColumnSnapshot(name="parent_id", pg_type="bigint", nullable=True),
        ),
        primary_key_columns=(f"{long_tbl}_id",),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="fk_long_audit_region",
                columns=("region_id",),
                ref_schema="core",
                ref_table="region",
                ref_columns=("region_id",),
                on_delete="CASCADE",
            ),
        ),
    )
    team_snap = pgdm.TableSnapshot(
        name="team",
        columns=(
            pgdm.ColumnSnapshot(name="team_id", pg_type="bigint", primary_key=True, identity=True),
            pgdm.ColumnSnapshot(name="lead_member_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="team_lead_member_id_fkey",
                columns=("lead_member_id",),
                ref_schema="security",
                ref_table="member",
                ref_columns=("member_id",),
            ),
        ),
    )
    member_snap = pgdm.TableSnapshot(
        name="member",
        columns=(
            pgdm.ColumnSnapshot(
                name="member_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="team_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pgdm.FkSnapshot(
                name="member_team_id_fkey",
                columns=("team_id",),
                ref_schema="security",
                ref_table="team",
                ref_columns=("team_id",),
            ),
        ),
    )
    self_fk = pgdm.FkSnapshot(
        name="fk_audit_record_self_parent",
        columns=("parent_id",),
        ref_schema="security",
        ref_table=long_tbl,
        ref_columns=(f"{long_tbl}_id",),
    )
    cyc_ops = pgdm.diff_snapshots(
        pgdm.SchemaSnapshot(schema="security", tables={}),
        pgdm.SchemaSnapshot(
            schema="security",
            tables={"team": team_snap, "member": member_snap, long_tbl: long_snap},
        ),
    )

    m0002 = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="circular_and_part_idx",
        ops=(
            *cyc_ops,
            pgdm.AddForeignKey(table=long_tbl, fk=self_fk),
            pgdm.CreateIndex(
                table="door_event",
                index=pgdm.IndexSnapshot(name="ix_door_event_badge_code", columns=("badge_code",)),
                partitioned=True,
            ),
        ),
    )
    applied = await pgdm.upgrade_schema(
        pg_db,
        [m0002],
        schema="security",
        policy=pgdm.MigrationPolicy(schemas=("core", "ops", "security")),
    )
    assert len(applied) == 1
    steps = await pgdm.migration_steps(pg_db, migration_record_id=applied[0].migration_record_id)
    part_idx_steps = [s for s in steps if s.op_kind == "create_index"]
    assert len(part_idx_steps) == 1
    assert part_idx_steps[0].transactional is False
    assert "ON ONLY" in (part_idx_steps[0].sql_text or "")


async def test_chained_ops_new_table_index_and_rename_chain(pg_db: TestDB) -> None:
    new_snap = pgdm.TableSnapshot(
        name="widget",
        columns=(
            pgdm.ColumnSnapshot(
                name="widget_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(name="old_title", pg_type="text"),
        ),
    )
    m0001 = pgdm.Migration(
        version=pgdm.new_migration_version(),
        title="chained",
        ops=(
            pgdm.CreateTable(table=new_snap),
            pgdm.CreateIndex(
                table="widget",
                index=pgdm.IndexSnapshot(name="idx_widget_title", columns=("old_title",)),
            ),
            pgdm.RenameTable(old_name="widget", new_name="gadget"),
            pgdm.RenameColumn(table="gadget", old_name="old_title", new_name="title"),
            pgdm.CreateIndex(
                table="gadget",
                index=pgdm.IndexSnapshot(name="idx_gadget_title", columns=("title",)),
            ),
        ),
    )
    applied = await pgdm.upgrade_schema(
        pg_db, [m0001], policy=pgdm.MigrationPolicy(allow_breaking=True)
    )
    steps = await pgdm.migration_steps(pg_db, migration_record_id=applied[0].migration_record_id)
    assert all("CONCURRENTLY" not in (s.sql_text or "") for s in steps)
    snap = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert "gadget" in snap.tables
    assert "title" in snap.tables["gadget"].column_map()
