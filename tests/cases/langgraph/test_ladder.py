"""LangGraph PostgresSaver adoption ladder (audit, bind, fresh build, assimilate, ops)."""

from dataclasses import replace
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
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


@pytest.mark.asyncio
async def test_1_audit(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_lg_audit"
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
    schema = f"{pg_db.schema}_lg_bind"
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
    src = f"{pg_db.schema}_lg_src"
    dst = f"{pg_db.schema}_lg_dst"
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
    """Assimilate LangGraph's upstream SQL schema into idiomatic pgdorm models cleanly."""
    schema = f"{pg_db.schema}_lg_assimilate"
    _setup(pg_db, pg_info, schema)
    outcome: dict[str, object]
    try:
        async with schema_pool(pg_info, schema) as pool:
            live = await pgm.introspect_schema(pool, schema)
            suggested = pgm.suggest_adoption_map(live, mode="assimilate")
            # Avoid `checkpoints` -> `checkpoint` colliding with existing `checkpoint_id` column.
            updated_tables = dict(suggested.tables)
            if "checkpoints" in updated_tables:
                updated_tables["checkpoints"] = replace(
                    updated_tables["checkpoints"], target="lg_checkpoint"
                )
            adoption = pgm.AdoptionMap(
                tables=frozendict(updated_tables),
                ignore_tables=suggested.ignore_tables,
            )
            scaffold = await pgm.scaffold_from_db(
                pool, schema=schema, adoption=adoption, mode="assimilate"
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


@pytest.mark.asyncio
async def test_6_ports(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    """Verify core LangGraph checkpoint put, lineage, and latest lookup."""

    class GraphCheckpoint(pg.Table):
        graph_checkpoint_id: pg.Col[int] = pg.pk()
        thread_id: pg.Col[str]
        parent_id: pg.Col[int | None] = pg.col(default=None)
        payload: pg.Col[bytes]

    async with schema_pool(pg_info, pg_db.schema) as pool:
        await pool.create_all(GraphCheckpoint)
        first = await pool.one(
            pg.insert(GraphCheckpoint)
            .values(GraphCheckpoint(graph_checkpoint_id=1, thread_id="t-1", payload=b'{"step":0}'))
            .returning(GraphCheckpoint)
        )
        await pool.execute(
            pg.insert(GraphCheckpoint).values(
                GraphCheckpoint(
                    graph_checkpoint_id=2,
                    thread_id="t-1",
                    parent_id=first.graph_checkpoint_id,
                    payload=b'{"step":1}',
                )
            )
        )
        latest = await pool.one(
            pg.select(GraphCheckpoint)
            .where(GraphCheckpoint.thread_id == "t-1")
            .order_by(GraphCheckpoint.graph_checkpoint_id.desc())
            .limit(1)
        )
        assert latest.parent_id == 1
        record(
            CAPTURED_DIR,
            "6_ports",
            {
                "status": "pass",
                "ported": ["put_checkpoint", "link_parent", "get_latest"],
                "not_ported": {},
            },
            request,
        )
