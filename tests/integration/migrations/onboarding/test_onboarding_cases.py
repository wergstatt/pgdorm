import ast
import tomllib
from pathlib import Path
from typing import cast

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema, run_external_sql_tx

CASES_DIR = Path(__file__).parent / "cases"
CASE_DIRS = sorted(p for p in CASES_DIR.iterdir() if p.is_dir() and (p / "schema.sql").is_file())


def _exec_models(code: str) -> tuple[pgm.MigrationApp, pgm.AdoptionMap, dict[str, object]]:
    ast.parse(code)
    ns: dict[str, object] = {}
    exec(compile(code, "<scaffold>", "exec"), ns)
    app = ns["APP"]
    adoption = ns["ADOPTION_MAP"]
    assert isinstance(app, pgm.MigrationApp)
    assert isinstance(adoption, pgm.AdoptionMap)
    pg.Registry(*app.tables).freeze()
    return app, adoption, ns


@pytest.mark.integration
@pytest.mark.parametrize("case_dir", CASE_DIRS, ids=lambda p: p.name)
async def test_onboarding_sql_case(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    case_dir: Path,
) -> None:
    """Data-driven TDD harness: seed any legacy `.sql`, audit, scaffold, assimilate, verify."""
    cfg = tomllib.loads((case_dir / "case.toml").read_text(encoding="utf-8"))
    load_sql_schema(pg_db, pg_info, (case_dir / "schema.sql").read_text(encoding="utf-8"))
    seed_file = case_dir / "seed.sql"
    if seed_file.is_file():
        load_sql_schema(pg_db, pg_info, seed_file.read_text(encoding="utf-8"))

    ignore_tables = frozenset(str(t) for t in cfg.get("ignore_tables", ()))
    type_tables = frozenset(str(t) for t in cfg.get("type_tables", ()))
    expect_migratable = bool(cfg.get("expect_migratable", True))

    report = await pgm.audit_schema(pg_db, schema=pg_db.schema, ignore_tables=ignore_tables)
    assert report.migratable is expect_migratable
    finding_codes = {f.code for f in report.findings}
    for expected_code in cfg.get("expect_findings", ()):
        assert expected_code in finding_codes, (
            f"{case_dir.name}: missing expected finding {expected_code!r}; got {finding_codes}"
        )

    if not expect_migratable:
        blocker_codes = {b.code for b in report.blockers}
        for expected_blocker in cfg.get("expect_blockers", ()):
            assert expected_blocker in blocker_codes
        return

    # 1. Scaffold compliant Python 3.15+ models directly from live PG catalog.
    scaf = await pgm.scaffold_from_db(
        pg_db,
        schema=pg_db.schema,
        type_tables=type_tables,
        ignore_tables=ignore_tables,
    )
    migrate_serial_tables = frozenset(str(t) for t in cfg.get("migrate_serial_tables", ()))
    if migrate_serial_tables:
        updated_tables = {
            src: (
                pgm.TableMapping(
                    target=m.target,
                    columns=m.columns,
                    as_type_table=m.as_type_table,
                    pk_strategy=m.pk_strategy,
                    migrate_serial_to_identity=True,
                )
                if src in migrate_serial_tables
                else m
            )
            for src, m in scaf.adoption_map.tables.items()
        }
        custom_adoption = pgm.AdoptionMap(
            tables=updated_tables, ignore_tables=scaf.adoption_map.ignore_tables
        )
        scaf = await pgm.scaffold_from_db(
            pg_db,
            schema=pg_db.schema,
            adoption=custom_adoption,
            type_tables=type_tables,
            ignore_tables=ignore_tables,
        )

    app, adoption, _ns = _exec_models(scaf.code)
    assert set(scaf.table_names) == set(cfg["expect_tables"])

    # 2. Plan exact-target assimilation against live PG 18.
    ap = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
        version="0001_assimilate",
        name=case_dir.name,
        online=True,
    )
    # Never drop unmanaged indexes (GIN, expression, INCLUDE).
    for step in ap.plan.steps:
        if step.sql and "DROP INDEX" in step.sql:
            assert "idx_accounts_tags_gin" not in step.sql
            assert "idx_accounts_lower_email" not in step.sql
            assert "idx_accounts_active_inc" not in step.sql

    # 3. Execute assimilation (either via atomic external TX bridge or upgrade_schema).
    if cfg.get("external_tx", False):
        assert ap.impact_warnings, f"{case_dir.name}: expected rename impact warnings"
        captured_tx_sql: list[str] = []

        async def _collect(sql: str) -> None:
            captured_tx_sql.append(sql)

        tx_count = await pgm.execute_plan_tx(ap.plan, _collect)
        assert tx_count == len(captured_tx_sql) and tx_count > 0
        pre_sql = [str(s) for s in cfg.get("pre_ddl_sql", ())]
        post_sql = [str(s) for s in cfg.get("post_ddl_sql", ())]
        run_external_sql_tx(pg_db, pg_info, [*pre_sql, *captured_tx_sql, *post_sql])
        rec = await pgm.finalize_external(
            pg_db,
            ap.plan,
            tables=app.tables,
            schema=pg_db.schema,
            ignore_tables=ignore_tables,
        )
        assert rec.version == "0001_assimilate"
        # Verify all unmanaged objects survived intact in live catalog.
        extras_after = await pgm.introspect_catalog_extras(
            pg_db, pg_db.schema, include_definitions=True
        )
        assert {v.name for v in extras_after.views} >= {"v_active_accounts", "mv_account_counts"}
        assert {r.name for r in extras_after.routines} >= {
            "touch_account_fn",
            "noop_account_proc",
        }
        assert {t.name for t in extras_after.triggers} >= {"trg_accounts_touch"}
        live_after = await pgm.introspect_schema(pg_db, pg_db.schema, ignore_tables=ignore_tables)
        unmanaged_names = {u.name for u in live_after.tables["account"].unmanaged_indexes}
        assert unmanaged_names == {
            "idx_accounts_tags_gin",
            "idx_accounts_lower_email",
            "idx_accounts_active_inc",
        }
    else:
        mig = pgm.Migration(
            version="0001_assimilate",
            name=case_dir.name,
            ops=ap.plan.ops,
        )
        applied = await pgm.upgrade_schema(
            pg_db,
            (mig,),
            schema=pg_db.schema,
            tables=app.tables,
            online=True,
            allow_breaking=True,
            allow_destructive=True,
            ignore_tables=ignore_tables,
        )
        assert len(applied) == 1

    # 4. If serial -> identity was enabled, sync identity sequence from MAX(pk) and verify insert.
    if migrate_serial_tables:
        account_cls = next(t for t in app.tables if t.__pg_table__ == "account")
        next_id = await pgm.sync_identity_from_max(
            pg_db, account_cls, "account_id", schema=pg_db.schema
        )
        assert next_id == 3

    # 5. Verify post-assimilation drift is clean and existing data survived.
    drift = await pgm.check_drift(
        pg_db, schema=pg_db.schema, tables=app.tables, ignore_tables=ignore_tables
    )
    assert drift.in_sync, f"{case_dir.name}: post-assimilation drift: {drift.items}"

    # Verify every assimilated table can be queried cleanly via typed pgdorm ORM.
    for tbl_cls in app.tables:
        rows = await pg_db.all(pg.select(tbl_cls))
        assert isinstance(rows, list)
        if tbl_cls.__pg_is_type_table__:
            assert len(rows) >= 1

    # Verify ignored tables were never dropped.
    if ignore_tables:
        full_live = await pgm.introspect_schema(pg_db, pg_db.schema)
        for ign in ignore_tables:
            assert ign in full_live.tables

    # Verify phased SQL blueprint renders cleanly for every migratable case.
    phased_sql = pgm.render_phased_sql(ap)
    assert "PHASE 2 (TRANSACTIONAL DDL)" in phased_sql
    assert cast(str, ap.to_dict()["version"]) == "0001_assimilate"
