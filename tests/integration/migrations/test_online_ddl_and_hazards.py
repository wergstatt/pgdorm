from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm.testing import (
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
    class V1:
        class Profile(pg.Table, schema="public"):
            profile_id: pg.Col[int] = pg.pk(default=pg.identity())
            bio: pg.Col[str | None] = pg.col(default=None)

    class V2:
        class Profile(pg.Table, schema="public"):
            profile_id: pg.Col[int] = pg.pk(default=pg.identity())
            bio: pg.Col[str]

    ProfileV1 = V1.Profile
    ProfileV2 = V2.Profile

    await pgm.sync_schema(pg_db, (ProfileV1,), title="init_profile")
    await pg_db.execute(pg.insert(ProfileV1).values(ProfileV1(bio="hello")))

    plan = await pgm.plan_migration(pg_db, (ProfileV2,), title="bio_not_null")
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

    await pgm.sync_schema(pg_db, (ProfileV2,), title="bio_not_null")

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
    assert (await pgm.plan_migration(pg_db, (ProfileV2,))).ops == ()


# ---------------------------------------------------------------------------
# Scenarios 5 & 6: Invalid CONCURRENTLY index & unvalidated constraint recovery
# ---------------------------------------------------------------------------


async def test_hazards_volatile_defaults_stored_generated_widenings_and_guards(
    pg_db: TestDB,
) -> None:
    class V1:
        class Item(pg.Table, schema="public"):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[Annotated[str, pg.MaxLen(length=16)]]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[pg.Int4] = pg.col(default=0)
            legacy: pg.Col[str | None] = pg.col(default=None)

    ItemV1 = V1.Item
    await pgm.sync_schema(pg_db, (ItemV1,), title="init_item")

    class VVol:
        class Item(pg.Table, schema="public"):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[Annotated[str, pg.MaxLen(length=16)]]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[pg.Int4] = pg.col(default=0)
            legacy: pg.Col[str | None] = pg.col(default=None)
            tok: pg.Col[UUID] = pg.col(default=pg.uuidv7())
            stored_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = (
                pg.generated(mode=pg.enums.GeneratedMode.STORED)
            )
            virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = (
                pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
            )

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (
                    pg.Generated(cls.stored_total, cls.price * cls.qty),
                    pg.Generated(cls.virt_total, cls.price * cls.qty),
                )

    ItemVolatile = VVol.Item
    p_vol = await pgm.plan_migration(pg_db, (ItemVolatile,))
    hazard_codes = {h.code for h in p_vol.hazards}
    assert "volatile_column_default_rewrite" in hazard_codes
    assert "stored_generated_column_rewrite" in hazard_codes
    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.sync_schema(pg_db, (ItemVolatile,), title="volatile_blocked")

    class VWide:
        class Item(pg.Table, schema="public"):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[pg.Int4] = pg.col(default=0)
            legacy: pg.Col[str | None] = pg.col(default=None)
            virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = (
                pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
            )

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.virt_total, cls.price * cls.qty),)

    ItemWidened = VWide.Item
    p_wide = await pgm.plan_migration(pg_db, (ItemWidened,), title="safe_widen")
    assert not p_wide.has_destructive
    assert not p_wide.has_breaking
    await pgm.sync_schema(pg_db, (ItemWidened,), title="safe_widen")
    assert (await pgm.plan_migration(pg_db, (ItemWidened,))).ops == ()

    class VDest:
        class Item(pg.Table, schema="public"):
            item_id: pg.Col[int] = pg.pk(default=pg.identity())
            code: pg.Col[str]
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
            qty: pg.Col[pg.Int4]
            rank: pg.Col[int] = pg.col(default=0)
            virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = (
                pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
            )

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.virt_total, cls.price * cls.qty),)

    ItemDestructive = VDest.Item

    with pytest.raises(pgm.UnsafeMigrationError) as exc_info:
        await pgm.sync_schema(pg_db, (ItemDestructive,), title="destructive_blocked")
    codes = {h.code for h in exc_info.value.hazards}
    assert "drop_column" in codes
    assert "alter_column_type_rewrite" in codes

    await pgm.sync_schema(pg_db, (ItemDestructive,), title="destructive_ok", allow_destructive=True)
    assert (await pgm.plan_migration(pg_db, (ItemDestructive,))).ops == ()

    with pytest.raises(pgm.UnsafeMigrationError):
        await pgm.sync_schema(pg_db, (), title="drop_all_blocked")
    await pgm.sync_schema(pg_db, (), title="drop_all_ok", allow_destructive=True)
    assert (await pgm.introspect_schema(pg_db, pg_db.schema)).tables == {}


# ---------------------------------------------------------------------------
# Scenarios 10, 11, 12 & 13: Circular FKs, self-FKs, quoted/>63B idents, chained ops, partitions
# ---------------------------------------------------------------------------


async def test_circular_fks_self_fks_long_idents_and_partitioned_tables(pg_db: TestDB) -> None:
    class VeryLongEnterpriseOrderFulfillmentAuditRecord(pg.Table, schema="security"):
        very_long_enterprise_order_fulfillment_audit_record_id: pg.Col[int] = pg.pk(
            default=pg.identity()
        )
        region_id: pg.Col[int] = pg.fk(Region.region_id, on_delete=pg.enums.OnDelete.CASCADE)
        parent_id: pg.Col[int | None] = pg.col(default=None)

    VeryLongChildTable = VeryLongEnterpriseOrderFulfillmentAuditRecord

    all_tbls: tuple[pg.AnyTable, ...] = (
        Region,
        Dormitory,
        RoomCategoryType,
        SpeciesType,
        Room,
        DoorEvent,
        VeryLongChildTable,
    )
    desired = pgm.snapshot_from_tables(*all_tbls, schema="security")
    for tsnap in desired.tables.values():
        for idx in tsnap.indexes:
            assert len(idx.name.encode("utf-8")) <= 63
    await pgm.sync_schema(pg_db, all_tbls, title="edge_cases", schema="security")
    assert (await pgm.plan_migration(pg_db, all_tbls, schema="security")).ops == ()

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
    long_tbl = "very_long_enterprise_order_fulfillment_audit_record"
    self_fk = pgm.FkSnapshot(
        name="fk_audit_record_self_parent",
        columns=("parent_id",),
        ref_schema="security",
        ref_table=long_tbl,
        ref_columns=("very_long_enterprise_order_fulfillment_audit_record_id",),
    )
    cyc_ops = pgm.diff_snapshots(
        pgm.SchemaSnapshot(schema="security", tables={}),
        pgm.SchemaSnapshot(schema="security", tables={"team": team_snap, "member": member_snap}),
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
    steps = await pgm.migration_steps(pg_db, migration_id=applied[0].migration_id)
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
    applied = await pgm.upgrade_schema(pg_db, [m0001], allow_breaking=True)
    steps = await pgm.migration_steps(pg_db, migration_id=applied[0].migration_id)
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
        allow_breaking=True,
        policy=pgm.MigrationPolicy(online=True),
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
        allow_breaking=True,
        policy=pgm.MigrationPolicy(online=True),
    )
    snap = await pgm.introspect_schema(pg_db, pg_db.schema)
    assert "display_name" in snap.tables["account"].column_map()
    assert any(
        i.name == "idx_account_display_name" and i.valid for i in snap.tables["account"].indexes
    )


# ---------------------------------------------------------------------------
# Scenarios 14, 15, 16 & 17: Drift, lock_timeout 55P03 + retry, lease lock, partial failure
# ---------------------------------------------------------------------------
