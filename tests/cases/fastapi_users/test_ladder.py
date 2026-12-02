"""FastAPI-Users adoption ladder (audit, bind, fresh build, assimilate)."""

from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.ladder import (
    apply_sql,
    drop_schema,
    prepare_schema,
    record,
    run_audit,
    run_bind,
    run_fresh_build,
    schema_pool,
)

CASE_DIR = Path(__file__).parent
UPSTREAM_SQL = (CASE_DIR / "upstream" / "schema.sql").read_text(encoding="utf-8")
CAPTURED_DIR = CASE_DIR / "__captured__" / "ladder"

pytestmark = [pytest.mark.cases, pytest.mark.integration]


def _setup(pg_db: TestDB, pg_info: PgContainerInfo, schema: str) -> None:
    prepare_schema(pg_db, pg_info, schema)
    apply_sql(pg_db, pg_info, schema, UPSTREAM_SQL)


@pytest.mark.asyncio
async def test_1_audit(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_fu_audit"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "1_audit", await run_audit(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


@pytest.mark.asyncio
async def test_2_bind(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_fu_bind"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "2_bind", await run_bind(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


@pytest.mark.asyncio
async def test_3_fresh_build(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    src = f"{pg_db.schema}_fu_src"
    dst = f"{pg_db.schema}_fu_dst"
    _setup(pg_db, pg_info, src)
    prepare_schema(pg_db, pg_info, dst)
    try:
        outcome = await run_fresh_build(pg_info, src, dst)
        record(CAPTURED_DIR, "3_fresh_build", outcome, request)
    finally:
        drop_schema(pg_db, pg_info, dst)
        drop_schema(pg_db, pg_info, src)


@pytest.mark.asyncio
async def test_5_assimilate(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Assimilate FastAPI-Users' `"user"` + `oauth_account` schema onto pgdorm conventions."""
    schema = f"{pg_db.schema}_fu_assim"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            scaf = await pgm.scaffold_from_db(pool, schema=schema, mode="assimilate")
            ns: dict[str, object] = {}
            exec(compile(scaf.code, "<assimilate scaffold>", "exec"), ns)
            app = ns["APP"]
            adoption = ns["ADOPTION_MAP"]
            assert isinstance(app, pgm.MigrationApp)
            assert isinstance(adoption, pgm.AdoptionMap)
            ap = await pgm.plan_adoption(
                pool,
                app.tables,
                adoption=adoption,
                schema=schema,
                version="0001_fu_adopt",
                name="fu_adopt",
                online=True,
            )
            mig = pgm.Migration(version="0001_fu_adopt", name="fu_adopt", ops=ap.plan.ops)
            await pgm.upgrade_schema(
                pool,
                (mig,),
                schema=schema,
                tables=app.tables,
                online=True,
                allow_breaking=True,
                allow_destructive=True,
            )
            replan = await pgm.plan_migration(pool, app.tables, schema=schema)
            assert replan.ops == (), f"Post-assimilation re-plan not empty: {replan.ops}"
            record(
                CAPTURED_DIR,
                "5_assimilate",
                {
                    "status": "pass",
                    "detail": f"{len(app.tables)} tables assimilated cleanly (0 residual ops)",
                    "tables": len(app.tables),
                    "residual_ops": len(replan.ops),
                },
                request,
            )
    finally:
        drop_schema(pg_db, pg_info, schema)
