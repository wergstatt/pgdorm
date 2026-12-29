"""Live PostgreSQL tests for `migration rebase` and `migration squash` CLI workflows."""

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Region

pytestmark = pytest.mark.integration


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_cli_rebase_and_squash_online_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert pg_db.schema is not None
    migs_dir = tmp_path / "migs"
    common = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
        "--dir",
        str(migs_dir),
    ]

    # 1. Online rebase when DB has 0 applied migrations reports clean no-op (text & json)
    migs_dir.mkdir()
    rc, out, err = await _invoke(capsys, "migration", "rebase", *common)
    assert rc == 0, err
    assert "No applied migrations" in out
    rc, out_j, err = await _invoke(capsys, "migration", "rebase", *common, "--json")
    assert rc == 0, err
    assert json.loads(out_j)["after_version"] is None

    # 2. Render initial migration + apply it on PG
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "init_schema",
        *common,
    )
    assert rc == 0, err
    init_mig = pgdm.discover_migrations(migs_dir)[0]
    rc, _, err = await _invoke(capsys, "migration", "upgrade", *common)
    assert rc == 0, err

    # 3. Simulate a stale feature-branch migration that sorts BEFORE the already-applied init_mig
    stale_path = migs_dir / "20200101_aaaaaa_feature_col.py"
    stale_path.write_text(
        "# Feature branch migration comment\n"
        "import pgdorm.migrate as pgdm\n\n"
        "M_20200101_AAAAAA_FEATURE_COL = pgdm.Migration(\n"
        "    version='20200101_aaaaaa',\n"
        "    title='feature_col',\n"
        "    ops=(\n"
        "        pgdm.AddColumn(\n"
        "            table='account',\n"
        "            column=pgdm.ColumnSnapshot(\n"
        "                name='branch_tag', pg_type='text', nullable=True\n"
        "            ),\n"
        "        ),\n"
        "    ),\n"
        ")\n",
        encoding="utf-8",
    )

    # Online rebase refuses explicit already-applied target
    rc_refuse, _, err_refuse = await _invoke(
        capsys, "migration", "rebase", "--rev", init_mig.version, *common
    )
    assert rc_refuse == 1
    assert "already-applied" in err_refuse

    # Online rebase auto-detects stale unapplied migration and rewrites it past init_mig
    rc, out_reb, err = await _invoke(capsys, "migration", "rebase", *common)
    assert rc == 0, err
    assert "Rebased 20200101_aaaaaa ->" in out_reb
    assert not stale_path.exists()

    # Rebased migration now applies cleanly via `migration upgrade`!
    rc, _, err = await _invoke(capsys, "migration", "upgrade", *common)
    assert rc == 0, err
    migs_after_reb = pgdm.discover_migrations(migs_dir)
    assert len(migs_after_reb) == 2

    # 4. Online `migration squash --through <tip>` refuses live-applied VERSIONED without --force
    rc_guard, _, err_guard = await _invoke(
        capsys, "migration", "squash", "--through", migs_after_reb[-1].version, *common
    )
    assert rc_guard == 1
    assert "live-applied VERSIONED" in err_guard

    # Online squash with --dsn and WITHOUT --app runs live-applied guard + concatenation
    no_app_dir = tmp_path / "no_app_migs"
    no_app_dir.mkdir()
    for p in migs_dir.glob("*.py"):
        (no_app_dir / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    rc_noapp, out_noapp, err_noapp = await _invoke(
        capsys,
        "migration",
        "squash",
        "--through",
        migs_after_reb[-1].version,
        "--force",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
        "--dir",
        str(no_app_dir),
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_noapp == 0, err_noapp
    assert "concatenated" in out_noapp

    # With `--force` + `--app` + `--dsn`, squashes via PG-canonicalized model-diff!
    rc_sq, out_sq, err_sq = await _invoke(
        capsys,
        "migration",
        "squash",
        "--through",
        migs_after_reb[-1].version,
        "--title",
        "squashed_v1",
        "--force",
        *common,
    )
    assert rc_sq == 0, err_sq
    assert "model-diff" in out_sq
    squashed = pgdm.discover_migrations(migs_dir)
    assert len(squashed) == 1
    assert squashed[0].version == migs_after_reb[-1].version
    assert squashed[0].after_snapshot_hash is not None


class _SquashedMigration(pgdm.Migration):
    """Test helper attaching `replaces` onto a `Migration` for squash-upgrade verification."""

    __slots__ = ("replaces",)

    def __init__(
        self,
        *,
        version: str,
        title: str,
        ops: Sequence[pgdm.MigrationOp],
        replaces: Sequence[str],
    ) -> None:
        super().__init__(version=version, title=title, ops=ops)
        object.__setattr__(self, "replaces", tuple(replaces))


def _five_step_chain() -> tuple[tuple[pgdm.Migration, ...], tuple[pgdm.Migration, ...]]:
    snap = pgdm.snapshot_from_tables(Region, schema="core")
    v1 = "20260901_aaaaaa"
    v2 = "20260901_aaaaab"
    v3 = "20260901_aaaaac"
    v4 = "20260901_aaaaad"
    v5 = "20260901_aaaaae"
    m1_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.CreateSchema(schema="core", if_not_exists=True),
        pgdm.CreateTable(table=snap.tables["region"]),
    )
    m2_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.AddColumn(
            table="core.region",
            column=pgdm.ColumnSnapshot(name="c1", pg_type="text", nullable=True),
        ),
    )
    m3_ops: tuple[pgdm.MigrationOp, ...] = (
        pgdm.AddColumn(
            table="core.region",
            column=pgdm.ColumnSnapshot(name="c2", pg_type="text", nullable=True),
        ),
    )
    m1 = pgdm.Migration(version=v1, title="create_region", ops=m1_ops)
    m2 = pgdm.Migration(version=v2, title="add_c1", ops=m2_ops)
    m3 = pgdm.Migration(version=v3, title="add_c2", ops=m3_ops)
    m4 = pgdm.Migration(
        version=v4,
        title="add_c3",
        ops=(
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="c3", pg_type="text", nullable=True),
            ),
        ),
    )
    m5 = pgdm.Migration(
        version=v5,
        title="add_c4",
        ops=(
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="c4", pg_type="text", nullable=True),
            ),
        ),
    )
    squashed = _SquashedMigration(
        version=v3,
        title="squashed_initial",
        ops=(*m1_ops, *m2_ops, *m3_ops),
        replaces=(v1, v2, v3),
    )
    return (m1, m2, m3, m4, m5), (squashed, m4, m5)


