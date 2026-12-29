"""Unit tests for monotonic versioning, file discovery, `rebase`, and `squash`."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._plan as pgm_plan
from pgdorm import typing as pgt
from tests.test_support.dorm import Dormitory, Region

pytestmark = pytest.mark.unit


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_next_migration_version_after_monotonic_and_clock_skew() -> None:
    # Past `after_ver` uses live wall clock and stays monotonic
    v_live = pgm_plan.next_migration_version_after("20200101_aaaaaa")
    assert v_live > "20200101_aaaaaa"

    future_ver = "20990101_aaaaaa"
    v1 = pgm_plan.next_migration_version_after(future_ver)
    v2 = pgm_plan.next_migration_version_after(v1)
    assert v1 > future_ver
    assert v2 > v1
    assert pgm_plan.parse_migration_version(v1) > pgm_plan.parse_migration_version(future_ver)
    # Stepping past a future version must not poison process-wide `new_migration_version()`
    assert pgdm.new_migration_version() < future_ver

    # Explicit `now` earlier than `after_ver` still steps past `after_ver`
    past_now = datetime(2020, 1, 1, 0, 0, 0, tzinfo=UTC)
    v_past = pgm_plan.next_migration_version_after(future_ver, now=past_now)
    assert v_past > future_ver

    # Explicit `now` later than `after_ver` uses `now`
    later_now = datetime(2099, 6, 15, 12, 0, 0, tzinfo=UTC)
    v_later = pgm_plan.next_migration_version_after(future_ver, now=later_now)
    assert v_later == pgm_plan.format_migration_version(later_now)

    # Naive datetime rejected
    with pytest.raises(ValueError, match="timezone-aware"):
        pgm_plan.next_migration_version_after(future_ver, now=datetime(2099, 1, 1))

    # Invalid canonical version rejected
    with pytest.raises(ValueError, match="Invalid UTC migration version"):
        pgm_plan.next_migration_version_after("not_a_version")


def test_discover_migration_files_ignores_broken_chain_and_underscores(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        pgm_plan.discover_migration_files(tmp_path / "missing")

    (tmp_path / "_helper.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "20260101_aaaaaa_first.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_FIRST = pgdm.Migration(\n"
        "    version='20260101_aaaaaa',\n"
        "    title='first',\n"
        "    ops=(),\n"
        "    after_snapshot_hash='hash_a',\n"
        ")\n",
        encoding="utf-8",
    )
    (tmp_path / "20260102_aaaaaa_second.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_SECOND = pgdm.Migration(\n"
        "    version='20260102_aaaaaa',\n"
        "    title='second',\n"
        "    ops=(),\n"
        "    before_snapshot_hash='hash_mismatch',\n"
        ")\n",
        encoding="utf-8",
    )
    found = pgm_plan.discover_migration_files(tmp_path)
    assert [f.migration.version for f in found] == ["20260101_aaaaaa", "20260102_aaaaaa"]
    assert [f.var_name for f in found] == ["M_FIRST", "M_SECOND"]


def test_rebase_preserves_python_policy_comments_and_clears_hashes(tmp_path: Path) -> None:
    # File 1: custom RunPython + CreatePolicy + comments + annotated assignment + multiline hashes
    f1 = tmp_path / "20260101_aaaaaa_data_and_policy.py"
    f1.write_text(
        "# Top comment must survive verbatim — ümlaut check\n"
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n\n"
        "async def backfill_rows(tx: pgd.Transaction) -> None:\n"
        "    # Inner comment preserved\n"
        "    _ = tx\n\n"
        "M_20260101_AAAAAA_DATA_AND_POLICY: pgdm.Migration = pgdm.Migration(\n"
        "    version='20260101_aaaaaa',\n"
        "    title='data_and_policy',\n"
        "    ops=(\n"
        "        pgdm.RunPython(name='backfill_rows', fn=backfill_rows),\n"
        "        pgdm.CreatePolicy(table='region', name='p_read', using=pgd.lit(True)),\n"
        "    ),\n"
        "    before_snapshot_hash='old_before_hash',\n"
        "    after_snapshot_hash='old_after_hash',\n"
        ")\n",
        encoding="utf-8",
    )
    # File 2: inline hash + multiline hash + custom filename without version + None hash untouched
    f2 = tmp_path / "custom_inline.py"
    f2.write_text(
        "import pgdorm.migrate as pgdm\n"
        "CUSTOM_MIG = pgdm.Migration("
        "version='20260102_aaaaaa', title='inline_mig', ops=(), "
        "before_snapshot_hash=(\n"
        "    'multi_'\n"
        "    'line_hash'\n"
        "), after_snapshot_hash='inline_hash')\n"
        "NONE_MIG = pgdm.Migration(version='20260103_aaaaaa', title='none_mig', ops=(), "
        "before_snapshot_hash=None)\n",
        encoding="utf-8",
    )

    res = pgm_plan.rebase_migration_files(
        tmp_path,
        after_version="20990101_aaaaaa",
    )
    assert len(res.rebased) == 3
    assert len(res.warnings) == 2

    r1, r2, r3 = res.rebased
    assert r1.old_version == "20260101_aaaaaa"
    assert r1.new_version > "20990101_aaaaaa"
    assert r2.new_version > r1.new_version
    assert r3.new_version > r2.new_version
    assert not f1.exists()
    assert r1.new_path.exists()
    assert r1.new_path.name == f"{r1.new_version}_data_and_policy.py"
    assert r1.cleared_snapshot_hashes is True

    rewritten_1 = r1.new_path.read_text(encoding="utf-8")
    assert "# Top comment must survive verbatim — ümlaut check" in rewritten_1
    assert "async def backfill_rows(tx: pgd.Transaction) -> None:" in rewritten_1
    assert "# Inner comment preserved" in rewritten_1
    assert "pgdm.CreatePolicy(table='region', name='p_read', using=pgd.lit(True))" in rewritten_1
    assert f"M_{r1.new_version.upper()}_DATA_AND_POLICY" in rewritten_1
    assert "old_before_hash" not in rewritten_1
    assert "old_after_hash" not in rewritten_1

    assert r2.new_path == f2
    rewritten_2 = f2.read_text(encoding="utf-8")
    assert "after_snapshot_hash=None" in rewritten_2
    assert "inline_hash" not in rewritten_2

    # Re-discovered migrations load cleanly with new monotonic versions and None hashes
    reloaded = pgdm.discover_migrations(tmp_path)
    assert [m.version for m in reloaded] == [r1.new_version, r2.new_version, r3.new_version]
    assert all(m.before_snapshot_hash is None and m.after_snapshot_hash is None for m in reloaded)

    # Re-running rebase against the same after_version is now a no-op
    noop = pgm_plan.rebase_migration_files(tmp_path, after_version="20990101_aaaaaa")
    assert noop.rebased == ()
    assert noop.warnings == ()


def test_rebase_error_guards(tmp_path: Path) -> None:
    m1 = tmp_path / "20260101_aaaaaa_applied.py"
    m1.write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_ONE = pgdm.Migration(version='20260101_aaaaaa', title='applied', ops=())\n",
        encoding="utf-8",
    )

    with pytest.raises(pgdm.MigrationError, match="Invalid UTC migration version"):
        pgm_plan.rebase_migration_files(tmp_path, after_version="bad_ver")

    with pytest.raises(pgdm.MigrationError, match="Cannot rebase already-applied"):
        pgm_plan.rebase_migration_files(
            tmp_path,
            after_version="20260105_aaaaaa",
            applied_versions=frozenset({"20260101_aaaaaa"}),
            targets=("20260101_aaaaaa",),
        )

    with pytest.raises(pgdm.MigrationError, match="not found"):
        pgm_plan.rebase_migration_files(
            tmp_path,
            after_version="20260105_aaaaaa",
            targets=("20260109_aaaaaa",),
        )

    # Explicit target succeeds when unapplied (no hashes -> no warnings)
    ok = pgm_plan.rebase_migration_files(
        tmp_path,
        after_version="20260105_aaaaaa",
        targets=("20260101_aaaaaa",),
    )
    assert len(ok.rebased) == 1
    assert ok.warnings == ()

    # Dynamic factory (non-Call assignment or missing version= keyword) fails cleanly
    bad_dir = tmp_path / "bad_assign"
    bad_dir.mkdir()
    (bad_dir / "20260101_aaaaaa_dyn.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "def _mk(): return pgdm.Migration(version='20260101_aaaaaa', title='dyn', ops=())\n"
        "M_DYN = _mk()\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.MigrationError, match="no `version=` keyword"):
        pgm_plan.rebase_migration_files(bad_dir, after_version="20260105_aaaaaa")

    bad_dir2 = tmp_path / "bad_non_assign"
    bad_dir2.mkdir()
    (bad_dir2 / "20260101_aaaaaa_exec.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "globals()['M_HID'] = pgdm.Migration(version='20260101_aaaaaa', title='hid', ops=())\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.MigrationError, match="could not locate top-level"):
        pgm_plan.rebase_migration_files(bad_dir2, after_version="20260105_aaaaaa")

    dup_dir = tmp_path / "dup_versions"
    dup_dir.mkdir()
    (dup_dir / "20260101_aaaaaa_first.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_FIRST = pgdm.Migration(version='20260101_aaaaaa', title='first', ops=())\n",
        encoding="utf-8",
    )
    (dup_dir / "20260101_aaaaaa_second.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_SECOND = pgdm.Migration(version='20260101_aaaaaa', title='second', ops=())\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.HistoryDivergenceError, match="Duplicate migration version"):
        pgm_plan.rebase_migration_files(
            dup_dir,
            after_version="20260105_aaaaaa",
            targets=("20260101_aaaaaa",),
        )


def test_squash_prefix_concatenation_model_diff_and_guards(tmp_path: Path) -> None:
    snap_reg = pgdm.snapshot_from_tables(Region, schema="core").tables["region"]
    m1_plan = pgdm.compile_plan(
        (
            pgdm.CreateSchema(schema="core", if_not_exists=True),
            pgdm.CreateTable(table=snap_reg),
        ),
        schema="core",
        version="20260101_aaaaaa",
        title="create_region",
    )
    m2_plan = pgdm.compile_plan(
        (
            pgdm.AddColumn(
                table="region",
                column=pgdm.ColumnSnapshot(name="temp_note", pg_type="text", nullable=True),
            ),
        ),
        schema="core",
        version="20260102_aaaaaa",
        title="add_temp_note",
    )
    m3_plan = pgdm.compile_plan(
        (pgdm.DropColumn(table="region", column="temp_note"),),
        schema="core",
        version="20260103_aaaaaa",
        title="drop_temp_note",
    )

    def _write_chain(target_dir: Path) -> None:
        target_dir.mkdir(parents=True, exist_ok=True)
        for plan, bh, ah in (
            (m1_plan, "h0", "h1"),
            (m2_plan, "h1", "h2"),
            (m3_plan, "h2", "h3"),
        ):
            src = pgdm.render_python_migration(
                pgt.MigrationPlan(
                    version=plan.version,
                    title=plan.title,
                    ops=plan.ops,
                    steps=plan.steps,
                    hazards=plan.hazards,
                    checksum=plan.checksum,
                    before_snapshot_hash=bh,
                    after_snapshot_hash=ah,
                )
            )
            (target_dir / f"{plan.slug}.py").write_text(src, encoding="utf-8")

    # 1. Strict prefix squash (M1..M2, leaving M3 intact) concatenates ops & preserves h0..h2
    d_prefix = tmp_path / "prefix"
    _write_chain(d_prefix)
    res_prefix = pgm_plan.squash_migration_files(
        d_prefix,
        through="20260102_aaaaaa",
        title="init_with_note",
    )
    assert res_prefix.used_model_diff is False
    assert res_prefix.squashed_versions == ("20260101_aaaaaa", "20260102_aaaaaa")
    assert len(res_prefix.removed_paths) == 2
    remaining = pgdm.discover_migrations(d_prefix)
    assert [m.version for m in remaining] == ["20260102_aaaaaa", "20260103_aaaaaa"]
    assert remaining[0].before_snapshot_hash == "h0"
    assert remaining[0].after_snapshot_hash == "h2"
    assert len(remaining[0].ops) == 3

    # 2. Tip squash WITH model_ctx uses model-diff (cancels add+drop churn!)
    d_tip = tmp_path / "tip"
    _write_chain(d_tip)
    desired = pgdm.snapshot_from_tables(Region, Dormitory, schema="core")
    res_tip = pgm_plan.squash_migration_files(
        d_tip,
        through="20260103_aaaaaa",
        model_ctx=pgm_plan.SquashModelContext(schema="core", desired_snapshot=desired),
    )
    assert res_tip.used_model_diff is True
    assert res_tip.output_path.name == "20260103_aaaaaa_drop_temp_note.py"
    tip_migs = pgdm.discover_migrations(d_tip)
    assert len(tip_migs) == 1
    assert tip_migs[0].version == "20260103_aaaaaa"
    assert tip_migs[0].before_snapshot_hash == "h0"
    assert tip_migs[0].after_snapshot_hash == "h3"
    assert not any(isinstance(op, (pgdm.AddColumn, pgdm.DropColumn)) for op in tip_migs[0].ops)

    # 3. Guard errors: unknown through, <2 migrations, live-applied unless force
    d_guards = tmp_path / "guards"
    _write_chain(d_guards)
    with pytest.raises(pgdm.MigrationError, match="not found"):
        pgm_plan.squash_migration_files(d_guards, through="20260999_aaaaaa")
    with pytest.raises(pgdm.MigrationError, match="at least 2"):
        pgm_plan.squash_migration_files(d_guards, through="20260101_aaaaaa")
    with pytest.raises(pgdm.MigrationError, match="live-applied VERSIONED"):
        pgm_plan.squash_migration_files(
            d_guards,
            through="20260102_aaaaaa",
            applied_versioned=frozenset({"20260101_aaaaaa"}),
        )
    # Non-overlapping applied_versioned passes guard cleanly
    d_unrelated = tmp_path / "unrelated_applied"
    _write_chain(d_unrelated)
    ok_unrelated = pgm_plan.squash_migration_files(
        d_unrelated,
        through="20260102_aaaaaa",
        applied_versioned=frozenset({"20260103_aaaaaa"}),
    )
    assert len(ok_unrelated.squashed_versions) == 2

    forced = pgm_plan.squash_migration_files(
        d_guards,
        through="20260102_aaaaaa",
        applied_versioned=frozenset({"20260101_aaaaaa"}),
        force=True,
    )
    assert len(forced.squashed_versions) == 2

    # 4. Refuse RunPython in sequential op concatenation; CreatePolicy squashes cleanly
    d_bad_py = tmp_path / "bad_RunPython"
    d_bad_py.mkdir()
    (d_bad_py / "20260101_aaaaaa_m1.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M1 = pgdm.Migration(version='20260101_aaaaaa', title='m1', ops=())\n",
        encoding="utf-8",
    )
    (d_bad_py / "20260102_aaaaaa_m2.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "async def fn(tx): pass\n"
        "M2 = pgdm.Migration(version='20260102_aaaaaa', title='py', "
        "ops=(pgdm.RunPython(name='fn', fn=fn),))\n",
        encoding="utf-8",
    )
    with pytest.raises(pgdm.MigrationError, match="RunPython"):
        pgm_plan.squash_migration_files(d_bad_py, through="20260102_aaaaaa")

    d_pol = tmp_path / "squash_policy"
    d_pol.mkdir()
    (d_pol / "20260101_aaaaaa_m1.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M1 = pgdm.Migration(version='20260101_aaaaaa', title='m1', ops=())\n",
        encoding="utf-8",
    )
    (d_pol / "20260102_aaaaaa_m2.py").write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "M2 = pgdm.Migration(version='20260102_aaaaaa', title='pol', "
        "ops=(pgdm.CreatePolicy(table='region', name='p', using=pgd.lit(True)),))\n",
        encoding="utf-8",
    )
    pol_res = pgm_plan.squash_migration_files(d_pol, through="20260102_aaaaaa")
    assert len(pol_res.squashed_versions) == 2
    squashed_migs = pgdm.discover_migrations(d_pol)
    assert len(squashed_migs) == 1
    assert isinstance(squashed_migs[0].ops[0], pgdm.CreatePolicy)
    assert squashed_migs[0].ops[0].name == "p"


async def test_cli_rebase_and_squash_offline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "20260101_aaaaaa_first.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_20260101_AAAAAA_FIRST = pgdm.Migration(\n"
        "    version='20260101_aaaaaa',\n"
        "    title='first',\n"
        "    ops=(pgdm.CreateSchema(schema='core', if_not_exists=True),),\n"
        "    after_snapshot_hash='stale_hash',\n"
        ")\n",
        encoding="utf-8",
    )
    (mig_dir / "20260102_aaaaaa_second.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_20260102_AAAAAA_SECOND = pgdm.Migration(\n"
        "    version='20260102_aaaaaa',\n"
        "    title='second',\n"
        "    ops=(pgdm.AnalyzeTable(table='core.region'),),\n"
        ")\n",
        encoding="utf-8",
    )

    # Offline rebase with --after (text + warnings, then no-op JSON)
    rc, out, err = await _invoke(
        capsys,
        "migration",
        "rebase",
        "--after",
        "20990101_aaaaaa",
        "--dir",
        str(mig_dir),
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc == 0, err
    assert "Rebased 20260101_aaaaaa ->" in out
    assert "WARNING: Cleared stale snapshot hash" in out

    rc_noop_text, out_noop_text, err_noop_text = await _invoke(
        capsys,
        "migration",
        "rebase",
        "--after",
        "20990101_aaaaaa",
        "--dir",
        str(mig_dir),
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_noop_text == 0, err_noop_text
    assert "No migrations needed rebasing" in out_noop_text

    # Online rebase without --after and without --dsn fails cleanly (and resolves default dir)
    monkeypatch.chdir(tmp_path)
    rc_nodsn, _, err_nodsn = await _invoke(
        capsys,
        "migration",
        "rebase",
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_nodsn == 1
    assert "no DSN configured" in err_nodsn

    rc_noop, out_noop, err_noop = await _invoke(
        capsys,
        "migration",
        "rebase",
        "--after",
        "20990101_aaaaaa",
        "--dir",
        str(mig_dir),
        "--config",
        str(tmp_path / "missing.toml"),
        "--json",
    )
    assert rc_noop == 0, err_noop
    assert json.loads(out_noop)["rebased"] == []

    # Offline squash (no --app, no --dsn) in JSON and missing-dir error handling
    migs = pgdm.discover_migrations(mig_dir)
    rc_sq, out_sq, err_sq = await _invoke(
        capsys,
        "migration",
        "squash",
        "--through",
        migs[-1].version,
        "--dir",
        str(mig_dir),
        "--config",
        str(tmp_path / "missing.toml"),
        "--json",
    )
    assert rc_sq == 0, err_sq
    sq_data = json.loads(out_sq)
    assert sq_data["used_model_diff"] is False
    assert len(sq_data["squashed_versions"]) == 2

    rc_bad, _, err_bad = await _invoke(
        capsys,
        "migration",
        "rebase",
        "--after",
        "20990101_aaaaaa",
        "--dir",
        str(tmp_path / "no_such_dir"),
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_bad == 1
    assert "MigrationError:" in err_bad

    rc_bad_sq, _, err_bad_sq = await _invoke(
        capsys,
        "migration",
        "squash",
        "--through",
        "20260101_aaaaaa",
        "--dir",
        str(tmp_path / "no_such_dir"),
        "--config",
        str(tmp_path / "missing.toml"),
    )
    assert rc_bad_sq == 1
    assert "MigrationError:" in err_bad_sq
    assert pgd.Table is not None


def test_squash_renders_replaces_and_flattens_nested_squashes(tmp_path: Path) -> None:
    m1 = pgdm.Migration(version="20260101_aaaaaa", title="one", ops=())
    m2 = pgdm.Migration(version="20260102_aaaaaa", title="two", ops=())
    m3 = pgdm.Migration(version="20260103_aaaaaa", title="three", ops=())
    m4 = pgdm.Migration(version="20260104_aaaaaa", title="four", ops=())

    # Checksum ignores replaces so dropping replaces post-transition stays checksum-compatible
    m3_rep = pgdm.Migration(
        version="20260103_aaaaaa",
        title="three",
        ops=(),
        replaces=("20260101_aaaaaa", "20260102_aaaaaa", "20260103_aaaaaa"),
    )
    assert m3.checksum == m3_rep.checksum
    assert m3.replaces == ()
    assert m3_rep.replaces == ("20260101_aaaaaa", "20260102_aaaaaa", "20260103_aaaaaa")

    for m in (m1, m2, m3, m4):
        plan = pgdm.compile_plan(m.ops, schema="public", version=m.version, title=m.title)
        rendered = pgdm.render_python_migration(plan)
        assert "replaces=" not in rendered
        (tmp_path / f"{plan.slug}.py").write_text(rendered, encoding="utf-8")

    # First squash: v1..v3 -> v3 with replaces=(v1, v2, v3)
    res1 = pgm_plan.squash_migration_files(tmp_path, through="20260103_aaaaaa", title="sq_one")
    assert res1.squashed_versions == ("20260101_aaaaaa", "20260102_aaaaaa", "20260103_aaaaaa")
    assert "replaces=" in res1.output_path.read_text(encoding="utf-8")
    after_first = pgdm.discover_migrations(tmp_path)
    assert [m.version for m in after_first] == ["20260103_aaaaaa", "20260104_aaaaaa"]
    assert after_first[0].replaces == ("20260101_aaaaaa", "20260102_aaaaaa", "20260103_aaaaaa")

    # Second squash: [sq_one(v3), v4] -> v4 with flattened replaces=(v1, v2, v3, v4)
    res2 = pgm_plan.squash_migration_files(tmp_path, through="20260104_aaaaaa", title="sq_two")
    assert res2.squashed_versions == ("20260103_aaaaaa", "20260104_aaaaaa")
    after_second = pgdm.discover_migrations(tmp_path)
    assert len(after_second) == 1
    assert after_second[0].replaces == (
        "20260101_aaaaaa",
        "20260102_aaaaaa",
        "20260103_aaaaaa",
        "20260104_aaaaaa",
    )


async def test_cli_rebase_uses_app_migrations_dir_when_dir_omitted(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    mig_dir = tmp_path / "custom_migs"
    mig_dir.mkdir()
    (mig_dir / "20260101_aaaaaa_base.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_BASE = pgdm.Migration(\n"
        "    version='20260101_aaaaaa',\n"
        "    title='base',\n"
        "    ops=(),\n"
        "    after_snapshot_hash='hash_base',\n"
        ")\n",
        encoding="utf-8",
    )
    (mig_dir / "20260102_aaaaaa_branch_a.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_A = pgdm.Migration(\n"
        "    version='20260102_aaaaaa',\n"
        "    title='branch_a',\n"
        "    ops=(),\n"
        "    before_snapshot_hash='hash_base',\n"
        "    after_snapshot_hash='hash_a',\n"
        ")\n",
        encoding="utf-8",
    )
    (mig_dir / "20260103_aaaaaa_branch_b.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M_B = pgdm.Migration(\n"
        "    version='20260103_aaaaaa',\n"
        "    title='branch_b',\n"
        "    ops=(),\n"
        "    before_snapshot_hash='hash_base',\n"
        "    after_snapshot_hash='hash_b',\n"
        ")\n",
        encoding="utf-8",
    )
    app_mod_name = "rebase_app_dir_fallback_mod"
    (tmp_path / f"{app_mod_name}.py").write_text(
        "from pathlib import Path\n"
        "import pgdorm.migrate as pgdm\n"
        f"APP = pgdm.MigrationApp(schema='public', migrations_dir=Path({str(mig_dir)!r}))\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        rc, out, err = await _invoke(
            capsys,
            "migration",
            "rebase",
            "--app",
            f"{app_mod_name}:APP",
            "--after",
            "20260102_aaaaaa",
            "--rev",
            "20260103_aaaaaa",
            "--config",
            str(tmp_path / "missing.toml"),
            "--json",
        )
        assert rc == 0, err
        payload = json.loads(out)
        assert len(payload["rebased"]) == 1
        assert payload["rebased"][0]["old_version"] == "20260103_aaaaaa"
        # After rebase, snapshot hashes on the rebased migration were cleared so chain verifies
        reloaded = pgdm.discover_migrations(mig_dir, verify_chain=True)
        assert len(reloaded) == 3
    finally:
        sys.modules.pop(app_mod_name, None)
