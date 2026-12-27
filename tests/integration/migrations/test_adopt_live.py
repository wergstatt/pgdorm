"""Live PostgreSQL 18/19 tests for `pgdorm adopt --from-alembic` and `--from-django`."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._exec as pgm_exec
from pgdorm.testing import PgContainerInfo, SqlCoverageConfig, SqlCoverageRecorder, TestDB
from tests.integration.migrations.schema import Account, Order, OrderStatusType
from tests.test_support.onboarding import load_sql_schema

pytestmark = pytest.mark.integration


async def _invoke(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = await pgdm.run_cli(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


async def test_adopt_alembic_multi_head_render_initial_and_history_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert pg_db.schema is not None
    schema = pg_db.schema
    await pg_db.create_all(OrderStatusType, Account, Order)
    common = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]

    # 1. Flag exclusivity errors & missing version table crisp MigrationError
    rc_none, _, err_none = await _invoke(capsys, "adopt", *common)
    assert rc_none == 1
    assert "Specify exactly one" in err_none

    rc_both, _, err_both = await _invoke(
        capsys, "adopt", "--from-alembic", "--from-django", *common
    )
    assert rc_both == 1
    assert "Specify exactly one" in err_both

    # Also test invalid source on adopt_schema API directly
    with pytest.raises(pgdm.MigrationError, match="Unsupported adoption source"):
        await pgm_exec.adopt_schema(pg_db, (OrderStatusType, Account, Order), source="flyway")

    with SqlCoverageRecorder(SqlCoverageConfig(sources=("pgdorm.migrate",))) as cov:
        # Missing alembic_version -> crisp MigrationError (not raw 42P01!)
        rc_miss, _, err_miss = await _invoke(capsys, "adopt", "--from-alembic", *common)
        assert rc_miss == 1
        assert "alembic_version" in err_miss
        assert "does not exist" in err_miss

        # Create empty alembic_version -> crisp empty-table MigrationError
        load_sql_schema(
            pg_db,
            pg_info,
            f'CREATE TABLE "{schema}".alembic_version ('
            "version_num VARCHAR(32) NOT NULL PRIMARY KEY);",
        )
        rc_empty, _, err_empty = await _invoke(capsys, "adopt", "--from-alembic", *common)
        assert rc_empty == 1
        assert "no applied revisions" in err_empty

        # Seed two branched heads in alembic_version + matching AST versions dir
        load_sql_schema(
            pg_db,
            pg_info,
            f'SET search_path TO "{schema}";\n'
            "INSERT INTO alembic_version (version_num) VALUES ('rev_head_a'), ('rev_head_b');",
        )
        versions_dir = tmp_path / "alembic_versions"
        versions_dir.mkdir()
        (versions_dir / "0001_base.py").write_text(
            '"""create core tables\n\nCreate Date: 2024-06-01 09:00:00\n"""\n'
            "revision = 'rev_base'\n"
            "down_revision = None\n",
            encoding="utf-8",
        )
        (versions_dir / "0002_a.py").write_text(
            '"""branch alpha\n\nCreate Date: 2024-06-02 09:00:00\n"""\n'
            "revision = 'rev_head_a'\n"
            "down_revision = 'rev_base'\n",
            encoding="utf-8",
        )
        (versions_dir / "0002_b.py").write_text(
            '"""branch beta\n\nCreate Date: 2024-06-03 09:00:00\n"""\n'
            "revision = 'rev_head_b'\n"
            "down_revision = 'rev_base'\n",
            encoding="utf-8",
        )

        # Adopt with --render-initial into out_dir (0 DDL on live tables, renders canonical initial)
        out_migs = tmp_path / "adopted_migs"
        rc_ok, out_ok, err_ok = await _invoke(
            capsys,
            "adopt",
            "--from-alembic",
            str(versions_dir),
            "--render-initial",
            "--dir",
            str(out_migs),
            *common,
        )
        assert rc_ok == 0, err_ok
        assert "Adopted alembic schema" in out_ok
        assert "3 legacy revision(s) imported" in out_ok
        assert "Wrote initial migration:" in out_ok
        assert "alembic_version" in out_ok
        assert "ignore_tables" in out_ok

        # Check rendered initial migration file exists and matches baseline version
        rendered_files = list(out_migs.glob("*.py"))
        assert len(rendered_files) == 1
        rendered_mig = pgdm.discover_migrations(out_migs)[0]
        assert rendered_mig.after_snapshot_hash is not None

        # History (both text and JSON) displays imported provenance beneath BASELINE row!
        rc_ht, hist_text, err_ht = await _invoke(capsys, "migration", "history", *common)
        assert rc_ht == 0, err_ht
        assert "BASELINE" in hist_text
        assert "adopted [alembic] rev_base (create core tables)" in hist_text
        assert "adopted [alembic] rev_head_a (branch alpha) <- rev_base" in hist_text
        assert "adopted [alembic] rev_head_b (branch beta) <- rev_base" in hist_text

        rc_hj, hist_json_str, err_hj = await _invoke(
            capsys, "migration", "history", "--json", *common
        )
        assert rc_hj == 0, err_hj
        hist_json = json.loads(hist_json_str)
        assert len(hist_json) == 1
        assert hist_json[0]["version"] == rendered_mig.version
        assert [x["legacy_id"] for x in hist_json[0]["adopted"]] == [
            "rev_base",
            "rev_head_a",
            "rev_head_b",
        ]

        # Query adopted_history on both target schema (TRUE) and unrelated schema (FALSE)
        assert len(await pgm_exec.adopted_history(pg_db, schema=schema)) == 3
        assert await pgm_exec.adopted_history(pg_db, schema=f"{schema}_other") == []

        # Drift check with ignore_tables={"alembic_version"} reports 100% in sync!
        drift = await pgdm.check_drift(
            pg_db,
            schema=schema,
            tables=(OrderStatusType, Account, Order),
            ignore_tables=frozenset({"alembic_version"}),
        )
        assert drift.in_sync

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unacknowledged_unprobeable_queries == ()

    # Prove fresh DB can upgrade cleanly from empty using the rendered initial migration!
    await pg_db.drop_schema("_pgdm", cascade=True)
    await pg_db.drop_all(Order, Account, OrderStatusType)
    load_sql_schema(pg_db, pg_info, f'DROP TABLE IF EXISTS "{schema}".alembic_version;')
    applied = await pgdm.upgrade_schema(
        pg_db, [rendered_mig], schema=schema, tables=(OrderStatusType, Account, Order)
    )
    assert len(applied) == 1
    assert applied[0].version == rendered_mig.version


async def test_adopt_alembic_without_versions_dir_and_django_with_custom_vt_schema_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert pg_db.schema is not None
    schema = pg_db.schema
    await pg_db.create_all(OrderStatusType, Account, Order)
    common = [
        "--app",
        "tests.integration.migrations.schema:CLI_APP",
        "--dsn",
        pg_db.dsn,
        "--schema",
        schema,
        "--pool-mode",
        pg_info.pool_mode,
    ]

    # 1. Missing django_migrations -> crisp MigrationError
    rc_miss, _, err_miss = await _invoke(capsys, "adopt", "--from-django", *common)
    assert rc_miss == 1
    assert "django_migrations" in err_miss
    assert "does not exist" in err_miss

    # 2. Create django_migrations in a separate --version-table-schema
    vt_schema = f"{schema}_meta"
    await pgdm.apply_ddl(pg_db, pgdm.CreateSchema(schema=vt_schema, if_not_exists=True))
    try:
        load_sql_schema(
            pg_db,
            pg_info,
            f'CREATE TABLE "{vt_schema}".django_migrations (\n'
            "  id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,\n"
            "  app VARCHAR(255) NOT NULL,\n"
            "  name VARCHAR(255) NOT NULL,\n"
            "  applied TIMESTAMPTZ NOT NULL DEFAULT now()\n"
            ");",
        )
        # Empty django_migrations -> crisp MigrationError
        rc_empty, _, err_empty = await _invoke(
            capsys,
            "adopt",
            "--from-django",
            "--version-table-schema",
            vt_schema,
            *common,
        )
        assert rc_empty == 1
        assert "no applied migrations" in err_empty

        load_sql_schema(
            pg_db,
            pg_info,
            f'SET search_path TO "{vt_schema}";\n'
            "INSERT INTO django_migrations (app, name) VALUES "
            "('auth', '0001_initial'), ('shop', '0001_initial'), ('shop', '0002_orders');",
        )
        rc_dj, dj_json, err_dj = await _invoke(
            capsys,
            "adopt",
            "--from-django",
            "--version-table-schema",
            vt_schema,
            "--json",
            *common,
        )
        assert rc_dj == 0, err_dj
        data = json.loads(dj_json)
        assert data["source_tool"] == "django"
        assert data["version_table"] == "django_migrations"
        assert data["version_table_schema"] == vt_schema
        assert data["imported_count"] == 3
        assert data["heads"] == ["auth.0001_initial", "shop.0002_orders"]
        assert data["rendered_initial"] is None
        assert "django_migrations" in data["reminder"]

        # Reset ledger and verify bare `--from-alembic` (no versions dir) imports heads directly
        await pg_db.drop_schema("_pgdm", cascade=True)
        load_sql_schema(
            pg_db,
            pg_info,
            f'CREATE TABLE "{vt_schema}".alembic_version ('
            "version_num VARCHAR(32) NOT NULL PRIMARY KEY);\n"
            f"INSERT INTO \"{vt_schema}\".alembic_version (version_num) VALUES ('abc123');",
        )
        rc_al, al_out, err_al = await _invoke(
            capsys,
            "adopt",
            "--from-alembic",
            "--version-table-schema",
            vt_schema,
            *common,
        )
        assert rc_al == 0, err_al
        assert "1 legacy revision(s) imported" in al_out
        assert "abc123" in al_out
    finally:
        await pgdm.apply_ddl(pg_db, pgdm.DropSchema(schema=vt_schema, if_exists=True, cascade=True))


async def test_render_from_empty_upgrade_and_adopt_baseline_hash_parity_live(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Online `render --from-empty` -> `APP.upgrade` -> `adopt_schema`/`baseline_schema` parity."""
    assert pg_db.schema is not None
    schema = pg_db.schema
    suffix = uuid4().hex[:8]
    role_name = f"adopt_parity_{suffix}"
    mod_name = f"adopt_parity_app_{suffix}"
    app_file = tmp_path / f"{mod_name}.py"
    app_file.write_text(
        "import pgdorm as pgd\n"
        "import pgdorm.migrate as pgdm\n"
        "from tests.integration.migrations.schema import Account, Order, OrderStatusType\n"
        f"PARITY_ROLE = pgd.Role({role_name!r}).grant(pgd.Grant.tables({schema!r}))\n"
        "REG = pgd.Registry(OrderStatusType, Account, Order, roles=(PARITY_ROLE,))\n"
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
    parity_role = pgd.Role(role_name).grant(pgd.Grant.tables(schema))
    reg = pgd.Registry(OrderStatusType, Account, Order, roles=(parity_role,))
    app = pgdm.MigrationApp(reg, schema=schema, schemas=(schema,))
    applied = await app.upgrade(pg_db, migrations=(m_initial,))
    assert len(applied) == 1
    assert (await app.check_drift(pg_db)).in_sync

    # 2. Reset ledger, seed alembic_version, adopt with bare tables (no roles) + as_of=m_initial.
    await pg_db.drop_schema("_pgdm", cascade=True)
    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE TABLE "{schema}".alembic_version ('
        "version_num VARCHAR(32) NOT NULL PRIMARY KEY);\n"
        f"INSERT INTO \"{schema}\".alembic_version (version_num) VALUES ('rev_0001');",
    )
    adopted = await pgm_exec.adopt_schema(
        pg_db,
        (OrderStatusType, Account, Order),
        source="alembic",
        schema=schema,
        options=pgm_exec.AdoptOptions(as_of=m_initial),
    )
    assert adopted.baseline.version == m_initial.version
    assert adopted.baseline.after_snapshot_hash == m_initial.after_snapshot_hash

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

    # 5. Mutating live schema still raises strict DriftError on baseline_schema & adopt_schema.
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

    load_sql_schema(
        pg_db,
        pg_info,
        f'CREATE TABLE "{schema}".alembic_version ('
        "version_num VARCHAR(32) NOT NULL PRIMARY KEY);\n"
        f"INSERT INTO \"{schema}\".alembic_version (version_num) VALUES ('rev_0001');",
    )
    with pytest.raises(pgdm.DriftError, match="Snapshot hash mismatch"):
        await pgm_exec.adopt_schema(
            pg_db,
            (OrderStatusType, Account, Order),
            source="alembic",
            schema=schema,
            options=pgm_exec.AdoptOptions(as_of=m_initial),
        )
