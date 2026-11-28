import json
import sys
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema


@pytest.mark.integration
async def test_onboarding_cli_end_to_end(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise audit-schema, scaffold, and adopt-plan CLI commands against live PG 18."""
    load_sql_schema(
        pg_db,
        pg_info,
        """
        CREATE TABLE order_statuses (
            id INTEGER PRIMARY KEY,
            slug VARCHAR(32) NOT NULL UNIQUE
        );
        INSERT INTO order_statuses (id, slug) VALUES (1, 'open'), (2, 'closed');

        CREATE TABLE widgets (
            id BIGSERIAL PRIMARY KEY,
            status_id INTEGER NOT NULL REFERENCES order_statuses(id),
            label TEXT NOT NULL
        );
        ALTER TABLE widgets ENABLE ROW LEVEL SECURITY;
        CREATE POLICY widgets_all_pol ON widgets USING (true);

        CREATE VIEW v_widgets AS SELECT id, label FROM widgets;
        """,
    )

    # Missing DSN returns 1 for standalone onboarding commands.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert await pgm.run_cli(["--schema", pg_db.schema, "audit-schema"]) == 1
    assert await pgm.run_cli(["--schema", pg_db.schema, "scaffold"]) == 1
    capsys.readouterr()

    # audit-schema text & JSON (with and without live SQL definitions).
    rc = await pgm.run_cli(["--dsn", pg_info.dsn, "--schema", pg_db.schema, "audit-schema"])
    assert rc == 0
    out_text = capsys.readouterr().out
    assert "MIGRATABLE" in out_text

    rc_json = await pgm.run_cli(
        [
            "--dsn",
            pg_info.dsn,
            "--schema",
            pg_db.schema,
            "--json",
            "audit-schema",
            "--no-definitions",
        ]
    )
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["migratable"] is True
    assert payload["unmanaged_objects"]["rls_policies"]

    # scaffold -> stdout, --json, and --out file.
    rc_scaf_stdout = await pgm.run_cli(
        [
            "--dsn",
            pg_info.dsn,
            "--schema",
            pg_db.schema,
            "scaffold",
            "--type-table",
            "order_statuses",
        ]
    )
    assert rc_scaf_stdout == 0
    assert "class OrderStatusType" in capsys.readouterr().out

    rc_scaf_json = await pgm.run_cli(
        [
            "--dsn",
            pg_info.dsn,
            "--schema",
            pg_db.schema,
            "--json",
            "scaffold",
            "--type-table",
            "order_statuses",
        ]
    )
    assert rc_scaf_json == 0
    scaf_payload = json.loads(capsys.readouterr().out)
    assert "widget" in scaf_payload["table_names"]

    models_file = tmp_path / f"onboard_mod_{pg_db.schema}.py"
    rc_scaf_out = await pgm.run_cli(
        [
            "--dsn",
            pg_info.dsn,
            "--schema",
            pg_db.schema,
            "scaffold",
            "--type-table",
            "order_statuses",
            "--out",
            str(models_file),
        ]
    )
    assert rc_scaf_out == 0
    assert models_file.is_file()
    capsys.readouterr()

    # Load scaffolded module and exercise adopt-plan (text, json, sql).
    monkeypatch.syspath_prepend(str(tmp_path))
    mod_name = models_file.stem
    try:
        rc_ap_text = await pgm.run_cli(
            [
                "--dsn",
                pg_info.dsn,
                "--schema",
                pg_db.schema,
                "--app",
                f"{mod_name}:APP",
                "adopt-plan",
                "--adoption",
                f"{mod_name}:ADOPTION_MAP",
            ]
        )
        assert rc_ap_text == 0
        ap_text = capsys.readouterr().out
        assert "IMPACT WARNINGS" in ap_text

        rc_ap_json = await pgm.run_cli(
            [
                "--dsn",
                pg_info.dsn,
                "--schema",
                pg_db.schema,
                "--app",
                f"{mod_name}:APP",
                "adopt-plan",
                "--adoption",
                f"{mod_name}:ADOPTION_MAP",
                "--format",
                "json",
            ]
        )
        assert rc_ap_json == 0
        ap_json = json.loads(capsys.readouterr().out)
        assert len(ap_json["steps"]) >= 1

        rc_ap_sql = await pgm.run_cli(
            [
                "--dsn",
                pg_info.dsn,
                "--schema",
                pg_db.schema,
                "--app",
                f"{mod_name}:APP",
                "adopt-plan",
                "--adoption",
                f"{mod_name}:ADOPTION_MAP",
                "--format",
                "sql",
            ]
        )
        assert rc_ap_sql == 0
        ap_sql = capsys.readouterr().out
        assert "PHASE 2 (TRANSACTIONAL DDL)" in ap_sql
    finally:
        sys.modules.pop(mod_name, None)


@pytest.mark.integration
async def test_onboarding_cli_blocker_exit_code_and_runner_edges(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cover exit code 3 on blockers, scaffold edge cases, and finalize_external failure path."""
    load_sql_schema(
        pg_db,
        pg_info,
        """
        CREATE TABLE parent_t (id BIGINT PRIMARY KEY);
        CREATE TABLE child_t (extra TEXT) INHERITS (parent_t);
        CREATE TABLE no_code_tt (id INTEGER PRIMARY KEY, weight INTEGER NOT NULL);
        CREATE TABLE comp_tt (a INTEGER, b INTEGER, PRIMARY KEY (a, b));
        CREATE TABLE plain_tt (id INTEGER PRIMARY KEY, label TEXT NOT NULL);
        INSERT INTO plain_tt (id, label) VALUES (1, 'one');
        """,
    )
    rc = await pgm.run_cli(["--dsn", pg_info.dsn, "--schema", pg_db.schema, "audit-schema"])
    assert rc == 3
    assert "BLOCKER" in capsys.readouterr().out

    # Exercise scaffold_from_db branches where a forced TypeTable lacks a single PK or code col,
    # or has a text col not caught as a TypeTableCandidate (no UNIQUE constraint).
    custom_ad = pgm.AdoptionMap(
        tables={
            "no_code_tt": pgm.TableMapping(target="no_code_type", as_type_table=True),
            "comp_tt": pgm.TableMapping(
                target="comp_type", as_type_table=True, pk_strategy="add_surrogate"
            ),
            "plain_tt": pgm.TableMapping(
                target="plain_type",
                columns={"id": "plain_type_id", "label": "code"},
                as_type_table=True,
            ),
            "missing_tt": pgm.TableMapping(target="missing_type", as_type_table=True),
        },
        ignore_tables=frozenset({"parent_t", "child_t"}),
    )
    scaf = await pgm.scaffold_from_db(pg_db, schema=pg_db.schema, adoption=custom_ad)
    assert "class PlainType" in scaf.code
    assert scaf.warnings

    # Exercise finalize_external failure recording when a post-commit step fails.
    class FailItem(pg.Table):
        fail_item_id: pg.Col[int] = pg.pk(default=pg.identity())

    bad_plan = pgm.compile_plan(
        (
            pgm.CreateIndex(
                table="nonexistent_tbl",
                index=pgm.IndexSnapshot(name="idx_bad_missing", columns=("x",)),
            ),
        ),
        schema=pg_db.schema,
        version="0001_fail_ext",
        name="fail_ext",
        online=True,
    )
    with pytest.raises(pg.PostgresError):
        await pgm.finalize_external(
            pg_db,
            bad_plan,
            tables=(FailItem,),
            schema=pg_db.schema,
        )
    hist = await pgm.migration_history(pg_db, schema=pg_db.schema)
    assert any(h.version == "0001_fail_ext" for h in hist)
