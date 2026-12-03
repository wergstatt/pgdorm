"""LangGraph AsyncPostgresStore adoption ladder (audit, bind, fresh build, assimilate, ops)."""

from pathlib import Path

import pytest

import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.langgraph_store.store import PgdormStore
from tests.test_support.ladder import (
    apply_sql,
    drop_schema,
    error_text,
    prepare_schema,
    record,
    residual,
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


async def test_1_audit(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_lgs_audit"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "1_audit", await run_audit(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


async def test_2_bind(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_lgs_bind"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "2_bind", await run_bind(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


async def test_3_fresh_build(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    src = f"{pg_db.schema}_lgs_src"
    dst = f"{pg_db.schema}_lgs_dst"
    _setup(pg_db, pg_info, src)
    prepare_schema(pg_db, pg_info, dst)
    try:
        outcome = await run_fresh_build(pg_info, src, dst)
        record(CAPTURED_DIR, "3_fresh_build", outcome, request)
    finally:
        drop_schema(pg_db, pg_info, dst)
        drop_schema(pg_db, pg_info, src)


async def test_5_assimilate(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Assimilate LangGraph Store's upstream SQL schema into idiomatic pgdorm models cleanly."""
    schema = f"{pg_db.schema}_lgs_assimilate"
    _setup(pg_db, pg_info, schema)
    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, schema) as pool:
            live = await pgm.introspect_schema(pool, schema)
            adoption = pgm.suggest_adoption_map(live, mode=pgm.enums.ScaffoldMode.ASSIMILATE)
            scaffold = await pgm.scaffold_from_db(
                pool, schema=schema, adoption=adoption, mode=pgm.enums.ScaffoldMode.ASSIMILATE
            )
            ns: dict[str, object] = {}
            exec(compile(scaffold.code, "<assimilate scaffold>", "exec"), ns)
            app = ns["APP"]
            assert isinstance(app, pgm.MigrationApp)

            adoption_plan = await pgm.plan_adoption(
                pool, app.tables, adoption=adoption, schema=schema, online=False
            )
            assert len(adoption_plan.impact_warnings) == 0
            for step in adoption_plan.plan.steps:
                await pgm.execute_step(pool, step)

            left = await residual(pool, schema, app)
            assert left == 0
            outcome = {
                "status": "pass",
                "planned_ops": len(adoption_plan.plan.ops),
                "impact_warnings": len(adoption_plan.impact_warnings),
                "residual_ops": left,
                "detail": (
                    f"{len(adoption_plan.plan.ops)} assimilation ops applied cleanly, "
                    "0 blockers, 0 residual ops"
                ),
            }
    except Exception as exc:
        outcome = {"status": "fail", "detail": error_text(exc, schema)}
    finally:
        drop_schema(pg_db, pg_info, schema)
    record(CAPTURED_DIR, "5_assimilate", outcome, request)


async def test_6_ports(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Verify core BaseStore operations: put, get, search, list_namespaces, delete."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        store = PgdormStore(pool)
        await store.setup()

        await store.aput(("users", "alice", "memories"), "m1", {"text": "likes espresso"})
        await store.aput(("users", "alice", "memories"), "m2", {"text": "german keyboard"})
        await store.aput(("users", "bob", "memories"), "m1", {"text": "prefers tea"})

        got = await store.aget(("users", "alice", "memories"), "m1")
        assert got is not None
        assert got.value == {"text": "likes espresso"}

        found = await store.asearch(("users", "alice"))
        assert [i.key for i in found] == ["m1", "m2"]

        namespaces = await store.alist_namespaces(prefix=("users",), max_depth=2)
        assert namespaces == [("users", "alice"), ("users", "bob")]

        await store.adelete(("users", "alice", "memories"), "m2")
        assert await store.aget(("users", "alice", "memories"), "m2") is None

        record(
            CAPTURED_DIR,
            "6_ports",
            {
                "status": "pass",
                "ported": ["put", "get", "search", "list_namespaces", "delete"],
                "not_ported": {},
            },
            request,
        )
