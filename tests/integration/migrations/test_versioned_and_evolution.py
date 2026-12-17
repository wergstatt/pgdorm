import subprocess
import sys
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    TestDB,
)
from tests.integration.migrations.schema import (
    Account,
    Order,
    OrderStatusType,
)
from tests.test_support.dorm import (
    Booking,
    BookingChannelType,
    BookingStatusType,
    Charge,
    ChargeKind,
    ChargeKindType,
    Dormitory,
    Guest,
    LoyaltyTierType,
    MaintenanceTask,
    RatePlan,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
    StayQuote,
    Task,
    TaskKindType,
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_versioned_migration_rename_run_python_checksum_and_render(pg_db: TestDB) -> None:
    plan1 = await pgm.plan_migration(pg_db, (Account,), title="init_accounts")

    # Verify render_python_migration() emits valid executable Python Migration value!
    rendered_src = pgm.render_python_migration(plan1, var_name="M0001_INIT")
    ns: dict[str, Any] = {}
    exec(rendered_src, ns)
    m0001 = ns["M0001_INIT"]
    assert isinstance(m0001, pgm.Migration)

    class _VRenamed:
        class Account(pg.Table, schema="public"):
            account_id: pg.Col[int] = pg.pk()
            email: pg.Col[str] = pg.col(unique=True)
            display_name: pg.Col[str] = pg.col()

    AccountRenamed = _VRenamed.Account

    async def _backfill_display(tx: pg.Transaction) -> None:
        await tx.execute(
            pg.update(AccountRenamed)
            .set(display_name=pg.func("upper", AccountRenamed.display_name))
            .allow_full_table(reason="uppercase display_name during migration")
        )

    v2 = pgm.new_migration_version()
    m0002 = pgm.Migration(
        version=v2,
        title="rename_and_backfill",
        ops=(
            pgm.RenameColumn(table="account", old_name="full_name", new_name="display_name"),
            pgm.RunPython(name="upper_display", fn=_backfill_display),
        ),
    )

    applied1 = await pgm.upgrade_schema(pg_db, [m0001])
    assert len(applied1) == 1
    await pg_db.execute(
        pg.insert(Account).values(Account(email="grace@example.com", full_name="Grace"))
    )

    applied2 = await pgm.upgrade_schema(
        pg_db, [m0001, m0002], policy=pgm.MigrationPolicy(allow_breaking=True)
    )
    assert len(applied2) == 1
    assert applied2[0].version == v2

    rows = await pg_db.all(pg.select(AccountRenamed).columns(AccountRenamed.display_name))
    assert rows == [("GRACE",)]

    # Fixing a typo in title alone does NOT trip ChecksumMismatchError
    m0002_retitled = pgm.Migration(version=v2, title="Rename and backfill", ops=m0002.ops)
    assert await pgm.upgrade_schema(pg_db, [m0001, m0002_retitled]) == []

    m0002_tampered = pgm.Migration(
        version=v2,
        title="rename_and_backfill",
        ops=(pgm.RenameColumn(table="account", old_name="full_name", new_name="other_name"),),
    )
    with pytest.raises(pgm.ChecksumMismatchError):
        await pgm.upgrade_schema(
            pg_db, [m0001, m0002_tampered], policy=pgm.MigrationPolicy(allow_breaking=True)
        )

    # verify_checksums=False bypasses checksum mismatch cleanly (0 pending migrations)
    assert (
        await pgm.upgrade_schema(
            pg_db,
            [m0001, m0002_tampered],
            policy=pgm.MigrationPolicy(allow_breaking=True, verify_checksums=False),
        )
        == []
    )

    with pytest.raises(pgm.HistoryDivergenceError):
        await pgm.upgrade_schema(pg_db, [m0001])

    # Inserting an unapplied migration whose version precedes an already-applied version fails
    m_inserted_before = pgm.Migration(
        version="20200101_aaaaaa",
        title="retroactive_insert",
        ops=(),
    )
    with pytest.raises(pgm.HistoryDivergenceError, match="precedes already-applied"):
        await pgm.upgrade_schema(pg_db, [m_inserted_before, m0001, m0002])


async def test_baseline_adoption_and_pre_baseline_skip(pg_db: TestDB) -> None:
    await pg_db.create_all(OrderStatusType, Account, Order)

    async def _must_not_run(_tx: pg.Transaction) -> None:
        raise AssertionError("pre-baseline migration must be skipped")

    m_old = pgm.Migration(
        version="20260101_aaaaaa",
        title="pre_baseline_ignored",
        ops=(pgm.RunPython(name="must_be_skipped", fn=_must_not_run),),
    )
    m_base = pgm.Migration(
        version="20260102_aaaaaa",
        title="baseline_point",
        ops=(pgm.RunPython(name="also_skipped", fn=_must_not_run),),
    )
    m_next = pgm.Migration(
        version="20260103_aaaaaa",
        title="post_baseline_col",
        ops=(
            pgm.AddColumn(
                table="account",
                column=pgm.ColumnSnapshot(name="locale", pg_type="text", nullable=True),
            ),
        ),
    )

    base = await pgm.baseline_schema(
        pg_db,
        (OrderStatusType, Account, Order),
        title="existing_prod",
        as_of=m_base,
    )
    assert base.migration_mode_type_id is pgm.MigrationMode.BASELINE
    assert base.version == m_base.version
    assert (await pgm.check_drift(pg_db, tables=(OrderStatusType, Account, Order))).in_sync
    assert (await pgm.plan_migration(pg_db, (OrderStatusType, Account, Order))).ops == ()

    applied = await pgm.upgrade_schema(pg_db, [m_old, m_base, m_next])
    assert [r.version for r in applied] == ["20260103_aaaaaa"]
    assert (
        "locale"
        in (await pgm.introspect_schema(pg_db, pg_db.schema)).tables["account"].column_map()
    )


# ---------------------------------------------------------------------------
# Bonus Scenario 21: Migration functions statically reject ReadPool in `ty`
# ---------------------------------------------------------------------------


def test_migration_functions_reject_read_pool_statically_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_migrator.py"
    bad.write_text(
        "import pgdorm as pg\n"
        "from pgdorm import typing as pgt\n"
        "import pgdorm.migrate as pgm\n"
        "from tests.integration.migrations.schema import Account\n"
        "\n"
        "async def bad(ro: pgt.ReadPool) -> None:\n"
        "    await pgm.sync_schema(ro, (Account,), title='bad')\n"
        "    await pgm.upgrade_schema(ro, ())\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--extra-search-path",
            str(_REPO_ROOT / "python"),
            "--extra-search-path",
            str(_REPO_ROOT),
            str(bad),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "invalid-argument-type" in (proc.stdout + proc.stderr)


# ---------------------------------------------------------------------------
# Cross-schema FKs, full op lifecycle, render round-trip, and schema evolution
# ---------------------------------------------------------------------------


async def test_cross_schema_fk_and_on_delete_action_introspection(pg_db: TestDB) -> None:
    await pg_db.create_all(
        Region,
        Dormitory,
        SpeciesType,
        LoyaltyTierType,
        Guest,
        RatePlan,
        StayQuote,
    )

    # Exercise cross-schema FK catalog resolution + SET NULL (col) decoding
    live = await pgm.introspect_schema(pg_db, "desk")
    desired = pgm.snapshot_from_tables(Guest, RatePlan, StayQuote, schema="desk")
    assert (
        pgm.diff_snapshots(
            pgm.SchemaSnapshot(
                schema="desk",
                tables={
                    "rate_plan": live.tables["rate_plan"],
                    "stay_quote": live.tables["stay_quote"],
                },
            ),
            pgm.SchemaSnapshot(
                schema="desk",
                tables={
                    "rate_plan": desired.tables["rate_plan"],
                    "stay_quote": desired.tables["stay_quote"],
                },
            ),
        )
        == ()
    )

    # Also add an ON DELETE SET DEFAULT FK via typed AddForeignKey and verify introspection
    await pgm.apply_ddl(
        pg_db,
        pgm.AddColumn(
            table="stay_quote",
            column=pgm.ColumnSnapshot(
                name="fallback_region_id", pg_type="bigint", nullable=False, default_sql="1"
            ),
        ),
        schema="desk",
    )
    await pgm.apply_ddl(
        pg_db,
        pgm.AddForeignKey(
            table="stay_quote",
            fk=pgm.FkSnapshot(
                name="fk_stay_quote_fallback_default",
                columns=("fallback_region_id",),
                ref_schema="core",
                ref_table="region",
                ref_columns=("region_id",),
                on_delete="SET DEFAULT",
            ),
        ),
        schema="desk",
    )
    live_with_default = await pgm.introspect_schema(pg_db, "desk")
    fks_by_cols = {fk.columns: fk for fk in live_with_default.tables["stay_quote"].foreign_keys}
    assert fks_by_cols[("dormitory_id", "rate_plan_id")].on_delete == "SET NULL (rate_plan_id)"
    assert any(
        fk.ref_schema == "core" and fk.ref_table == "dormitory" for fk in fks_by_cols.values()
    )
    assert fks_by_cols[("fallback_region_id",)].on_delete == "SET DEFAULT"


async def test_full_schema_evolution_ops_hazards_and_type_table(pg_db: TestDB) -> None:
    prod_v1 = pgm.TableSnapshot(
        name="product",
        columns=(
            pgm.ColumnSnapshot(
                name="product_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="sku", pg_type="character varying(32)", nullable=False),
            pgm.ColumnSnapshot(
                name="price", pg_type="numeric(10,2)", nullable=False, default_sql="0.00"
            ),
            pgm.ColumnSnapshot(name="task_kind_type_id", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(
                name="legacy_tag", pg_type="text", nullable=False, default_sql="'old'"
            ),
            pgm.ColumnSnapshot(
                name="created_at",
                pg_type="timestamp with time zone",
                nullable=False,
                default_sql="now()",
                server_managed=True,
            ),
        ),
        primary_key_columns=("product_id",),
        unique_constraints=(pgm.UniqueSnapshot(name="uq_product_sku", columns=("sku",)),),
        checks=(pgm.CheckSnapshot(name="ck_product_price", expr_sql="price >= 0"),),
        indexes=(pgm.IndexSnapshot(name="ix_product_legacy_tag", columns=("legacy_tag",)),),
        foreign_keys=(
            pgm.FkSnapshot(
                name="fk_product_task_kind",
                columns=("task_kind_type_id",),
                ref_schema="core",
                ref_table="task_kind_type",
                ref_columns=("task_kind_type_id",),
                on_delete="RESTRICT",
            ),
        ),
    )

    # Initial sync with TypeTable + V1 product table
    await pg_db.create_schema("core")
    await pgm.sync_schema(pg_db, (TaskKindType,), title="init_task_kind", schema="core")
    await pgm.apply_ddl(pg_db, pgm.CreateTable(table=prod_v1), schema="core")
    seeded = await pg_db.all(pg.select(TaskKindType).order_by(TaskKindType.code.asc()))
    assert [(r, r.code) for r in seeded] == [
        (TaskKindType.CLEANING, "cleaning"),
        (TaskKindType.MAINTENANCE, "maintenance"),
    ]

    # V2: safe varchar widening, drop default/NOT NULL/unique/check/idx/FK
    prod_v2 = pgm.TableSnapshot(
        name="product",
        columns=(
            pgm.ColumnSnapshot(
                name="product_id", pg_type="bigint", primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(name="sku", pg_type="character varying(64)", nullable=False),
            pgm.ColumnSnapshot(name="price", pg_type="numeric", nullable=False),
            pgm.ColumnSnapshot(name="task_kind_type_id", pg_type="integer", nullable=False),
            pgm.ColumnSnapshot(name="legacy_tag", pg_type="text", nullable=True),
            pgm.ColumnSnapshot(
                name="created_at", pg_type="timestamp with time zone", nullable=False
            ),
        ),
        primary_key_columns=("product_id",),
    )

    live_v1 = await pgm.introspect_schema(pg_db, "core", type_tables=(TaskKindType,))
    tt_snap = pgm.snapshot_from_tables(TaskKindType, schema="core")
    desired_v2 = pgm.SchemaSnapshot(
        schema="core",
        tables={**tt_snap.tables, "product": prod_v2},
    )
    diff_ops = pgm.diff_snapshots(live_v1, desired_v2)
    op_kinds = {op.op_kind for op in diff_ops}
    assert {
        "alter_column_type",
        "drop_column_default",
        "drop_not_null",
        "drop_constraint",
        "drop_index",
    } <= op_kinds

    # Safe varchar(32)->varchar(64) and numeric(10,2)->numeric emit zero table-rewrite hazards!
    plan_v2 = pgm.compile_plan(
        diff_ops, version="20261203_aaaaab", title="evolve", schema="core", online=True
    )
    assert not any(h.code == "alter_column_type_rewrite" for h in plan_v2.hazards)

    m_evolve = pgm.Migration(version="20261203_aaaaab", title="evolve_product", ops=diff_ops)
    await pgm.upgrade_schema(
        pg_db,
        [m_evolve],
        schema="core",
        policy=pgm.MigrationPolicy(allow_breaking=True, allow_destructive=True),
    )

    # Exercise typed op dataclasses, DropTable(cascade=True), offline DDL, and ident hazard
    m_helpers = pgm.Migration(
        version="20261203_aaaaac",
        title="helpers",
        ops=(
            pgm.AddColumn(
                table="product",
                column=pgm.ColumnSnapshot(name="notes", pg_type="text", nullable=True),
            ),
            pgm.SetColumnDefault(table="product", column="notes", default_sql="'n/a'"),
            pgm.AddUnique(
                table="product",
                unique=pgm.UniqueSnapshot(name="uq_product_notes", columns=("notes",)),
            ),
            pgm.AddCheck(
                table="product",
                check=pgm.CheckSnapshot(name="chk_notes_len", expr_sql="length(notes) < 200"),
            ),
            pgm.DropNotNull(table="product", column="notes"),
            pgm.DropColumn(table="product", column="notes"),
        ),
    )
    await pgm.upgrade_schema(
        pg_db,
        [m_evolve, m_helpers],
        schema="core",
        policy=pgm.MigrationPolicy(online=False, allow_breaking=True, allow_destructive=True),
    )

    # Offline DDL & 63-byte identifier hazard checks via pure compile_plan
    long_ident = "x" * 70
    offline_plan = pgm.compile_plan(
        (
            pgm.SetNotNull(table="product", column="legacy_tag", constraint_name=long_ident),
            pgm.AddForeignKey(
                table="product",
                fk=pgm.FkSnapshot(
                    name="fk_prod_task_kind",
                    columns=("task_kind_type_id",),
                    ref_schema="core",
                    ref_table="task_kind_type",
                    ref_columns=("task_kind_type_id",),
                ),
            ),
            pgm.AlterColumnType(
                table="product",
                column="sku",
                old_type="character varying(64)",
                new_type="character varying(64)",
            ),
            pgm.AlterColumnType(
                table="product",
                column="sku",
                old_type=None,
                new_type="text",
            ),
            pgm.DropIndex(table="product", name="idx_offline_gone", partitioned=False),
            pgm.DropTable(table="product", cascade=True),
        ),
        version="20261203_aaaaad",
        title="offline",
        schema="core",
        online=False,
    )
    assert any(h.code == "identifier_too_long" for h in offline_plan.hazards)
    assert any("CASCADE" in (s.sql or "") for s in offline_plan.steps)

    # Apply DropTable(cascade=True) live to prove DDL executes cleanly
    await pgm.apply_ddl(pg_db, pgm.DropTable(table="product", cascade=True), schema="core")
    assert "product" not in (await pgm.introspect_schema(pg_db, "core")).tables


def test_render_python_migration_round_trip_for_all_ops() -> None:
    async def backfill_fn(tx: pg.Transaction) -> None:
        await tx.all(pg.select_expr(pg.lit(1)))

    tbl = pgm.TableSnapshot(
        name="item",
        columns=(
            pgm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True),
            pgm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
    )
    all_ops: tuple[pgm.MigrationOp, ...] = (
        pgm.CreateSchema(schema="aux_schema"),
        pgm.CreateTable(table=tbl, defer_fks=()),
        pgm.AddColumn(
            table="item",
            column=pgm.ColumnSnapshot(name="label", pg_type="text", nullable=True),
        ),
        pgm.SetColumnDefault(table="item", column="label", default_sql="'none'"),
        pgm.DropColumnDefault(table="item", column="label"),
        pgm.SetNotNull(table="item", column="label", constraint_name="item_label_nn"),
        pgm.DropNotNull(table="item", column="label"),
        pgm.AlterColumnType(
            table="item",
            column="label",
            old_type="character varying(32)",
            new_type="text",
            using_sql="label::text",
        ),
        pgm.RenameColumn(table="item", old_name="label", new_name="title"),
        pgm.AddForeignKey(
            table="item",
            fk=pgm.FkSnapshot(
                name="fk_item_parent",
                columns=("item_id",),
                ref_schema="public",
                ref_table="item",
                ref_columns=("item_id",),
            ),
        ),
        pgm.AddCheck(
            table="item",
            check=pgm.CheckSnapshot(name="chk_code", expr_sql="length(code) > 0"),
        ),
        pgm.AddUnique(
            table="item",
            unique=pgm.UniqueSnapshot(name="uq_code", columns=("code",)),
        ),
        pgm.ValidateConstraint(table="item", name="chk_code"),
        pgm.DropConstraint(table="item", name="chk_code"),
        pgm.CreateIndex(
            table="item",
            index=pgm.IndexSnapshot(name="idx_item_title", columns=("title",)),
            partitioned=False,
        ),
        pgm.DropIndex(table="item", name="idx_item_title", partitioned=False),
        pgm.SyncTypeTable(
            table="status",
            pk_column="status_id",
            pk_pg_type="integer",
            seeds=(("1", "open"),),
        ),
        pgm.AnalyzeTable(table="item"),
        pgm.EnableRls(table="item", force=True),
        pgm.ForceRls(table="item", force=True),
        pgm.RunPython(name="backfill_fn", fn=backfill_fn),
        pgm.DropColumn(table="item", column="title"),
        pgm.RenameTable(old_name="item", new_name="archived_item"),
        pgm.DropTable(table="archived_item", cascade=True),
        pgm.DropSchema(schema="aux_schema", if_exists=True, cascade=True),
    )

    plan = pgm.compile_plan(
        all_ops, version="20261203_aaaadj", title="full_catalog", schema="public"
    )
    rendered = pgm.render_python_migration(plan)

    ns: dict[str, Any] = {"pg": pg, "backfill_fn": backfill_fn}
    exec(rendered, ns)
    rehydrated = ns["M_20261203_AAAADJ_FULL_CATALOG"]
    assert isinstance(rehydrated, pgm.Migration)
    assert rehydrated.ops == all_ops

    plan2 = pgm.compile_plan(
        rehydrated.ops, version=rehydrated.version, title=rehydrated.title, schema="public"
    )
    assert plan2.checksum == plan.checksum
    assert [s.sql for s in plan2.steps] == [s.sql for s in plan.steps]


async def test_live_schema_evolution_convergence_sti_generated_and_cross_table_fk(
    pg_db: TestDB,
) -> None:
    # Start from a V1 snapshot of Dormitory tables (narrower STI variants on Task,
    # different STORED generated expression on Charge, different CHECK on Room, missing code UNIQUE
    # on Region), then evolve live to the full Dormitory definitions and verify zero-op convergence!
    dorm_subset: tuple[pg.AnyTable, ...] = (
        SpeciesType,
        RoomCategoryType,
        LoyaltyTierType,
        BookingStatusType,
        BookingChannelType,
        ChargeKindType,
        TaskKindType,
        Region,
        Dormitory,
        Room,
        Task,
        Guest,
        Booking,
        Charge,
    )
    v2_snap = pgm.snapshot_from_tables(*dorm_subset, schema="core")
    task_v2 = v2_snap.tables["ops.task"]
    task_v1 = replace(
        task_v2,
        columns=tuple(
            c for c in task_v2.columns if c.name not in {"requires_welder", "parts_cost"}
        ),
        checks=(
            pgm.CheckSnapshot(name="ck_task_v1_kind", expr_sql="task_kind_type_id IN (1)"),
            pgm.CheckSnapshot(
                name="ck_task_v1_clean",
                expr_sql=(
                    "task_kind_type_id <> 1 OR "
                    "(extra_towels IS NOT NULL AND peanut_refill_kg IS NOT NULL)"
                ),
            ),
        ),
    )
    charge_v2 = v2_snap.tables["desk.charge"]
    charge_v1 = replace(
        charge_v2,
        columns=tuple(
            replace(c, generated_expr="quantity * unit_price * 2") if c.name == "amount" else c
            for c in charge_v2.columns
        ),
    )
    room_v2 = v2_snap.tables["ops.room"]
    room_v1 = replace(
        room_v2,
        checks=tuple(
            replace(c, expr_sql="max_weight_kg >= 250") if "max_weight_kg" in c.expr_sql else c
            for c in room_v2.checks
        ),
    )
    region_v2 = v2_snap.tables["core.region"]
    region_v1 = replace(
        region_v2,
        unique_constraints=tuple(u for u in region_v2.unique_constraints if u.columns != ("code",)),
    )
    v1_snap = replace(
        v2_snap,
        tables={
            **v2_snap.tables,
            "ops.task": task_v1,
            "desk.charge": charge_v1,
            "ops.room": room_v1,
            "core.region": region_v1,
        },
    )

    empty = pgm.SchemaSnapshot(schema="core", schemas=(), tables={})
    init_ops = pgm.diff_snapshots(empty, v1_snap)
    m_v1 = pgm.Migration(version=pgm.new_migration_version(), title="ev_v1", ops=init_ops)
    await pgm.upgrade_schema(
        pg_db,
        [m_v1],
        schema="core",
        policy=pgm.MigrationPolicy(schemas=("core", "ops", "desk"), online=False),
    )

    # Evolve V1 -> V2 (full Dormitory): widens STI variants, alters CHECK + STORED generated expr,
    # and restores Region.code UNIQUE.
    await pgm.sync_schema(
        pg_db,
        dorm_subset,
        title="ev_v2",
        schema="core",
        policy=pgm.MigrationPolicy(
            schemas=("core", "ops", "desk"), online=False, allow_breaking=True
        ),
    )

    # Verify newly widened MaintenanceTask STI variant & Charge STORED generated column work live!
    reg = await pg_db.one(
        pg.insert(Region).values(Region(code="EV", name="Evolution")).returning(Region)
    )
    dorm = await pg_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="LIS",
                name="Lisbon",
                city="Lisbon",
                country="PT",
                timezone="UTC",
                opened_on=date(2026, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    room = await pg_db.one(
        pg.insert(Room)
        .values(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.BUNK,
                max_guests=2,
            )
        )
        .returning(Room)
    )
    maint = await pg_db.one(
        pg.insert(MaintenanceTask)
        .values(
            MaintenanceTask(
                room_id=room.room_id,
                summary="Fix valve",
                requires_welder=True,
                parts_cost=Decimal("45.00"),
            )
        )
        .returning(MaintenanceTask)
    )
    assert maint.requires_welder is True
    assert maint.parts_cost == Decimal("45.00")

    guest = await pg_db.one(
        pg.insert(Guest)
        .values(Guest(email="ev@dorm.pt", first_name="Eva", last_name="Herd"))
        .returning(Guest)
    )
    booking = await pg_db.one(
        pg.insert(Booking)
        .values(
            Booking(
                dormitory_id=dorm.dormitory_id,
                primary_guest_id=guest.guest_id,
                stay=pg.Range(lower=date(2026, 5, 1), upper=date(2026, 5, 4)),
                reference_code="EV-1",
            )
        )
        .returning(Booking)
    )
    charge = await pg_db.one(
        pg.insert(Charge)
        .values(
            Charge(
                booking_id=booking.booking_id,
                charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                description="Stay",
                quantity=3,
                unit_price=Decimal("10.00"),
            )
        )
        .returning(Charge)
    )
    assert charge.amount == Decimal("30.00")

    # Convergence invariant: planning again on live PG yields ZERO ops (PG canonicalization)!
    plan_after = await pgm.plan_migration(
        pg_db,
        dorm_subset,
        schema="core",
        schemas=("core", "ops", "desk"),
    )
    assert plan_after.ops == (), plan_after.ops
    assert (
        await pgm.check_drift(
            pg_db,
            tables=dorm_subset,
            schema="core",
            schemas=("core", "ops", "desk"),
        )
    ).in_sync
