import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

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
    Dormitory,
    Guest,
    LoyaltyTierType,
    RatePlan,
    Region,
    SpeciesType,
    StayQuote,
    TaskKind,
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
            account_id: pg.Col[int] = pg.pk(default=pg.identity())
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

    applied2 = await pgm.upgrade_schema(pg_db, [m0001, m0002], allow_breaking=True)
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
        await pgm.upgrade_schema(pg_db, [m0001, m0002_tampered], allow_breaking=True)

    # verify_checksums=False bypasses checksum mismatch cleanly (0 pending migrations)
    assert (
        await pgm.upgrade_schema(
            pg_db,
            [m0001, m0002_tampered],
            allow_breaking=True,
            policy=pgm.MigrationPolicy(verify_checksums=False),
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
    class V1:
        class Product(pg.Table, schema="core"):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            sku: pg.Col[Annotated[str, pg.MaxLen(length=32)]] = pg.col()
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col(
                default=Decimal("0.00")
            )
            task_kind_type_id: pg.Col[TaskKindType] = pg.fk(
                TaskKindType, on_delete=pg.enums.OnDelete.RESTRICT
            )
            legacy_tag: pg.Col[str] = pg.col(default="old")
            created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.Unique(cls.sku),
                    pg.Check(cls.price >= Decimal(0)),
                    pg.Index(cls.legacy_tag),
                )

    ProductV1 = V1.Product

    # Initial sync with TypeTable
    await pg_db.create_schema("core")
    await pgm.sync_schema(pg_db, (TaskKindType, ProductV1), title="init_product", schema="core")
    seeded = await pg_db.all(pg.select(TaskKindType).order_by(TaskKindType.code.asc()))
    assert [(r, r.code) for r in seeded] == [
        (TaskKindType.CLEANING, "cleaning"),
        (TaskKindType.MAINTENANCE, "maintenance"),
    ]

    # V2: safe varchar widening, drop default/NOT NULL/unique/check/idx/FK
    class V2:
        class Product(pg.Table, schema="core"):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            sku: pg.Col[Annotated[str, pg.MaxLen(length=64)]] = pg.col()
            price: pg.Col[Decimal] = pg.col()
            task_kind_type_id: pg.Col[TaskKindType] = pg.col()
            legacy_tag: pg.Col[str | None] = pg.col()
            created_at: pg.Col[datetime] = pg.col()

    ProductV2 = V2.Product

    live_v1 = await pgm.introspect_schema(pg_db, "core", type_tables=(TaskKindType,))
    desired_v2 = pgm.snapshot_from_tables(TaskKindType, ProductV2, schema="core")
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

    await pgm.sync_schema(
        pg_db,
        (TaskKindType, ProductV2),
        title="evolve_product",
        schema="core",
        allow_breaking=True,
        allow_destructive=True,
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
        [m_helpers],
        schema="core",
        allow_breaking=True,
        allow_destructive=True,
        policy=pgm.MigrationPolicy(online=False),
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
        pgm.CreatePolicy(table="item", name="p_tenant", using_sql="true", with_check_sql="true"),
        pgm.GrantSchema(
            schema="aux_schema", role="app_role", scope=pgm.enums.GrantScope.SCHEMA_USAGE
        ),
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
    class V1:
        class EvFig(pg.Table, schema="core"):
            ev_fig_id: pg.Col[int] = pg.pk(default=pg.identity())
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 2),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Check(cls.net > 0),)

        class Circle(EvFig, variant=TaskKind.CLEANING):
            radius: pg.Col[int] = pg.col()

        class EvCountry(pg.Table, schema="core"):
            ev_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

    assert V1.Circle is not None
    await pg_db.create_schema("core")
    await pgm.sync_schema(
        pg_db,
        (TaskKindType, V1.EvFig, V1.EvCountry),
        title="ev_v1",
        schema="core",
        policy=pgm.MigrationPolicy(online=False),
    )

    # Evolve V1 -> V2: widen STI variants + change CHECK + alter generated expr + add UNIQUE+FK
    class V2:
        class EvFig(pg.Table, schema="core"):
            ev_fig_id: pg.Col[int] = pg.pk(default=pg.identity())
            task_kind_type_id: pg.Col[TaskKindType] = pg.discriminator(TaskKindType)
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 3),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Check(cls.net > 5),)

        class Circle(EvFig, variant=TaskKind.CLEANING):
            radius: pg.Col[int] = pg.col()

        class Square(EvFig, variant=TaskKind.MAINTENANCE):
            side: pg.Col[int] = pg.col()

        class EvCountry(pg.Table, schema="core"):
            ev_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()
            iso: pg.Col[str] = pg.col(unique=True)

    class EvCity(pg.Table, schema="core"):
        ev_city_id: pg.Col[int] = pg.pk(default=pg.identity())
        country_iso: pg.Col[str] = pg.fk(V2.EvCountry.iso, on_delete=pg.enums.OnDelete.NO_ACTION)

    assert V2.Circle is not None
    await pgm.sync_schema(
        pg_db,
        (TaskKindType, V2.EvFig, V2.EvCountry, EvCity),
        title="ev_v2",
        schema="core",
        allow_breaking=True,
        policy=pgm.MigrationPolicy(online=False),
    )

    # Verify newly widened STI variant inserts cleanly and generated column computes `net * 3`!
    sq = await pg_db.one(
        pg.insert(V2.Square).values(V2.Square(net=10, side=4)).returning(V2.Square)
    )
    assert sq.gross == 30
    assert sq.side == 4

    # Convergence invariant: planning again on live PG 18 yields ZERO ops (PG canonicalization)!
    plan_after = await pgm.plan_migration(
        pg_db, (TaskKindType, V2.EvFig, V2.EvCountry, EvCity), schema="core"
    )
    assert plan_after.ops == (), plan_after.ops
    assert (
        await pgm.check_drift(
            pg_db, tables=(TaskKindType, V2.EvFig, V2.EvCountry, EvCity), schema="core"
        )
    ).in_sync
