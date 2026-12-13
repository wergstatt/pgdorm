import ast
import json
import re
import tomllib
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.migrate._plan as pgm_plan
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.onboarding import load_sql_schema, run_external_sql_tx

_ROOT = Path(__file__).parent
CASES_DIR = _ROOT / "cases"
FRAMEWORKS_DIR = _ROOT / "frameworks"


def _discover_cases() -> list[tuple[str, Path]]:
    items: list[tuple[str, Path]] = []
    for group_name, folder in (("cases", CASES_DIR), ("frameworks", FRAMEWORKS_DIR)):
        if not folder.is_dir():
            continue
        for case_dir in sorted(folder.iterdir()):
            if case_dir.is_dir() and (case_dir / "schema.sql").is_file():
                items.append((f"{group_name}/{case_dir.name}", case_dir))
    return items


ALL_CASES = _discover_cases()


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


def _customize_mapping(
    mapping: pgm.TableMapping,
    *,
    target: str | None,
    serial: bool,
    pk_renames: dict[str, str],
) -> pgm.TableMapping:
    """Apply a case's `rename_tables` / `migrate_serial_tables` overrides to a scaffolded rule."""
    serial = mapping.migrate_serial_to_identity or serial
    columns = frozendict({s: pk_renames.get(d, d) for s, d in mapping.columns.items()})
    if target is None:
        return replace(mapping, columns=columns, migrate_serial_to_identity=serial)
    return replace(mapping, target=target, columns=columns, migrate_serial_to_identity=serial)


