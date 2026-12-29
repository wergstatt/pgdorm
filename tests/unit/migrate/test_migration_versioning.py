from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
import pgdorm.migrate._exec as pgm_exec
import pgdorm.migrate._plan as pgm_plan
from tests.test_support.dorm import Region


def test_new_and_parse_migration_version_roundtrip_and_sorting() -> None:
    midnight = datetime(2026, 12, 3, 0, 0, 0, 0, tzinfo=UTC)
    assert pgdm.new_migration_version(now=midnight) == "20261203_aaaaaa"
    assert pgm_plan.parse_migration_version("20261203_aaaaaa") == midnight

    end_of_day = datetime(2026, 12, 3, 23, 59, 59, 999_000, tzinfo=UTC)
    v_end = pgdm.new_migration_version(now=end_of_day)
    assert v_end.startswith("20261203_")
    assert len(v_end) == 15
    assert pgm_plan.parse_migration_version(v_end) == end_of_day

    # Non-UTC tzinfo converts to UTC before encoding
    berlin = timezone(timedelta(hours=1))
    local_dt = datetime(2026, 12, 3, 1, 0, 0, 500_000, tzinfo=berlin)
    v_berlin = pgdm.new_migration_version(now=local_dt)
    assert pgm_plan.parse_migration_version(v_berlin) == datetime(
        2026, 12, 3, 0, 0, 0, 500_000, tzinfo=UTC
    )
    assert "20261203_aaaaaa" < v_berlin < v_end


def test_new_migration_version_is_strictly_monotonic() -> None:
    versions = [pgdm.new_migration_version() for _ in range(25)]
    assert versions == sorted(versions)
    assert len(set(versions)) == 25
    for v in versions:
        assert pgdm.new_migration_version(now=pgm_plan.parse_migration_version(v)) == v

    # Clock moving backward when last_ms is at the end of a day rolls over to next UTC day.
    ver_mod = __import__("pgdorm.migrate._plan._versioning", fromlist=["_LAST_VERSION_STATE"])
    saved = ver_mod._LAST_VERSION_STATE[0]
    try:
        ver_mod._LAST_VERSION_STATE[0] = ("20991231", ver_mod._MS_PER_DAY - 1)
        rolled = pgdm.new_migration_version()
        assert rolled == "21000101_aaaaaa"

        # Same-day clock advance uses real wall-clock ms instead of bumping last_ms + 1.
        import time

        now_utc = datetime.now(UTC)
        now_ms = (
            now_utc.hour * 3600 + now_utc.minute * 60 + now_utc.second
        ) * 1000 + now_utc.microsecond // 1000
        if now_ms < 20:
            time.sleep(0.025)
            now_utc = datetime.now(UTC)
            now_ms = (
                now_utc.hour * 3600 + now_utc.minute * 60 + now_utc.second
            ) * 1000 + now_utc.microsecond // 1000
        today_day = f"{now_utc:%Y%m%d}"
        ver_mod._LAST_VERSION_STATE[0] = (today_day, 0)
        v_same_day = pgdm.new_migration_version()
        parsed_dt = pgm_plan.parse_migration_version(v_same_day)
        parsed_ms = (
            parsed_dt.hour * 3600 + parsed_dt.minute * 60 + parsed_dt.second
        ) * 1000 + parsed_dt.microsecond // 1000
        assert parsed_ms >= now_ms
    finally:
        ver_mod._LAST_VERSION_STATE[0] = saved


def test_version_validation_rejects_naive_and_malformed_inputs() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        pgdm.new_migration_version(now=datetime(2026, 12, 3, 12, 0, 0))

    with pytest.raises(ValueError, match="Invalid UTC migration version"):
        pgm_plan.parse_migration_version("0001_first_table")

    with pytest.raises(ValueError, match="out of range"):
        pgm_plan.parse_migration_version("20261203_zzzzzz")

    with pytest.raises(ValueError, match=r"day 30 must be in range|out of range"):
        pgm_plan.parse_migration_version("20260230_aaaaaa")


