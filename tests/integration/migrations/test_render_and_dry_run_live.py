"""Live PostgreSQL tests for `render --from-empty`, `plan --sql`, and `upgrade --dry-run`."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._exec as pgm_exec
from pgdorm.runtime import ReadPool
from pgdorm.testing import PgContainerInfo, TestDB
from tests.integration.migrations.schema import Account, Order, OrderStatusType
from tests.test_support.onboarding import load_sql_schema

pytestmark = pytest.mark.integration


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_render_from_empty_online_plan_sql_and_upgrade_dry_run_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert pg_db.schema is not None
    common = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        pg_db.schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]

    # 1. `plan --sql` and `plan --sql --check` (exit 2 when pending, exit 0 when clean)
    rc, sql_out, err = await _invoke(capsys, "plan", "--sql", "--check", *common)
    assert rc == 2, err
    assert "CREATE TABLE" in sql_out
    assert ";" in sql_out
    assert "[1]" not in sql_out

    # `--json` + `--sql` conflict fails cleanly
    rc_bad, _, err_bad = await _invoke(capsys, "plan", "--sql", "--json", *common)
    assert rc_bad == 1
    assert "--json and --sql" in err_bad

    # 2. Online `migration render --from-empty` PG-canonicalizes and seals `after_snapshot_hash`
    migs_dir = tmp_path / "migs"
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "init_online",
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err
    written = list(migs_dir.glob("*_init_online.py"))
    assert len(written) == 1
    src = written[0].read_text(encoding="utf-8")
    assert "after_snapshot_hash=" in src
    assert "before_snapshot_hash=" not in src

    # Add a second migration with non-TX concurrent index + destructive DropColumn.
    init_mig = pgdm.discover_migrations(migs_dir)[0]
    m2_path = migs_dir / "20990101_aaaaaa_add_idx_and_drop.py"
    m2_path.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n\n"
        "async def _note_step(_tx: pgd.Transaction) -> None:\n"
        "    return None\n\n"
        "M_SECOND = pgdm.Migration(\n"
        "    version='20990101_aaaaaa',\n"
        "    title='add_idx_and_drop',\n"
        "    ops=(\n"
        "        pgdm.AddColumn(\n"
        "            table='account',\n"
        "            column=pgdm.ColumnSnapshot(name='tag', pg_type='text', nullable=True),\n"
        "        ),\n"
        "        pgdm.CreateIndex(\n"
        "            table='account',\n"
        "            index=pgdm.IndexSnapshot(name='ix_account_tag', columns=('tag',)),\n"
        "        ),\n"
        "        pgdm.RunPython(name='note_step', fn=_note_step),\n"
        "        pgdm.DropColumn(table='account', column='tag'),\n"
        "    ),\n"
        ")\n",
        encoding="utf-8",
    )

    # 3. `upgrade --sql` and `--check` without `--dry-run` fail cleanly without running DDL
    rc_err, _, err_msg = await _invoke(
        capsys, "migration", "upgrade", "--sql", "--dir", str(migs_dir), *common
    )
    assert rc_err == 1
    assert "--sql requires --dry-run" in err_msg

    rc_chk, _, err_chk = await _invoke(
        capsys, "migration", "upgrade", "--check", "--dir", str(migs_dir), *common
    )
    assert rc_chk == 1
    assert "--check requires --dry-run" in err_chk

    # `--dry-run --sql --json` conflict fails cleanly
    rc_cfl, _, err_cfl = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--dry-run",
        "--sql",
        "--json",
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc_cfl == 1
    assert "--json and --sql" in err_cfl

    # 4. `upgrade --dry-run` (text, --json, --sql, --to) leaves DB untouched (0 ledger/tables).
    rc, text_dry, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    assert init_mig.slug in text_dry
    assert "20990101_aaaaaa_add_idx_and_drop" in text_dry
    assert "(tx):" in text_dry
    assert "(non-tx):" in text_dry
    assert "-- RunPython: note_step" in text_dry
    assert "HAZARD [DESTRUCTIVE]" in text_dry

    rc, json_dry, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--json", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    dry_data = json.loads(json_dry)
    assert dry_data["dry_run"] is True
    assert len(dry_data["migrations"]) == 2
    assert any(not g["transactional"] for g in dry_data["migrations"][1]["groups"])

    rc, sql_dry, err = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--dry-run",
        "--sql",
        "--to",
        init_mig.version,
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err
    assert f"-- Migration: {init_mig.slug}" in sql_dry
    assert "20990101_aaaaaa" not in sql_dry

    # Verify dry-run wrote ZERO tables and ZERO _pgdm records
    assert await pgdm.migration_history(pg_db, schema=pg_db.schema) == []
    live_snap = await pgdm.introspect_schema(pg_db, pg_db.schema)
    assert live_snap.tables == {}

    # Read-only plan_upgrade also runs directly on ReadPool (zero write pool required).
    assert pg_db.dsn is not None
    ro_pool = await ReadPool.connect(pg_db.dsn, max_size=2)
    try:
        ro_plan = await pgm_exec.plan_upgrade(
            ro_pool, pgdm.discover_migrations(migs_dir), schema=pg_db.schema
        )
        assert not ro_plan.is_empty
    finally:
        await ro_pool.close()

    # Unknown `--to` in plan_upgrade raises MigrationError cleanly
    with pytest.raises(pgdm.MigrationError, match="Unknown target migration version"):
        await pgm_exec.plan_upgrade(
            pg_db,
            pgdm.discover_migrations(migs_dir),
            schema=pg_db.schema,
            to="19990101_aaaaaa",
        )

    # A SYNC record does not hide pending VERSIONED migrations in plan_upgrade().
    migs_loaded = pgdm.discover_migrations(migs_dir)
    await pgdm.ensure_pgdorm_schema(pg_db)
    # Seed an applied SYNC row with a far-future version; plan_upgrade must still show both migs.
    await pg_db.execute(
        pgd.insert(pgdm.MigrationRecord).values(
            pgdm.MigrationRecord(
                target_schema=pg_db.schema,
                version="20991231_zzzzzz",
                title="future_sync",
                migration_mode_type_id=pgdm.MigrationMode.SYNC,
                migration_status_type_id=pgdm.MigrationStatus.APPLIED,
                checksum=migs_loaded[0].checksum,
            )
        )
    )
    after_sync_dry = await pgm_exec.plan_upgrade(pg_db, migs_loaded, schema=pg_db.schema)
    assert [m.migration.version for m in after_sync_dry.migrations] == [
        m.version for m in migs_loaded
    ]
    await pg_db.drop_schema("_pgdm", cascade=True)

    # MigrationApp.baseline(as_of="<version>") enforces after_snapshot_hash on matched migration.
    app_with_init = pgdm.MigrationApp(
        schema=pg_db.schema,
        schemas=(pg_db.schema,),
        migrations=(init_mig,),
    )
    with pytest.raises(pgdm.DriftError, match="Snapshot hash mismatch"):
        await app_with_init.baseline(pg_db, schema=pg_db.schema, as_of=init_mig.version)

    # 5. Apply the rendered initial migration (proves online --from-empty hash matches PG).
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--to",
        init_mig.version,
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err

    # `plan --sql --check` now exits 0 with empty SQL output
    rc, sql_clean, err = await _invoke(capsys, "plan", "--sql", "--check", *common)
    assert rc == 0, err
    assert sql_clean == ""

    # And `upgrade --dry-run` shows only the remaining second migration
    rc, rem_out, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    assert init_mig.slug not in rem_out
    assert "20990101_aaaaaa_add_idx_and_drop" in rem_out

    # Apply the second migration (with --allow-destructive), then dry-run reports 0 pending
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "upgrade",
        "--allow-destructive",
        "--dir",
        str(migs_dir),
        *common,
    )
    assert rc == 0, err
    rc, empty_dry_out, err = await _invoke(
        capsys, "migration", "upgrade", "--dry-run", "--dir", str(migs_dir), *common
    )
    assert rc == 0, err
    assert "No pending migrations (0 steps)." in empty_dry_out
    del monkeypatch


async def test_render_from_empty_upgrade_and_baseline_hash_parity_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Online `render --from-empty` -> `APP.upgrade` -> `baseline --as-of` hash parity."""
    assert pg_db.schema is not None
    schema = pg_db.schema
    suffix = uuid4().hex[:8]
    role_name = f"baseline_parity_{suffix}"
    mod_name = f"baseline_parity_app_{suffix}"
    app_file = tmp_path / f"{mod_name}.py"
    app_file.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.integration.migrations.schema import Account, Order, OrderStatusType\n"
        f"PARITY_ROLE = pgd.Role({role_name!r})\n"
        f"PARITY_GRANTS = (pgd.Grant.tables({schema!r}),)\n"
        "REG = pgd.Registry(OrderStatusType, Account, Order, roles={PARITY_ROLE: PARITY_GRANTS})\n"
        f"APP = pgdm.MigrationApp(REG, schema={schema!r}, schemas=({schema!r},))\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    migs_dir = tmp_path / "migs"
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--from-empty",
        "--title",
        "initial_schema",
        "--dir",
        str(migs_dir),
        "--app",
        f"{mod_name}:APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
    )
    assert rc == 0, err
    m_initial = pgdm.discover_migrations(migs_dir)[0]
    assert m_initial.after_snapshot_hash is not None

    # 1. Upgrade empty DB via APP.upgrade (roles in Registry) and confirm clean drift.
    parity_role = pgd.Role(role_name)
    reg = pgd.Registry(
        OrderStatusType, Account, Order, roles={parity_role: (pgd.Grant.tables(schema),)}
    )
    app = pgdm.MigrationApp(reg, schema=schema, schemas=(schema,))
    applied = await app.upgrade(pg_db, migrations=(m_initial,))
    assert len(applied) == 1
    assert (await app.check_drift(pg_db)).in_sync

    # 2. Reset ledger, seed an external alembic_version table + live row, and baseline --as-of
    #    with --ignore-table alembic_version: drift is 0, upgrade is a no-op, rows untouched.
    await pg_db.drop_schema("_pgdm", cascade=True)
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE TABLE "{schema}".alembic_version ('
        "version_num VARCHAR(32) NOT NULL PRIMARY KEY);\n"
        f"INSERT INTO \"{schema}\".alembic_version (version_num) VALUES ('rev_0001');\n"
        f"INSERT INTO \"{schema}\".account (email, full_name) VALUES ('ada@example.com', 'Ada');",
    )
    base_with_ign = await pgdm.baseline_schema(
        pg_db,
        (OrderStatusType, Account, Order),
        schema=schema,
        as_of=m_initial,
        policy=pgdm.MigrationPolicy(ignore_tables=frozenset({"alembic_version"})),
    )
    assert base_with_ign.version == m_initial.version
    assert base_with_ign.after_snapshot_hash == m_initial.after_snapshot_hash
    drift_ign = await pgdm.check_drift(
        pg_db,
        schema=schema,
        tables=reg,
        ignore_tables=frozenset({"alembic_version"}),
    )
    assert drift_ign.in_sync
    assert (
        await pgdm.upgrade_schema(
            pg_db,
            (m_initial,),
            schema=schema,
            tables=reg,
            policy=pgdm.MigrationPolicy(ignore_tables=frozenset({"alembic_version"})),
        )
        == []
    )
    assert await pg_db.scalar(
        pgd.select(Account).columns(Account.email).order_by(Account.account_id).limit(1)
    ) == ("ada@example.com")

    # 3. Empty-tables baseline_schema(as_of=m_initial) and tables-less upgrade_schema also match.
    await pg_db.drop_schema("_pgdm", cascade=True)
    load_sql_schema(pg_db, pg_info, f'DROP TABLE "{schema}".alembic_version;')
    base_rec = await pgdm.baseline_schema(pg_db, (), schema=schema, as_of=m_initial)
    assert base_rec.after_snapshot_hash == m_initial.after_snapshot_hash

    await pg_db.drop_schema("_pgdm", cascade=True)
    await pg_db.drop_all(Order, Account, OrderStatusType)
    applied_bare = await pgdm.upgrade_schema(pg_db, (m_initial,), schema=schema)
    assert [r.version for r in applied_bare] == [m_initial.version]

    # 4. Expression index whose PG-decompiled slug differs from code IR still matches hash.
    expr_idx = pgdm.IndexSnapshot(
        name="ix_account_display_expr",
        columns=("expr_code_slug",),
        exprs=("coalesce(full_name, 'anon')",),
    )
    live_cur = await pgdm.introspect_schema(pg_db, schema, roles=(role_name,))
    raw_after = pgdm.snapshot_from_tables(reg, schema=schema)
    acct_with_expr = replace(
        raw_after.tables["account"],
        indexes=(*raw_after.tables["account"].indexes, expr_idx),
    )
    desired_with_expr = replace(
        raw_after,
        tables={**raw_after.tables, "account": acct_with_expr},
        extensions=tuple(sorted(set(live_cur.extensions) | set(raw_after.extensions))),
    )
    canon_with_expr = await pgdm.canonicalize_snapshot_with_pg(
        pg_db, desired_with_expr, installed_extensions=frozenset(live_cur.extensions)
    )
    m_expr = pgdm.Migration(
        version="20990101_aaaaaa",
        title="add_display_expr_index",
        ops=(pgdm.CreateIndex(table="account", index=expr_idx),),
        before_snapshot_hash=m_initial.after_snapshot_hash,
        after_snapshot_hash=canon_with_expr.canonical_hash(),
    )
    applied_expr = await pgdm.upgrade_schema(pg_db, (m_initial, m_expr), schema=schema)
    assert [r.version for r in applied_expr] == [m_expr.version]

    # 5. Mutating live schema still raises strict DriftError on baseline_schema(as_of=...).
    await pg_db.drop_schema("_pgdm", cascade=True)
    await pgdm.apply_ddl(
        pg_db,
        pgdm.AddColumn(
            table="account",
            column=pgdm.ColumnSnapshot(name="rogue_col", pg_type="text", nullable=True),
        ),
        schema=schema,
    )
    with pytest.raises(pgdm.DriftError, match="Snapshot hash mismatch"):
        await pgdm.baseline_schema(
            pg_db, (OrderStatusType, Account, Order), schema=schema, as_of=m_initial
        )


