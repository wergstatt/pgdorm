import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from enum import Enum, IntEnum
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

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
        class Account(pg.Table):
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
            pgm.rename_column(Account, old="full_name", new="display_name"),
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
        ops=(pgm.rename_column(Account, old="full_name", new="other_name"),),
    )
    with pytest.raises(pgm.ChecksumMismatchError):
        await pgm.upgrade_schema(pg_db, [m0001, m0002_tampered], allow_breaking=True)

    # verify_checksums=False bypasses checksum mismatch cleanly (0 pending migrations)
    assert (
        await pgm.upgrade_schema(
            pg_db, [m0001, m0002_tampered], verify_checksums=False, allow_breaking=True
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
    assert base.migration_mode_type_id is pgm.MigrationModeEnum.BASELINE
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
        "\n".join(
            [
                "import pgdorm as pg",
                "import pgdorm.migrate as pgm",
                "from tests.integration.migrations.schema import Account",
                "",
                "async def bad(ro: pg.ReadPool) -> None:",
                "    await pgm.sync_schema(ro, (Account,), title='bad')",
                "    await pgm.upgrade_schema(ro, ())",
            ]
        ),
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
    ref_schema = f"{pg_db.schema}_ref"
    await pgm.apply_ddl(pg_db, pgm.create_schema(ref_schema, if_not_exists=True))
    try:

        class RefTenant(pg.Table, schema=ref_schema):
            ref_tenant_id: pg.Col[int] = pg.pk(default=pg.identity())
            slug: pg.Col[str] = pg.col(unique=True)

        class TeamMember(pg.Table):
            team_member_id: pg.Col[int] = pg.pk(default=pg.identity())
            ref_tenant_id: pg.Col[int] = pg.fk(
                RefTenant.ref_tenant_id, on_delete=pg.enums.OnDelete.RESTRICT
            )
            member_code: pg.Col[int] = pg.col()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Unique(cls.ref_tenant_id, cls.member_code),)

        class FallbackOwner(pg.Table):
            fallback_owner_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

        class Ticket(pg.Table):
            ticket_id: pg.Col[int] = pg.pk(default=pg.identity())
            ref_tenant_id: pg.Col[int] = pg.fk(
                RefTenant.ref_tenant_id, on_delete=pg.enums.OnDelete.CASCADE
            )
            assignee_code: pg.Col[int | None] = pg.col(default=None)
            fallback_owner_id: pg.Col[int] = pg.col(default=1)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (
                    pg.ForeignKey(
                        local_refs=(cls.ref_tenant_id, cls.assignee_code),
                        ref_cols=(TeamMember.ref_tenant_id, TeamMember.member_code),
                        on_delete=pg.SetNull(cls.assignee_code),
                    ),
                )

        await pg_db.create_all(RefTenant, TeamMember, FallbackOwner, Ticket)

        # Exercise cross-schema FK catalog resolution + SET NULL (col) decoding
        live = await pgm.introspect_schema(pg_db, pg_db.schema)
        desired = pgm.snapshot_from_tables(TeamMember, FallbackOwner, Ticket, schema=pg_db.schema)
        assert pgm.diff_snapshots(live, desired) == ()

        # Also add an ON DELETE SET DEFAULT FK via typed AddForeignKey and verify introspection
        await pgm.apply_ddl(
            pg_db,
            pgm.AddForeignKey(
                table="ticket",
                fk=pgm.FkSnapshot(
                    name="fk_ticket_fallback_default",
                    columns=("fallback_owner_id",),
                    ref_schema=pg_db.schema,
                    ref_table="fallback_owner",
                    ref_columns=("fallback_owner_id",),
                    on_delete="SET DEFAULT",
                ),
            ),
        )
        live_with_default = await pgm.introspect_schema(pg_db, pg_db.schema)
        fks_by_cols = {fk.columns: fk for fk in live_with_default.tables["ticket"].foreign_keys}
        assert (
            fks_by_cols[("ref_tenant_id", "assignee_code")].on_delete
            == 'SET NULL ("assignee_code")'
        )
        assert any(
            fk.ref_schema == ref_schema and fk.ref_table == "ref_tenant"
            for fk in fks_by_cols.values()
        )
        assert fks_by_cols[("fallback_owner_id",)].on_delete == "SET DEFAULT"
    finally:
        await pgm.apply_ddl(pg_db, pgm.drop_schema(ref_schema, if_exists=True, cascade=True))


async def test_full_schema_evolution_ops_hazards_and_uuid_type_table(pg_db: TestDB) -> None:
    class RegionCode(Enum):
        EU = UUID("00000000-0000-0000-0000-000000000001")
        US = UUID("00000000-0000-0000-0000-000000000002")

    class RegionType(pg.TypeTable, enum=RegionCode):
        region_type_id: pg.Col[RegionCode] = pg.pk()

    class V1:
        class Product(pg.Table):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            sku: pg.Col[Annotated[str, pg.MaxLen(length=32)]] = pg.col()
            price: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.col(
                default=Decimal("0.00")
            )
            region_type_id: pg.Col[RegionCode] = pg.fk(
                RegionType.region_type_id, on_delete=pg.enums.OnDelete.RESTRICT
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

    # sync_type_table helper validation
    assert pgm.sync_type_table(RegionType).pk_pg_type == "uuid"
    with pytest.raises(ValueError, match=r"not a pg\.TypeTable"):
        pgm.sync_type_table(Account)

    # Initial sync with UUID-PK TypeTable
    await pgm.sync_schema(pg_db, (RegionType, ProductV1), title="init_product")
    seeded = await pg_db.all(pg.select(RegionType).order_by(RegionType.code.asc()))
    assert [(r.region_type_id, r.code) for r in seeded] == [
        (RegionCode.EU, "eu"),
        (RegionCode.US, "us"),
    ]

    # V2: safe varchar widening, drop default/NOT NULL/unique/check/idx/FK
    class V2:
        class Product(pg.Table):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            sku: pg.Col[Annotated[str, pg.MaxLen(length=64)]] = pg.col()
            price: pg.Col[Decimal] = pg.col()
            region_type_id: pg.Col[RegionCode] = pg.col()
            legacy_tag: pg.Col[str | None] = pg.col()
            created_at: pg.Col[datetime] = pg.col()

    ProductV2 = V2.Product

    live_v1 = await pgm.introspect_schema(pg_db, pg_db.schema, type_tables=(RegionType,))
    desired_v2 = pgm.snapshot_from_tables(RegionType, ProductV2, schema=pg_db.schema)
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
        diff_ops, version="20261203_aaaaab", title="evolve", schema=pg_db.schema, online=True
    )
    assert not any(h.code == "alter_column_type_rewrite" for h in plan_v2.hazards)

    await pgm.sync_schema(
        pg_db,
        (RegionType, ProductV2),
        title="evolve_product",
        allow_breaking=True,
        allow_destructive=True,
    )

    # Exercise typed op helpers, DropTable(cascade=True), offline DDL, and ident hazard
    class VHelper:
        class Product(pg.Table):
            product_id: pg.Col[int] = pg.pk(default=pg.identity())
            notes: pg.Col[str | None] = pg.col(default=None)

    ProductHelper = VHelper.Product

    m_helpers = pgm.Migration(
        version="20261203_aaaaac",
        title="helpers",
        ops=(
            pgm.add_column(ProductHelper.notes),
            pgm.SetColumnDefault(table="product", column="notes", default_sql="'n/a'"),
            pgm.add_unique(ProductHelper, ProductHelper.notes, name="uq_product_notes"),
            pgm.add_check(
                ProductHelper,
                pg.func("length", ProductHelper.notes, returns=int) < 200,
                name="chk_notes_len",
            ),
            pgm.drop_not_null(ProductHelper.notes),
            pgm.drop_column(ProductHelper, ProductHelper.notes),
        ),
    )
    await pgm.upgrade_schema(
        pg_db, [m_helpers], online=False, allow_breaking=True, allow_destructive=True
    )

    # Offline DDL & 63-byte identifier hazard checks via pure compile_plan
    long_ident = "x" * 70
    offline_plan = pgm.compile_plan(
        (
            pgm.SetNotNull(table="product", column="legacy_tag", constraint_name=long_ident),
            pgm.AddForeignKey(
                table="product",
                fk=pgm.FkSnapshot(
                    name="fk_prod_region",
                    columns=("region_type_id",),
                    ref_schema=pg_db.schema,
                    ref_table="region_type",
                    ref_columns=("region_type_id",),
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
        schema=pg_db.schema,
        online=False,
    )
    assert any(h.code == "identifier_too_long" for h in offline_plan.hazards)
    assert any("CASCADE" in (s.sql or "") for s in offline_plan.steps)

    # Apply DropTable(cascade=True) live to prove DDL executes cleanly
    await pgm.apply_ddl(pg_db, pgm.DropTable(table="product", cascade=True))
    assert "product" not in (await pgm.introspect_schema(pg_db, pg_db.schema)).tables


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
        pgm.create_schema("aux_schema"),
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
        pgm.analyze_table("item"),
        pgm.enable_rls("item", force=True),
        pgm.create_policy("item", name="p_tenant", using=pg.lit(True), with_check=pg.lit(True)),
        pgm.grant_schema("aux_schema", role="app_role", scope=pgm.enums.GrantScope.SCHEMA_USAGE),
        pgm.RunPython(name="backfill_fn", fn=backfill_fn),
        pgm.DropColumn(table="item", column="title"),
        pgm.RenameTable(old_name="item", new_name="archived_item"),
        pgm.DropTable(table="archived_item", cascade=True),
        pgm.drop_schema("aux_schema", if_exists=True, cascade=True),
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
    class ShapeKind(IntEnum):
        CIRCLE = 1
        SQUARE = 2

    class EvShapeKindType(pg.TypeTable, enum=ShapeKind):
        ev_shape_kind_type_id: pg.Col[ShapeKind] = pg.pk()

    class V1:
        class EvFig(pg.Table):
            ev_fig_id: pg.Col[int] = pg.pk(default=pg.identity())
            ev_shape_kind_type_id: pg.Col[ShapeKind] = pg.discriminator(
                EvShapeKindType.ev_shape_kind_type_id
            )
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 2),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Check(cls.net > 0),)

        class Circle(EvFig, variant=ShapeKind.CIRCLE):
            radius: pg.Col[int] = pg.col()

        class EvCountry(pg.Table):
            ev_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()

    assert V1.Circle is not None
    await pgm.sync_schema(
        pg_db, (EvShapeKindType, V1.EvFig, V1.EvCountry), title="ev_v1", online=False
    )

    # Evolve V1 -> V2: widen STI variants + change CHECK + alter generated expr + add UNIQUE+FK
    class V2:
        class EvFig(pg.Table):
            ev_fig_id: pg.Col[int] = pg.pk(default=pg.identity())
            ev_shape_kind_type_id: pg.Col[ShapeKind] = pg.discriminator(
                EvShapeKindType.ev_shape_kind_type_id
            )
            net: pg.Col[int] = pg.col()
            gross: pg.Col[int] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

            @classmethod
            def __generated__(cls) -> tuple[pg.Generated, ...]:
                return (pg.Generated(cls.gross, cls.net * 3),)

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.Check(cls.net > 5),)

        class Circle(EvFig, variant=ShapeKind.CIRCLE):
            radius: pg.Col[int] = pg.col()

        class Square(EvFig, variant=ShapeKind.SQUARE):
            side: pg.Col[int] = pg.col()

        class EvCountry(pg.Table):
            ev_country_id: pg.Col[int] = pg.pk(default=pg.identity())
            label: pg.Col[str] = pg.col()
            iso: pg.Col[str] = pg.col(unique=True)

    class EvCity(pg.Table):
        ev_city_id: pg.Col[int] = pg.pk(default=pg.identity())
        country_iso: pg.Col[str] = pg.fk(V2.EvCountry.iso)

    assert V2.Circle is not None
    await pgm.sync_schema(
        pg_db,
        (EvShapeKindType, V2.EvFig, V2.EvCountry, EvCity),
        title="ev_v2",
        online=False,
        allow_breaking=True,
    )

    # Verify newly widened STI variant inserts cleanly and generated column computes `net * 3`!
    sq = await pg_db.one(
        pg.insert(V2.Square).values(V2.Square(net=10, side=4)).returning(V2.Square)
    )
    assert sq.gross == 30
    assert sq.side == 4

    # Convergence invariant: planning again on live PG 18 yields ZERO ops (PG canonicalization)!
    plan_after = await pgm.plan_migration(pg_db, (EvShapeKindType, V2.EvFig, V2.EvCountry, EvCity))
    assert plan_after.ops == (), plan_after.ops
    assert (
        await pgm.check_drift(pg_db, tables=(EvShapeKindType, V2.EvFig, V2.EvCountry, EvCity))
    ).in_sync
