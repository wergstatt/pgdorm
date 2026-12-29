import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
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
)

_REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_versioned_migration_rename_run_python_checksum_and_render(pg_db: TestDB) -> None:
    plan1 = await pgdm.plan_migration(pg_db, (Account,), title="init_accounts")

    # Verify render_python_migration() emits valid executable Python Migration value!
    rendered_src = pgdm.render_python_migration(plan1, var_name="M0001_INIT")
    ns: dict[str, Any] = {}
    exec(rendered_src, ns)
    m0001 = ns["M0001_INIT"]
    assert isinstance(m0001, pgdm.Migration)

    class _VRenamed:
        class Account(pgd.Table, schema="public"):
            account_id: pgd.Col[int] = pgd.pk()
            email: pgd.Col[str] = pgd.col(unique=True)
            display_name: pgd.Col[str] = pgd.col()

    AccountRenamed = _VRenamed.Account

    async def _backfill_display(tx: pgd.Transaction) -> None:
        await tx.execute(
            pgd.update(AccountRenamed)
            .set(display_name=pgd.func("upper", AccountRenamed.display_name))
            .allow_full_table(reason="uppercase display_name during migration")
        )

    v2 = pgdm.new_migration_version()
    m0002 = pgdm.Migration(
        version=v2,
        title="rename_and_backfill",
        ops=(
            pgdm.RenameColumn(table="account", old_name="full_name", new_name="display_name"),
            pgdm.RunPython(name="upper_display", fn=_backfill_display),
        ),
    )

    applied1 = await pgdm.upgrade_schema(pg_db, [m0001])
    assert len(applied1) == 1
    await pg_db.execute(
        pgd.insert(Account).values(Account(email="grace@example.com", full_name="Grace"))
    )

    applied2 = await pgdm.upgrade_schema(
        pg_db, [m0001, m0002], policy=pgdm.MigrationPolicy(allow_breaking=True)
    )
    assert len(applied2) == 1
    assert applied2[0].version == v2

    rows = await pg_db.all(pgd.select(AccountRenamed).columns(AccountRenamed.display_name))
    assert rows == [("GRACE",)]

    # Fixing a typo in title alone does NOT trip ChecksumMismatchError
    m0002_retitled = pgdm.Migration(version=v2, title="Rename and backfill", ops=m0002.ops)
    assert await pgdm.upgrade_schema(pg_db, [m0001, m0002_retitled]) == []

    m0002_tampered = pgdm.Migration(
        version=v2,
        title="rename_and_backfill",
        ops=(pgdm.RenameColumn(table="account", old_name="full_name", new_name="other_name"),),
    )
    with pytest.raises(pgdm.ChecksumMismatchError):
        await pgdm.upgrade_schema(
            pg_db, [m0001, m0002_tampered], policy=pgdm.MigrationPolicy(allow_breaking=True)
        )

    # verify_checksums=False bypasses checksum mismatch cleanly (0 pending migrations)
    assert (
        await pgdm.upgrade_schema(
            pg_db,
            [m0001, m0002_tampered],
            policy=pgdm.MigrationPolicy(allow_breaking=True, verify_checksums=False),
        )
        == []
    )

    with pytest.raises(pgdm.HistoryDivergenceError):
        await pgdm.upgrade_schema(pg_db, [m0001])

    # Inserting an unapplied migration whose version precedes an already-applied version fails
    m_inserted_before = pgdm.Migration(
        version="20200101_aaaaaa",
        title="retroactive_insert",
        ops=(),
    )
    with pytest.raises(pgdm.HistoryDivergenceError, match="precedes already-applied"):
        await pgdm.upgrade_schema(pg_db, [m_inserted_before, m0001, m0002])