def test_format_migration_slug_truncation_and_validation() -> None:
    assert pgm_plan.format_migration_slug("20261203_aaaaaa", "Add Guest Review & Rating!") == (
        "20261203_aaaaaa_add_guest_review_rating"
    )

    # Boundary truncation at <= 40 chars on word boundary
    long_title = "add guest review rating and loyalty points breakdown for suites"
    slug_part = pgm_plan.format_migration_slug("20261203_aaaaaa", long_title).removeprefix(
        "20261203_aaaaaa_"
    )
    assert len(slug_part) <= 40
    assert slug_part == "add_guest_review_rating_and_loyalty"

    # Exact underscore right at index 40 keeps the full 40-char prefix cleanly
    exact_boundary = "a" * 40 + "_suffix"
    assert pgm_plan.format_migration_slug("20261203_aaaaaa", exact_boundary).endswith(
        "_" + "a" * 40
    )

    # Single huge token with no underscores falls back to hard 40-char cut
    assert pgm_plan.format_migration_slug("20261203_aaaaaa", "x" * 60).endswith("_" + "x" * 40)

    for bad in ("", "   ", "!!!---"):
        with pytest.raises(ValueError, match="at least one letter or digit"):
            pgm_plan.format_migration_slug("20261203_aaaaaa", bad)


def test_migration_manifest_order_slug_and_md5_uuid_checksum_ignores_title() -> None:
    op1 = pgdm.CreateSchema(schema="s")
    m1 = pgdm.Migration(version="20261203_aaaaaa", title="Init Schema", ops=(op1,))
    m2 = pgdm.Migration(version="20261203_aaaaab", title="Add Index", ops=())
    assert m1.slug == "20261203_aaaaaa_init_schema"

    # Checksum is an MD5 UUID hashing (version, ops) only — renaming title does not alter it
    plan1 = pgdm.compile_plan(
        (op1,), schema="public", version="20261203_aaaaaa", title="Init Schema"
    )
    plan1_renamed = pgdm.compile_plan(
        (op1,), schema="public", version="20261203_aaaaaa", title="Initialize Schema"
    )
    assert isinstance(plan1.checksum, UUID)
    assert plan1.checksum == plan1_renamed.checksum
    assert plan1.slug == "20261203_aaaaaa_init_schema"

    # Validation on Migration & MigrationApp
    with pytest.raises(ValueError, match="non-empty `version`"):
        pgdm.Migration(version="", title="bad", ops=())
    with pytest.raises(ValueError, match="at least one letter or digit"):
        pgdm.Migration(version="20261203_aaaaaa", title="   ", ops=())

    app = pgdm.MigrationApp(schemas=("core",), tables=(Region,), migrations=(m1, m2))
    assert len(app.migrations) == 2

    with pytest.raises(pgdm.HistoryDivergenceError, match="Duplicate migration version"):
        pgdm.MigrationApp(schemas=("core",), tables=(Region,), migrations=(m1, m1))

    with pytest.raises(pgdm.HistoryDivergenceError, match="out of order"):
        pgdm.MigrationApp(schemas=("core",), tables=(Region,), migrations=(m2, m1))

    # Rendered Python variable name & kwargs
    rendered = pgdm.render_python_migration(plan1)
    assert "M_20261203_AAAAAA_INIT_SCHEMA = pgdm.Migration(" in rendered
    assert 'version="20261203_aaaaaa",' in rendered
    assert 'title="Init Schema",' in rendered

    # MigrationRecord.slug formats version + slugified title
    rec = pgdm.MigrationRecord(
        target_schema="public",
        version=m1.version,
        title=m1.title,
        migration_mode_type_id=pgdm.MigrationMode.VERSIONED,
        migration_status_type_id=pgdm.MigrationStatus.APPLIED,
        checksum=plan1.checksum,
    )
    assert rec.slug == "20261203_aaaaaa_init_schema"
    assert type(rec).__name__ == "MigrationRecord"
    assert repr(rec).startswith("MigrationRecord(")
    assert pgdm.MigrationRecord.__pg_table__ == "migration_record"
    assert pgdm.MigrationRecord.__pg_pk_order__ == ("migration_record_id",)
    step_rec = pgdm.MigrationStepRecord(
        migration_record_id=1,
        step_index=0,
        op_kind="create_index",
        lock_mode_type_id=pgm_exec.LockModeType.SHARE_UPDATE_EXCLUSIVE,
        hazard_level_type_id=pgm_exec.HazardLevelType.SAFE,
        transactional=False,
        migration_status_type_id=pgdm.MigrationStatus.APPLIED,
    )
    assert type(step_rec).__name__ == "MigrationStepRecord"
    assert repr(step_rec).startswith("MigrationStepRecord(")
    assert pgdm.MigrationStepRecord.__pg_table__ == "migration_step_record"
    assert pgdm.MigrationStepRecord.__pg_pk_order__ == ("migration_step_record_id",)
    ev_rec = pgdm.MigrationEventRecord(
        migration_record_id=1,
        migration_event_type_id=pgdm.MigrationEventType.START,
    )
    assert type(ev_rec).__name__ == "MigrationEventRecord"
    assert repr(ev_rec).startswith("MigrationEventRecord(")
    assert pgdm.MigrationEventRecord.__pg_table__ == "migration_event_record"
    assert pgdm.MigrationEventRecord.__pg_pk_order__ == ("migration_event_record_id",)
    assert m1.checksum == plan1.checksum

    # Online concurrent index & unique steps tag DdlAction.concurrent_index for INVALID recovery.
    online_idx_plan = pgdm.compile_plan(
        (
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_region_name_uq", columns=("name",), unique=True),
            ),
            pgdm.AddUnique(
                table="region",
                unique=pgdm.UniqueSnapshot(name="uq_region_name", columns=("name",)),
            ),
        ),
        schema="core",
        online=True,
    )
    idx_action = online_idx_plan.steps[0].action
    uq_idx_action = online_idx_plan.steps[1].action
    assert isinstance(idx_action, pgm_catalog.DdlAction)
    assert idx_action.concurrent_index == ("core", "ix_region_name_uq")
    assert isinstance(uq_idx_action, pgm_catalog.DdlAction)
    assert uq_idx_action.concurrent_index == ("core", "uq_region_name")

    offline_idx_plan = pgdm.compile_plan(
        (
            pgdm.CreateIndex(
                table="region",
                index=pgdm.IndexSnapshot(name="ix_region_name_uq", columns=("name",), unique=True),
            ),
        ),
        schema="core",
        online=False,
    )
    off_action = offline_idx_plan.steps[0].action
    assert isinstance(off_action, pgm_catalog.DdlAction)
    assert off_action.concurrent_index is None


