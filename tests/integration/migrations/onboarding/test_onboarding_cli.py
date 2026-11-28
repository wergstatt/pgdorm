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


@pytest.mark.integration
async def test_onboarding_catalog_and_cli_remaining_branches(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover empty schema, domains, foreign/partitioned tables, multidim arrays, and post-commit."""
    # 1. Empty schema covers all empty-OID guards in introspect_catalog_extras.
    empty_rep = await pgm.audit_schema(pg_db, schema=pg_db.schema)
    assert empty_rep.migratable is True
    assert empty_rep.snapshot.tables == {}

    # 2. Seed partitioned table, foreign table, domain, ON UPDATE CASCADE DEFERRABLE FK,
    #    multi-dim array, custom enum, and view referencing pg_catalog.pg_class.
    load_sql_schema(
        pg_db,
        pg_info,
        """
        CREATE DOMAIN pos_int AS integer CHECK (VALUE > 0);
        CREATE TYPE mood_kind AS ENUM ('happy', 'calm');

        CREATE TABLE parent_ref (
            parent_ref_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY
        );

        CREATE TABLE child_meta (
            child_meta_id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            parent_ref_id BIGINT REFERENCES parent_ref(parent_ref_id)
                ON UPDATE CASCADE DEFERRABLE INITIALLY DEFERRED,
            qty pos_int NOT NULL,
            mood mood_kind NOT NULL,
            matrix INTEGER[][] NOT NULL
        );

        CREATE TABLE log_part (
            log_part_id BIGINT NOT NULL,
            day DATE NOT NULL,
            PRIMARY KEY (log_part_id, day)
        ) PARTITION BY RANGE (day);

        CREATE FOREIGN TABLE ext_ft (x INTEGER) SERVER pgdorm_noop_srv;

        CREATE VIEW v_catalog_only AS
        SELECT relname FROM pg_catalog.pg_class LIMIT 1;
        """,
    )

    rep = await pgm.audit_schema(pg_db, schema=pg_db.schema)
    assert rep.migratable is False
    codes = {f.code for f in rep.findings}
    assert "FOREIGN_TABLE_PRESENT" in codes
    assert "MULTIDIM_ARRAY_TYPE" in codes
    assert "FK_ON_UPDATE_ACTION" in codes
    assert "DEFERRABLE_CONSTRAINT" in codes
    assert "pos_int" in rep.extras.pg_domains

    # 3. `scaffold` prints warnings to stderr for custom enum column.
    rc_scaf = await pgm.run_cli(
        [
            "--dsn",
            pg_info.dsn,
            "--schema",
            pg_db.schema,
            "--ignore-table",
            "ext_ft",
            "scaffold",
        ]
    )
    assert rc_scaf == 0
    assert "Warning:" in capsys.readouterr().err

    # 4. Clean adopt-plan (zero impact warnings) + invalid --adoption targets + finalize_external
    #    with a successful post-commit CREATE INDEX CONCURRENTLY step.
    mod_file = tmp_path / f"clean_mod_{pg_db.schema}.py"
    mod_file.write_text(
        "import pgdorm as pg\n"
        "import pgdorm.migrate as pgm\n\n"
        "class ParentRef(pg.Table):\n"
        "    parent_ref_id: pg.Col[int] = pg.pk(default=pg.identity())\n\n"
        "ADOPTION_MAP = pgm.AdoptionMap(\n"
        "    tables={'parent_ref': pgm.TableMapping(target='parent_ref')},\n"
        "    ignore_tables=frozenset({'child_meta', 'log_part', 'ext_ft'}),\n"
        ")\n"
        "APP = pgm.MigrationApp(tables=(ParentRef,), ignore_tables=ADOPTION_MAP.ignore_tables)\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    mod_name = mod_file.stem
    try:
        rc_clean = await pgm.run_cli(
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
        assert rc_clean == 0
        assert "IMPACT WARNINGS" not in capsys.readouterr().out

        with pytest.raises(ValueError, match="Invalid adoption target"):
            await pgm.run_cli(
                [
                    "--dsn",
                    pg_info.dsn,
                    "--schema",
                    pg_db.schema,
                    "--app",
                    f"{mod_name}:APP",
                    "adopt-plan",
                    "--adoption",
                    "missing_colon",
                ]
            )
        with pytest.raises(TypeError, match=r"expected pgm\.AdoptionMap"):
            await pgm.run_cli(
                [
                    "--dsn",
                    pg_info.dsn,
                    "--schema",
                    pg_db.schema,
                    "--app",
                    f"{mod_name}:APP",
                    "adopt-plan",
                    "--adoption",
                    f"{mod_name}:APP",
                ]
            )
    finally:
        sys.modules.pop(mod_name, None)

    class ParentRef(pg.Table):
        parent_ref_id: pg.Col[int] = pg.pk(default=pg.identity())

    post_plan = pgm.compile_plan(
        (
            pgm.CreateIndex(
                table="parent_ref",
                index=pgm.IndexSnapshot(name="idx_parent_ref_post", columns=("parent_ref_id",)),
            ),
        ),
        schema=pg_db.schema,
        version="0001_post_ext",
        name="post_ext",
        online=True,
    )
    rec = await pgm.finalize_external(
        pg_db,
        post_plan,
        tables=(ParentRef,),
        schema=pg_db.schema,
        ignore_tables=frozenset({"child_meta", "log_part", "ext_ft"}),
    )
    assert rec.version == "0001_post_ext"