async def test_render_unqualified_rename_second_schema_and_ambiguity_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`render --rename` renames in the matched non-default schema and rejects ambiguity."""
    from tests.test_support.model_fixtures import SameNameA, SameNameB

    # Seed two schemas (`sch_a` first, `sch_b` second) with a table in each.
    await pg_db.create_all(SameNameA.SharedRow, SameNameB.SharedRow)
    # Rename `code` -> `old_code` in `sch_b` ONLY so the plan sees a drop+add in `sch_b`.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.RenameColumn(table="shared_row", schema="sch_b", old_name="code", new_name="old_code"),
        schema="sch_a",
    )

    migs_dir = tmp_path / "migs_multi"
    migs_dir.mkdir()
    app_file = tmp_path / "multi_rename_app.py"
    app_file.write_text(
        "from pathlib import Path\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.test_support.model_fixtures import SameNameA, SameNameB\n"
        "APP = pgdm.MigrationApp(\n"
        "    schemas=('sch_a', 'sch_b'),\n"
        "    tables=(SameNameA.SharedRow, SameNameB.SharedRow),\n"
        f"    migrations_dir=Path({str(migs_dir)!r}),\n"
        ")\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))

    # 1. Unqualified `--rename shared_row.old_code=code` finds `sch_b.shared_row`, renders
    #    `schema="sch_b"`, and upgrades cleanly against PostgreSQL 19.
    rc, _, err = await _invoke(
        capsys,
        "migration",
        "render",
        "--title",
        "rename_b_code",
        "--app",
        "multi_rename_app:APP",
        "--dsn",
        pg_db.dsn,
        "--pool-mode",
        pg_info.pool_mode,
        "--dir",
        str(migs_dir),
        "--rename",
        "shared_row.old_code=code",
    )
    assert rc == 0, err
    rendered_files = sorted(migs_dir.glob("*.py"))
    assert len(rendered_files) == 1
    rendered_text = rendered_files[0].read_text(encoding="utf-8")
    assert 'schema="sch_b"' in rendered_text
    assert 'old_name="old_code"' in rendered_text

    applied = await pgdm.upgrade_schema(
        pg_db,
        pgdm.discover_migrations(migs_dir),
        schemas=("sch_a", "sch_b"),
        tables=(SameNameA.SharedRow, SameNameB.SharedRow),
        policy=pgdm.MigrationPolicy(allow_breaking=True),
    )
    assert len(applied) == 1
    snap_b = await pgdm.introspect_schema(pg_db, "sch_b")
    assert "code" in snap_b.tables["shared_row"].column_map()
    assert "old_code" not in snap_b.tables["shared_row"].column_map()

    # 2. If BOTH `sch_a` and `sch_b` have matching Drop/Add pairs, `render --rename` without schema
    #    stops with an error listing both schemas.
    await pgdm.apply_ddl(
        pg_db,
        pgdm.RenameColumn(table="shared_row", schema="sch_a", old_name="code", new_name="old_code"),
        schema="sch_a",
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.RenameColumn(table="shared_row", schema="sch_b", old_name="code", new_name="old_code"),
        schema="sch_a",
    )
    with pytest.raises(ValueError, match=r"Ambiguous --rename .*sch_a, sch_b"):
        await _invoke(
            capsys,
            "migration",
            "render",
            "--title",
            "ambig_rename",
            "--app",
            "multi_rename_app:APP",
            "--dsn",
            pg_db.dsn,
            "--pool-mode",
            pg_info.pool_mode,
            "--dir",
            str(migs_dir),
            "--rename",
            "shared_row.old_code=code",
        )