def test_discover_migrations_directory_chain_and_snapshot_hashes(tmp_path: Path) -> None:
    snap0 = pgdm.SchemaSnapshot(schema="app", tables={})
    snap1 = pgdm.snapshot_from_tables(Region, schema="app")
    plan1 = pgdm.compile_plan(
        (pgdm.CreateSchema(schema="app"),),
        schema="app",
        version="20261203_aaaaaa",
        title="init",
        current_snapshot=snap0,
        target_snapshot=snap1,
    )
    rendered = pgdm.render_python_migration(plan1)
    assert "before_snapshot_hash=" in rendered
    assert "after_snapshot_hash=" in rendered

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "_helper.py").write_text("X = 1\n", encoding="utf-8")
    (mig_dir / f"{plan1.slug}.py").write_text(rendered, encoding="utf-8")
    (mig_dir / "20261203_aaaaab_broken.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M2 = pgdm.Migration(\n"
        "    version='20261203_aaaaab',\n"
        "    title='broken',\n"
        "    ops=(),\n"
        "    before_snapshot_hash='deadbeef' * 8,\n"
        ")\n",
        encoding="utf-8",
    )

    # Loading defaults to verify_chain=False so broken chains can be repaired by rebase
    unchecked = pgdm.discover_migrations(mig_dir)
    assert [m.version for m in unchecked] == ["20261203_aaaaaa", "20261203_aaaaab"]

    with pytest.raises(
        pgdm.HistoryDivergenceError,
        match=r"snapshot chain broken.*Two branches added migrations.*pgdorm migration rebase",
    ):
        pgdm.discover_migrations(mig_dir, verify_chain=True)

    with pytest.raises(
        pgdm.HistoryDivergenceError,
        match=r"snapshot chain broken.*pgdorm migration rebase",
    ):
        pgdm.verify_migration_chain(unchecked)

    # Order/duplicate validation without hash checking still passes on a broken snapshot chain
    pgdm.verify_migration_chain(unchecked, check_hashes=False)

    with pytest.raises(ValueError, match="does not exist"):
        pgdm.discover_migrations(tmp_path / "missing_dir")