_UTC_VER_RE = re.compile(r"\b\d{8}_[a-z]{6}(?=_|\b)")
_CHECKSUM_RE = re.compile(
    r"(-- Checksum: )[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


def _normalize_schema(text: str, schema: str) -> str:
    cleaned = _UTC_VER_RE.sub("<UTC_VER>", text.replace(schema, "public"))
    return _CHECKSUM_RE.sub(r"\1<CHECKSUM>", cleaned)


def _normalize_obj(obj: Any, schema: str) -> Any:
    if isinstance(obj, str):
        return _normalize_schema(obj, schema)
    if isinstance(obj, list):
        return [_normalize_obj(v, schema) for v in obj]
    if isinstance(obj, dict):
        return {k: _normalize_obj(v, schema) for k, v in obj.items()}
    return obj


def _assert_or_update_capture(path: Path, content: str, *, update: bool) -> None:
    expected = content.rstrip() + "\n"
    if update:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected, encoding="utf-8")
        return
    if not path.is_file():
        raise AssertionError(
            f"Missing captured onboarding snapshot {path}. "
            "Run pytest tests/integration/migrations/onboarding/ --update-onboarding."
        )
    actual = path.read_text(encoding="utf-8")
    assert actual == expected, (
        f"Captured onboarding snapshot drifted: {path.name}. "
        "Re-run with --update-onboarding if intentional."
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("case_id", "case_dir"),
    ALL_CASES,
    ids=[cid for cid, _ in ALL_CASES],
)
async def test_onboarding_sql_case(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
    case_id: str,
    case_dir: Path,
) -> None:
    """Data-driven TDD harness: seed any legacy `.sql`, audit, scaffold, assimilate, verify."""
    update_captures = bool(request.config.getoption("--update-onboarding"))
    captured_dir = case_dir / "__captured__"

    cfg = tomllib.loads((case_dir / "case.toml").read_text(encoding="utf-8"))
    load_sql_schema(pg_db, pg_info, (case_dir / "schema.sql").read_text(encoding="utf-8"))
    seed_file = case_dir / "seed.sql"
    if seed_file.is_file():
        load_sql_schema(pg_db, pg_info, seed_file.read_text(encoding="utf-8"))

    ignore_tables = frozenset(str(t) for t in cfg.get("ignore_tables", ()))
    type_tables = frozenset(str(t) for t in cfg.get("type_tables", ()))
    expect_migratable = bool(cfg.get("expect_migratable", True))
    live_before = await pgm.introspect_schema(pg_db, pg_db.schema, ignore_tables=ignore_tables)
    fks_before = sum(len(t.foreign_keys) for t in live_before.tables.values())

    report = await pgm.audit_schema(pg_db, schema=pg_db.schema, ignore_tables=ignore_tables)
    assert report.migratable is expect_migratable
    finding_codes = {f.code for f in report.findings}
    for expected_code in cfg.get("expect_findings", ()):
        assert expected_code in finding_codes, (
            f"{case_id}: missing expected finding {expected_code!r}; got {finding_codes}"
        )

    audit_payload = _normalize_obj(report.to_dict(), pg_db.schema)
    _assert_or_update_capture(
        captured_dir / "audit.json",
        json.dumps(audit_payload, indent=2, sort_keys=True),
        update=update_captures,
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
        options=pgm.ScaffoldOptions(type_tables=type_tables, ignore_tables=ignore_tables),
    )
    migrate_serial_tables = frozenset(str(t) for t in cfg.get("migrate_serial_tables", ()))
    rename_tables = {str(src): str(dst) for src, dst in cfg.get("rename_tables", {}).items()}
    if migrate_serial_tables or rename_tables:
        pk_renames = {
            f"{m.target}_id": f"{rename_tables[src]}_id"
            for src, m in scaf.adoption_map.tables.items()
            if src in rename_tables
        }
        updated_tables = {
            src: _customize_mapping(
                m,
                target=rename_tables.get(src),
                serial=src in migrate_serial_tables,
                pk_renames=pk_renames,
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
            options=pgm.ScaffoldOptions(type_tables=type_tables, ignore_tables=ignore_tables),
        )

    _assert_or_update_capture(
        captured_dir / "scaffold.py.txt",
        _normalize_schema(scaf.code, pg_db.schema),
        update=update_captures,
    )

    app, adoption, _ns = _exec_models(scaf.code)
    assert set(scaf.table_names) == set(cfg["expect_tables"])

    # 2. Plan exact-target assimilation against live PostgreSQL.
    ap = await pgm.plan_adoption(
        pg_db,
        app.tables,
        adoption=adoption,
        schema=pg_db.schema,
        title=case_dir.name,
        online=True,
    )
    # Never drop unmanaged indexes (INCLUDE columns).
    protected_indexes = {
        idx_name for names in cfg.get("expect_unmanaged_indexes", {}).values() for idx_name in names
    } | {
        "idx_guests_active_inc",
    }
    for step in ap.plan.steps:
        if step.sql and "DROP INDEX" in step.sql:
            for protected in protected_indexes:
                assert protected not in step.sql

    phased_sql = pgm.render_phased_sql(ap)
    assert "PHASE 2 (TRANSACTIONAL DDL)" in phased_sql
    assert pgm_plan.parse_migration_version(cast(str, ap.to_dict()["version"])) is not None
    _assert_or_update_capture(
        captured_dir / "plan.sql",
        _normalize_schema(phased_sql, pg_db.schema),
        update=update_captures,
    )

    # 3. Execute assimilation (either via atomic external TX bridge or upgrade_schema).
    if cfg.get("external_tx", False):
        assert ap.impact_warnings, f"{case_id}: expected rename impact warnings"
        captured_tx_sql: list[str] = []

        async def _collect(sql: str) -> None:
            captured_tx_sql.append(sql)

        tx_count = await pgm.execute_plan_tx(ap.plan, _collect)
        assert tx_count == len(captured_tx_sql)
        assert tx_count > 0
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
        assert rec.version == ap.plan.version

        extras_after = await pgm.introspect_catalog_extras(
            pg_db, pg_db.schema, include_definitions=True
        )
        expected_views = set(cfg.get("expect_views", ()))
        if expected_views:
            assert {v.name for v in extras_after.views} >= expected_views
        elif case_dir.name == "03_unmanaged_functions_triggers_views":
            assert {v.name for v in extras_after.views} >= {
                "v_active_guests",
                "mv_guest_counts",
            }
            assert {r.name for r in extras_after.routines} >= {
                "touch_guest_fn",
                "noop_guest_proc",
            }
            assert {t.name for t in extras_after.triggers} >= {"trg_guests_touch"}

        live_after = await pgm.introspect_schema(pg_db, pg_db.schema, ignore_tables=ignore_tables)
        expected_unmanaged = cfg.get("expect_unmanaged_indexes")
        if isinstance(expected_unmanaged, dict):
            for tbl_name, idx_names in expected_unmanaged.items():
                actual_unmanaged = {u.name for u in live_after.tables[tbl_name].unmanaged_indexes}
                assert actual_unmanaged == set(idx_names)
        elif case_dir.name == "03_unmanaged_functions_triggers_views":
            unmanaged_names = {u.name for u in live_after.tables["guest"].unmanaged_indexes}
            assert unmanaged_names == {"idx_guests_active_inc"}
    else:
        mig = pgm.Migration(
            version=ap.plan.version,
            title=ap.plan.title,
            ops=ap.plan.ops,
        )
        applied = await pgm.upgrade_schema(
            pg_db,
            (mig,),
            schema=pg_db.schema,
            tables=app.tables,
            allow_breaking=True,
            allow_destructive=True,
            policy=pgm.MigrationPolicy(online=True, ignore_tables=ignore_tables),
        )
        assert len(applied) == 1

    # 4. If serial -> identity was enabled, sync identity sequence from MAX(pk) and verify insert.
    if migrate_serial_tables:
        dorm_cls = next(t for t in app.tables if t.__pg_table__ == "dormitory")
        next_id = await pgm.sync_identity_from_max(
            pg_db, dorm_cls, "dormitory_id", schema=pg_db.schema
        )
        assert next_id == 3

    # 5. Verify post-assimilation drift, zero silent FK loss, and true re-plan idempotence.
    drift = await pgm.check_drift(
        pg_db, schema=pg_db.schema, tables=app.tables, ignore_tables=ignore_tables
    )
    assert drift.in_sync, f"{case_id}: post-assimilation drift: {drift.items}"

    live_post = await pgm.introspect_schema(pg_db, pg_db.schema, ignore_tables=ignore_tables)
    fks_after = sum(len(t.foreign_keys) for t in live_post.tables.values())
    assert fks_after >= fks_before, (
        f"{case_id}: foreign keys dropped during assimilation ({fks_before} -> {fks_after})"
    )

    replan = await pgm.plan_migration(
        pg_db,
        app.tables,
        schema=pg_db.schema,
        ignore_tables=ignore_tables,
    )
    assert replan.ops == (), f"{case_id}: post-assimilation re-plan not empty: {replan.ops}"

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

    if migrate_serial_tables:
        dorm_cls = next(t for t in app.tables if t.__pg_table__ == "dormitory")
        assert issubclass(dorm_cls, pg.Table)
        await pg_db.execute(
            pg.delete(dorm_cls).allow_full_table(reason="verify empty-table identity restart")
        )
        assert (
            await pgm.sync_identity_from_max(pg_db, dorm_cls, "dormitory_id", schema=pg_db.schema)
            == 1
        )