async def test_squash_replaces_upgrade_empty_up_to_date_and_midway_databases(
    pg_db: TestDB,
) -> None:
    """Squashing 3 of 5 migrations handles empty, up-to-date, partial, and post-squash DBs."""
    full_chain, squashed_chain = _five_step_chain()
    m1, m2, m3, m4, m5 = full_chain
    sq_m3 = squashed_chain[0]

    async def _reset() -> None:
        await pg_db.drop_schema("core", cascade=True)
        await pg_db.execute(
            pgd.delete(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
        )

    # 1. Empty database: applies squashed_v3, v4, v5; subsequent upgrade is no-op.
    await pg_db.drop_schema("core", cascade=True)
    dry_empty = await pgdm.plan_upgrade(pg_db, squashed_chain, schema="core")
    assert [m.migration.version for m in dry_empty.migrations] == [
        m3.version,
        m4.version,
        m5.version,
    ]
    applied_empty = await pgdm.upgrade_schema(pg_db, squashed_chain, schema="core")
    assert [r.version for r in applied_empty] == [m3.version, m4.version, m5.version]
    assert await pgdm.upgrade_schema(pg_db, squashed_chain, schema="core") == []

    # Post-squash DB still enforces checksum if squashed migration is tampered with.
    tampered_sq = _SquashedMigration(
        version=m3.version,
        title="squashed_initial",
        ops=(pgdm.AnalyzeTable(table="core.region"),),
        replaces=(m1.version, m2.version, m3.version),
    )
    with pytest.raises(pgdm.ChecksumMismatchError):
        await pgdm.upgrade_schema(pg_db, (tampered_sq, m4, m5), schema="core")

    # 2. Pre-squash database up to date through v3: skips squashed v3, applies v4 and v5.
    await _reset()
    await pgdm.upgrade_schema(pg_db, (m1, m2, m3), schema="core")
    dry_uptodate = await pgdm.plan_upgrade(pg_db, squashed_chain, schema="core")
    assert [m.migration.version for m in dry_uptodate.migrations] == [m4.version, m5.version]
    applied_next = await pgdm.upgrade_schema(pg_db, squashed_chain, schema="core")
    assert [r.version for r in applied_next] == [m4.version, m5.version]
    assert await pgdm.upgrade_schema(pg_db, squashed_chain, schema="core") == []
    snap = await pgdm.introspect_schema(pg_db, "core")
    assert {"c1", "c2", "c3", "c4"} <= set(snap.tables["region"].column_map())

    # 3. Pre-squash database already up to date through v5: clean no-op.
    await _reset()
    await pgdm.upgrade_schema(pg_db, full_chain, schema="core")
    assert await pgdm.upgrade_schema(pg_db, squashed_chain, schema="core") == []

    # 4. Pre-squash database stopped in the middle (only v1, v2 applied): fails clearly.
    await _reset()
    await pgdm.upgrade_schema(pg_db, (m1, m2), schema="core")
    with pytest.raises(pgdm.HistoryDivergenceError, match=r"pre-squash"):
        await pgdm.plan_upgrade(pg_db, squashed_chain, schema="core")
    with pytest.raises(pgdm.HistoryDivergenceError, match=r"pre-squash"):
        await pgdm.upgrade_schema(pg_db, squashed_chain, schema="core")

    # 5. Database baselined at v2 then upgraded to v3: v1..v3 all satisfied -> applies v4, v5.
    await _reset()
    await pgdm.upgrade_schema(pg_db, (m1, m2), schema="core")
    await pg_db.execute(
        pgd.delete(pgdm.MigrationRecord).where(pgdm.MigrationRecord.target_schema == "core")
    )
    await pgdm.baseline_schema(pg_db, schema="core", version=m2.version, title="base_v2")
    await pgdm.upgrade_schema(pg_db, (m1, m2, m3), schema="core")
    dry_base = await pgdm.plan_upgrade(pg_db, (sq_m3, m4, m5), schema="core")
    assert [m.migration.version for m in dry_base.migrations] == [m4.version, m5.version]
    applied_base = await pgdm.upgrade_schema(pg_db, (sq_m3, m4, m5), schema="core")
    assert [r.version for r in applied_base] == [m4.version, m5.version]


async def test_migration_app_loads_broken_hash_chain_and_enforces_at_use_time(
    pg_db: TestDB,
) -> None:
    """App construction allows broken snapshot chains (for rebase), while plan/upgrade reject it."""
    m1 = pgdm.Migration(
        version="20260902_aaaaaa",
        title="branch_a",
        ops=(),
        after_snapshot_hash="a" * 64,
    )
    m2 = pgdm.Migration(
        version="20260902_aaaaab",
        title="branch_b",
        ops=(),
        before_snapshot_hash="b" * 64,
    )
    # Construction succeeds for broken snapshot hash chains, still rejects duplicates/out-of-order.
    app = pgdm.MigrationApp(pgd.Registry(Region), migrations=(m1, m2))
    assert len(app.migrations) == 2

    with pytest.raises(pgdm.HistoryDivergenceError, match="Duplicate"):
        pgdm.MigrationApp(pgd.Registry(Region), migrations=(m1, m1))
    with pytest.raises(pgdm.HistoryDivergenceError, match="out of order"):
        pgdm.MigrationApp(pgd.Registry(Region), migrations=(m2, m1))

    # Use-time methods enforce full snapshot chain integrity.
    with pytest.raises(pgdm.HistoryDivergenceError, match="snapshot chain broken"):
        await app.upgrade(pg_db)
    with pytest.raises(pgdm.HistoryDivergenceError, match="snapshot chain broken"):
        await app.plan_upgrade(pg_db)
    with pytest.raises(pgdm.HistoryDivergenceError, match="snapshot chain broken"):
        await app.plan(pg_db)
    with pytest.raises(pgdm.HistoryDivergenceError, match="snapshot chain broken"):
        app.plan_offline()