async def test_migration_app_and_upgrade_schema_reject_non_migration_entries() -> None:
    m1 = pgdm.Migration(version="20261203_aaaaaa", title="Init Schema", ops=())
    rec = pgdm.MigrationRecord(
        target_schema="core",
        version="20261203_aaaaab",
        title="baseline",
        migration_mode_type_id=pgdm.MigrationMode.BASELINE,
        migration_status_type_id=pgdm.MigrationStatus.APPLIED,
        checksum=m1.checksum,
    )

    with pytest.raises(
        TypeError,
        match=(
            r"MigrationApp\(\) migrations\[1\] is a persisted MigrationRecord"
            r".*baseline_schema\(\) / sync_schema\(\)"
        ),
    ):
        pgdm.MigrationApp(
            schemas=("core",),
            tables=(Region,),
            migrations=(m1, rec),  # ty: ignore[invalid-argument-type]
        )

    with pytest.raises(
        TypeError,
        match=r"MigrationApp\(\) migrations\[0\] must be a pgdm\.Migration definition, got str\.",
    ):
        pgdm.MigrationApp(
            schemas=("core",),
            tables=(Region,),
            migrations=("bad",),  # ty: ignore[invalid-argument-type]
        )

    stub_pool = pgd.Pool.__new__(pgd.Pool)
    with pytest.raises(
        TypeError,
        match=(
            r"upgrade_schema\(\) migrations\[0\] is a persisted MigrationRecord"
            r".*baseline_schema\(\) / sync_schema\(\)"
        ),
    ):
        await pgdm.upgrade_schema(
            stub_pool,
            [rec, m1],  # ty: ignore[invalid-argument-type]
        )

    with pytest.raises(
        TypeError,
        match=r"upgrade_schema\(\) migrations\[1\] must be a pgdm\.Migration definition, got str\.",
    ):
        await pgdm.upgrade_schema(
            stub_pool,
            [m1, "bad"],  # ty: ignore[invalid-argument-type]
        )


async def test_migration_app_resolve_migrations_precedence(tmp_path: Path) -> None:
    m_inline = pgdm.Migration(version="20261203_aaaaaa", title="inline", ops=())

    empty_dir = tmp_path / "only_private"
    empty_dir.mkdir()
    (empty_dir / "_helper.py").write_text("X = 1\n", encoding="utf-8")

    disk_dir = tmp_path / "disk_migs"
    disk_dir.mkdir()
    (disk_dir / "20261203_aaaaab_disk.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M = pgdm.Migration(version='20261203_aaaaab', title='disk', ops=())\n",
        encoding="utf-8",
    )

    override_dir = tmp_path / "override_migs"
    override_dir.mkdir()
    (override_dir / "20261203_aaaaac_override.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "M = pgdm.Migration(version='20261203_aaaaac', title='override', ops=())\n",
        encoding="utf-8",
    )

    # 1. Missing default dir or only private files -> ()
    app_missing = pgdm.MigrationApp(pgd.Registry(Region), migrations_dir=tmp_path / "no_such_dir")
    assert app_missing.resolve_migrations() == ()
    app_private = pgdm.MigrationApp(pgd.Registry(Region), migrations_dir=empty_dir)
    assert app_private.resolve_migrations() == ()

    # 2. Disk fallback when self.migrations is empty
    app_disk = pgdm.MigrationApp(pgd.Registry(Region), migrations_dir=disk_dir)
    assert [m.version for m in app_disk.resolve_migrations()] == ["20261203_aaaaab"]

    # 3. Inline self.migrations takes precedence over migrations_dir
    app_inline = pgdm.MigrationApp(
        pgd.Registry(Region), migrations=(m_inline,), migrations_dir=disk_dir
    )
    assert [m.version for m in app_inline.resolve_migrations()] == ["20261203_aaaaaa"]

    # 4. Explicit migrations_dir argument overrides inline migrations and fails fast if missing
    assert [m.version for m in app_inline.resolve_migrations(override_dir)] == ["20261203_aaaaac"]
    with pytest.raises(pgdm.MigrationError, match="Migrations directory does not exist"):
        app_inline.resolve_migrations(tmp_path / "missing_override")

    # 5. baseline(as_of="<version>") resolves via resolve_migrations() or raises HistoryDivergence
    bad_pool: Any = object()
    with pytest.raises(pgdm.HistoryDivergenceError, match=r"not found in app\.migrations"):
        await app_inline.baseline(bad_pool, as_of="20990101_999999")
    with pytest.raises(TypeError, match="read-write"):
        await app_inline.baseline(bad_pool, as_of="20261203_aaaaaa")