async def test_baseline_adoption_and_pre_baseline_skip(pg_db: TestDB) -> None:
    await pg_db.create_all(OrderStatusType, Account, Order)

    async def _must_not_run(_tx: pgd.Transaction) -> None:
        raise AssertionError("pre-baseline migration must be skipped")

    m_old = pgdm.Migration(
        version="20260101_aaaaaa",
        title="pre_baseline_ignored",
        ops=(pgdm.RunPython(name="must_be_skipped", fn=_must_not_run),),
    )
    m_base = pgdm.Migration(
        version="20260102_aaaaaa",
        title="baseline_point",
        ops=(pgdm.RunPython(name="also_skipped", fn=_must_not_run),),
    )
    m_next = pgdm.Migration(
        version="20260103_aaaaaa",
        title="post_baseline_col",
        ops=(
            pgdm.AddColumn(
                table="account",
                column=pgdm.ColumnSnapshot(name="locale", pg_type="text", nullable=True),
            ),
        ),
    )

    base = await pgdm.baseline_schema(
        pg_db,
        (OrderStatusType, Account, Order),
        title="existing_prod",
        as_of=m_base,
    )
    assert base.migration_mode_type_id is pgdm.MigrationMode.BASELINE
    assert base.version == m_base.version
    assert (await pgdm.check_drift(pg_db, tables=(OrderStatusType, Account, Order))).in_sync
    assert (await pgdm.plan_migration(pg_db, (OrderStatusType, Account, Order))).ops == ()

    applied = await pgdm.upgrade_schema(pg_db, [m_old, m_base, m_next])
    assert [r.version for r in applied] == ["20260103_aaaaaa"]
    assert (
        "locale"
        in (await pgdm.introspect_schema(pg_db, pg_db.schema)).tables["account"].column_map()
    )


# ---------------------------------------------------------------------------
# Bonus Scenario 21: Migration functions statically reject ReadPool in `ty`
# ---------------------------------------------------------------------------


