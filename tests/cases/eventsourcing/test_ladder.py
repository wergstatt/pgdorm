"""Python eventsourcing adoption ladder (audit, bind, fresh build, assimilate, ops)."""

from pathlib import Path
from uuid import uuid4

import pytest
from eventsourcing.persistence import IntegrityError, StoredEvent

import pgdorm.migrate as pgm
from pgdorm.testing import PgContainerInfo, TestDB
from tests.cases.eventsourcing.recorder import PgdormApplicationRecorder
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
    schema = f"{pg_db.schema}_es_audit"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "1_audit", await run_audit(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


async def test_2_bind(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    schema = f"{pg_db.schema}_es_bind"
    _setup(pg_db, pg_info, schema)
    try:
        async with schema_pool(pg_info, schema) as pool:
            record(CAPTURED_DIR, "2_bind", await run_bind(pool, schema), request)
    finally:
        drop_schema(pg_db, pg_info, schema)


async def test_3_fresh_build(
    pg_db: TestDB, pg_info: PgContainerInfo, request: pytest.FixtureRequest
) -> None:
    src = f"{pg_db.schema}_es_src"
    dst = f"{pg_db.schema}_es_dst"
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
    """Assimilate eventsourcing's `stored_events` schema into idiomatic pgdorm cleanly."""
    schema = f"{pg_db.schema}_es_assimilate"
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
    """Verify ApplicationRecorder core ops: UNNEST insert, select, notifications, concurrency."""
    async with schema_pool(pg_info, pg_db.schema) as pool:
        rec = PgdormApplicationRecorder(pool)
        await rec.setup()

        oid = uuid4()
        ids = await rec.ainsert_events(
            [
                StoredEvent(oid, 1, "Order.Created", b'{"total":42}'),
                StoredEvent(oid, 2, "Order.Paid", b'{"paid":true}'),
                StoredEvent(oid, 3, "Order.Shipped", b'{"carrier":"DHL"}'),
            ]
        )
        assert ids == [1, 2, 3]

        events = await rec.aselect_events(oid, gt=1)
        assert [e.originator_version for e in events] == [2, 3]

        notifs = await rec.aselect_notifications(start=1, limit=10)
        assert [n.id for n in notifs] == [1, 2, 3]
        assert await rec.amax_notification_id() == 3

        with pytest.raises(IntegrityError):
            await rec.ainsert_events([StoredEvent(oid, 2, "Order.Conflict", b"{}")])

        record(
            CAPTURED_DIR,
            "6_ports",
            {
                "status": "pass",
                "ported": [
                    "insert_events",
                    "select_events",
                    "select_notifications",
                    "max_notification_id",
                    "optimistic_concurrency",
                ],
                "not_ported": {},
            },
            request,
        )