def test_run_python_migration_checksum_is_deterministic_across_hash_seeds(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    (mig_dir / "20261220_abcdef_seed_hook.py").write_text(
        "import pgdorm.migrate as pgdm\n\n"
        "async def _apply_hook(pool):\n"
        "    return None\n\n"
        "MIGRATION = pgdm.Migration(\n"
        "    version='20261220_abcdef',\n"
        "    title='seed_hook',\n"
        "    ops=(pgdm.RunPython(name='apply_hook', fn=_apply_hook),),\n"
        ")\n",
        encoding="utf-8",
    )

    script = (
        "from pathlib import Path\n"
        "import pgdorm.migrate as pgdm\n"
        f"migs = pgdm.discover_migrations(Path({str(mig_dir)!r}))\n"
        "print(migs[0].checksum)\n"
    )
    checksums = []
    for seed in ("1", "42"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        out = subprocess.check_output([sys.executable, "-c", script], env=env, text=True).strip()
        checksums.append(out)
    assert checksums[0] == checksums[1]
    assert len(checksums[0]) == 36


def test_run_python_checksum_is_folder_independent_with_legacy_match(tmp_path: Path) -> None:
    src = (
        "import pgdorm.migrate as pgdm\n\n"
        "async def _apply_hook(pool):\n"
        "    return None\n\n"
        "MIGRATION = pgdm.Migration(\n"
        "    version='20261220_abcdef',\n"
        "    title='seed_hook',\n"
        "    ops=(pgdm.RunPython(name='apply_hook', fn=_apply_hook),),\n"
        ")\n"
    )
    dir_a = tmp_path / "workspace_a" / "migrations"
    dir_b = tmp_path / "workspace_b" / "migrations"
    dir_a.mkdir(parents=True)
    dir_b.mkdir(parents=True)
    (dir_a / "20261220_abcdef_seed_hook.py").write_text(src, encoding="utf-8")
    (dir_b / "20261220_abcdef_seed_hook.py").write_text(src, encoding="utf-8")

    mig_a = pgdm.discover_migrations(dir_a)[0]
    mig_b = pgdm.discover_migrations(dir_b)[0]
    assert mig_a.checksum == mig_b.checksum
    assert mig_a.legacy_checksum != mig_b.legacy_checksum
    assert mig_a.checksum != mig_a.legacy_checksum
    assert mig_a.checksum_matches(mig_a.checksum)
    assert mig_a.checksum_matches(mig_a.legacy_checksum)
    assert not mig_b.checksum_matches(mig_a.legacy_checksum)

    # Real edits still fail checksum verification
    (dir_b / "20261220_abcdef_seed_hook.py").write_text(
        src.replace("_apply_hook", "_apply_hook_v2"), encoding="utf-8"
    )
    mig_edited = pgdm.discover_migrations(dir_b)[0]
    assert not mig_edited.checksum_matches(mig_a.checksum)
    assert not mig_edited.checksum_matches(mig_a.legacy_checksum)


def test_discover_migrations_deduplicates_reimported_migration_across_package_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    pkg_dir = tmp_path / "chain_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "m0001.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "first = pgdm.Migration(\n"
        "    version='20260101_aaaaaa',\n"
        "    title='first',\n"
        "    ops=(),\n"
        "    after_snapshot_hash='abc123',\n"
        ")\n",
        encoding="utf-8",
    )
    (pkg_dir / "m0002.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "from chain_pkg.m0001 import first\n"
        "second = pgdm.Migration(\n"
        "    version='20260102_aaaaaa',\n"
        "    title='second',\n"
        "    ops=(),\n"
        "    before_snapshot_hash=first.after_snapshot_hash,\n"
        ")\n",
        encoding="utf-8",
    )

    dup_dir = tmp_path / "dup_pkg"
    dup_dir.mkdir()
    (dup_dir / "__init__.py").write_text("", encoding="utf-8")
    (dup_dir / "m0001.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "first = pgdm.Migration(version='20260101_aaaaaa', title='first', ops=())\n",
        encoding="utf-8",
    )
    (dup_dir / "m0002.py").write_text(
        "import pgdorm.migrate as pgdm\n"
        "duplicate = pgdm.Migration(version='20260101_aaaaaa', title='dup', ops=())\n",
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        migs = pgdm.discover_migrations(package="chain_pkg")
        assert [m.version for m in migs] == ["20260101_aaaaaa", "20260102_aaaaaa"]
        assert migs[1].before_snapshot_hash == "abc123"

        with pytest.raises(pgdm.HistoryDivergenceError, match="Duplicate migration version"):
            pgdm.discover_migrations(package="dup_pkg")
    finally:
        for name in list(sys.modules):
            if name in ("chain_pkg", "dup_pkg") or name.startswith(("chain_pkg.", "dup_pkg.")):
                sys.modules.pop(name, None)