def test_migration_functions_reject_read_pool_statically_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_migrator.py"
    bad.write_text(
        "import pgdorm as pgd\n"
        "from pgdorm import typing as pgt\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.integration.migrations.schema import Account\n"
        "\n"
        "async def bad(ro: pgt.ReadPool) -> None:\n"
        "    await pgdm.sync_schema(ro, (Account,), title='bad')\n"
        "    await pgdm.upgrade_schema(ro, ())\n",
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
# Cross-schema FKs and render round-trip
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
    live = await pgdm.introspect_schema(pg_db, "desk")
    desired = pgdm.snapshot_from_tables(Guest, RatePlan, StayQuote, schema="desk")
    assert (
        pgdm.diff_snapshots(
            pgdm.SchemaSnapshot(
                schema="desk",
                tables={
                    "rate_plan": live.tables["rate_plan"],
                    "stay_quote": live.tables["stay_quote"],
                },
            ),
            pgdm.SchemaSnapshot(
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
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddColumn(
            table="stay_quote",
            column=pgdm.ColumnSnapshot(
                name="fallback_region_id", pg_type="bigint", nullable=False, default_sql="1"
            ),
        ),
        schema="desk",
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddForeignKey(
            table="stay_quote",
            fk=pgdm.FkSnapshot(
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
    live_with_default = await pgdm.introspect_schema(pg_db, "desk")
    fks_by_cols = {fk.columns: fk for fk in live_with_default.tables["stay_quote"].foreign_keys}
    assert fks_by_cols[("dormitory_id", "rate_plan_id")].on_delete == "SET NULL (rate_plan_id)"
    assert any(
        fk.ref_schema == "core" and fk.ref_table == "dormitory" for fk in fks_by_cols.values()
    )
    assert fks_by_cols[("fallback_region_id",)].on_delete == "SET DEFAULT"


def test_render_python_migration_round_trip_for_all_ops() -> None:
    async def backfill_fn(tx: pgd.Transaction) -> None:
        await tx.all(pgd.select_expr(pgd.lit(1)))

    tbl = pgdm.TableSnapshot(
        name="item",
        columns=(
            pgdm.ColumnSnapshot(name="item_id", pg_type="bigint", primary_key=True, identity=True),
            pgdm.ColumnSnapshot(name="code", pg_type="text", nullable=False),
        ),
    )
    all_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreateSchema(schema="aux_schema"),
        pgdm.CreateTable(table=tbl, defer_fks=()),
        pgdm.AddColumn(
            table="item",
            column=pgdm.ColumnSnapshot(name="label", pg_type="text", nullable=True),
        ),
        pgdm.SetColumnDefault(table="item", column="label", default_sql="'none'"),
        pgdm.DropColumnDefault(table="item", column="label"),
        pgdm.SetNotNull(table="item", column="label", constraint_name="item_label_nn"),
        pgdm.DropNotNull(table="item", column="label"),
        pgdm.AlterColumnType(
            table="item",
            column="label",
            old_type="character varying(32)",
            new_type="text",
            using_sql="label::text",
        ),
        pgdm.RenameColumn(table="item", old_name="label", new_name="title"),
        pgdm.AddForeignKey(
            table="item",
            fk=pgdm.FkSnapshot(
                name="fk_item_parent",
                columns=("item_id",),
                ref_schema="public",
                ref_table="item",
                ref_columns=("item_id",),
            ),
        ),
        pgdm.AddCheck(
            table="item",
            check=pgdm.CheckSnapshot(name="chk_code", expr_sql="length(code) > 0"),
        ),
        pgdm.AddUnique(
            table="item",
            unique=pgdm.UniqueSnapshot(name="uq_code", columns=("code",)),
        ),
        pgdm.ValidateConstraint(table="item", name="chk_code"),
        pgdm.DropConstraint(table="item", name="chk_code"),
        pgdm.CreateIndex(
            table="item",
            index=pgdm.IndexSnapshot(name="idx_item_title", columns=("title",)),
            partitioned=False,
        ),
        pgdm.DropIndex(table="item", name="idx_item_title", partitioned=False),
        pgdm.SyncTypeTable(
            table="status",
            pk_column="status_id",
            pk_pg_type="integer",
            seeds=(("1", "open"),),
        ),
        pgdm.AnalyzeTable(table="item"),
        pgdm.EnableRls(table="item", force=True),
        pgdm.ForceRls(table="item", force=True),
        pgdm.RunPython(name="backfill_fn", fn=backfill_fn),
        pgdm.DropColumn(table="item", column="title"),
        pgdm.RenameTable(old_name="item", new_name="archived_item"),
        pgdm.DropTable(table="archived_item", cascade=True),
        pgdm.DropSchema(schema="aux_schema", if_exists=True, cascade=True),
    )

    plan = pgdm.compile_plan(
        all_ops, version="20261203_aaaadj", title="full_catalog", schema="public"
    )
    rendered = pgdm.render_python_migration(plan)

    ns: dict[str, Any] = {"pg": pgd, "backfill_fn": backfill_fn}
    exec(rendered, ns)
    rehydrated = ns["M_20261203_AAAADJ_FULL_CATALOG"]
    assert isinstance(rehydrated, pgdm.Migration)
    assert rehydrated.ops == all_ops

    plan2 = pgdm.compile_plan(
        rehydrated.ops, version=rehydrated.version, title=rehydrated.title, schema="public"
    )
    assert plan2.checksum == plan.checksum
    assert [s.sql for s in plan2.steps] == [s.sql for s in plan.steps]


async def test_run_python_migration_relocated_folder_and_legacy_ledger_checksum_live(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    import shutil

    mig_src = (
        "import pgdorm.migrate as pgdm\n\n"
        "async def run_hook(pool):\n"
        "    return None\n\n"
        "M_HOOK = pgdm.Migration(\n"
        "    version='20261229_aaaaaa',\n"
        "    title='run_hook',\n"
        "    ops=(pgdm.RunPython(name='run_hook', fn=run_hook),),\n"
        ")\n"
    )
    proj_a = tmp_path / "proj_a"
    migs_a = proj_a / "migrations"
    migs_a.mkdir(parents=True)
    (migs_a / "20261229_aaaaaa_run_hook.py").write_text(mig_src, encoding="utf-8")

    # 1. Apply from proj_a, copy to proj_b, and verify upgrade + status succeed cleanly.
    loaded_a = pgdm.discover_migrations(migs_a)
    recs = await pgdm.upgrade_schema(pg_db, loaded_a, schema="public")
    assert len(recs) == 1
    assert recs[0].checksum == loaded_a[0].checksum

    proj_b = tmp_path / "proj_b"
    shutil.copytree(proj_a, proj_b)
    migs_b = proj_b / "migrations"
    loaded_b = pgdm.discover_migrations(migs_b)
    assert loaded_b[0].checksum == loaded_a[0].checksum
    assert await pgdm.upgrade_schema(pg_db, loaded_b, schema="public") == []

    # 2. Simulate an existing DB ledger carrying the legacy path-hashed checksum from proj_a:
    #    status accepts it, upgrade from proj_a rewrites ledger to the new checksum,
    #    and proj_b then upgrades without error.
    await pg_db.execute(
        pgd.update(pgdm.MigrationRecord)
        .set(checksum=loaded_a[0].legacy_checksum)
        .where(pgdm.MigrationRecord.migration_record_id == recs[0].migration_record_id)
    )
    app_mod = tmp_path / "reloc_app.py"
    app_mod.write_text(
        "from pathlib import Path\n"
        "import pgdorm.migrate as pgdm\n"
        "APP = pgdm.MigrationApp(\n"
        f"    schemas=('public',), tables=(), migrations_dir=Path({str(migs_a)!r})\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    capsys.readouterr()
    rc_legacy = await pgdm.run_cli(
        ["status", "--app", "reloc_app:APP", "--dsn", pg_db.dsn, "--json"]
    )
    assert rc_legacy == 0
    status_legacy = json.loads(capsys.readouterr().out)
    assert status_legacy["checksum_mismatches"] == []

    assert await pgdm.upgrade_schema(pg_db, loaded_a, schema="public") == []
    refreshed = await pg_db.one(
        pgd.select(pgdm.MigrationRecord).where(
            pgdm.MigrationRecord.migration_record_id == recs[0].migration_record_id
        )
    )
    assert refreshed.checksum == loaded_a[0].checksum
    # Also exercise 0-row / non-matching WHERE branch on legacy checksum refresh
    import importlib

    upg_mod = importlib.import_module("pgdorm.migrate._exec._upgrade")
    await upg_mod._maybe_refresh_legacy_checksum(
        pg_db,
        loaded_a[0],
        pgdm.MigrationRecord(
            migration_record_id=-1,
            target_schema=refreshed.target_schema,
            version=refreshed.version,
            title=refreshed.title,
            migration_mode_type_id=refreshed.migration_mode_type_id,
            migration_status_type_id=refreshed.migration_status_type_id,
            checksum=loaded_a[0].legacy_checksum,
        ),
    )
    assert await pgdm.upgrade_schema(pg_db, loaded_b, schema="public") == []

    # 3. Genuine edit to an applied migration is still rejected by upgrade and status.
    (migs_a / "20261229_aaaaaa_run_hook.py").write_text(
        mig_src.replace("run_hook", "run_hook_changed"), encoding="utf-8"
    )
    edited = pgdm.discover_migrations(migs_a)
    with pytest.raises(pgdm.ChecksumMismatchError):
        await pgdm.upgrade_schema(pg_db, edited, schema="public")
    capsys.readouterr()
    rc_bad = await pgdm.run_cli(["status", "--app", "reloc_app:APP", "--dsn", pg_db.dsn, "--json"])
    assert rc_bad == 2
    status_bad = json.loads(capsys.readouterr().out)
    assert status_bad["checksum_mismatches"] == ["20261229_aaaaaa"]
