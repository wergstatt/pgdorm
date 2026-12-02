# Legacy assimilation: audit_schema, scaffold_from_db, Online Plan, DISTINCT ON & PostgresError.

import asyncio
from datetime import UTC, datetime, timedelta

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from schema import DATABASE_URL

SCHEMA = "ex_assimilating_legacy_hostel"


class TuskStayV1:
    class TuskStay(pg.Table):
        tusk_stay_id: Col[int] = pg.pk(default=pg.identity())
        guest_email: Col[str] = pg.col()
        room_code: Col[str] = pg.col()
        stay_duration: Col[timedelta] = pg.col()
        checked_in_at: Col[datetime] = pg.col()

        __indexes__ = (pg.Index(guest_email, checked_in_at, name="ix_tusk_stay_latest"),)


class TuskStayV2:
    class TuskStay(pg.Table):
        tusk_stay_id: Col[int] = pg.pk(default=pg.identity())
        guest_email: Col[str] = pg.col()
        room_code: Col[str] = pg.col()
        stay_duration: Col[timedelta] = pg.col()
        checked_in_at: Col[datetime] = pg.col()
        folio_ref: Col[str | None] = pg.col(default=None, unique=True)

        __indexes__ = (pg.Index(guest_email, checked_in_at, name="ix_tusk_stay_latest"),)
        __constraints__ = (
            pg.Check(
                expr_sql="stay_duration > INTERVAL '0 seconds'",
                name="ck_tusk_stay_positive_duration",
            ),
        )


async def audit_and_scaffold_hostel(pool: pg.Pool) -> None:
    # 1. Create the Tusk Inn schema and audit + scaffold it with mode="assimilate".
    await pool.create_all(TuskStayV1.TuskStay)
    report = await pgm.audit_schema(pool)
    scaf = await pgm.scaffold_from_db(pool, mode="assimilate", assimilate_enums=True)
    has_table = "class TuskStay(pg.Table):" in scaf.code
    has_interval = "timedelta" in scaf.code
    print(
        f"audit blockers={len(report.blockers)} scaffold: table={has_table} interval={has_interval}"
    )
    # => audit blockers=0 scaffold: table=True interval=True

    # 2. Plan a lock-safe online pass: UNIQUE INDEX CONCURRENTLY + CHECK NOT VALID / VALIDATE.
    plan = await pgm.plan_migration(pool, (TuskStayV2.TuskStay,))
    sqls = [step.sql for step in plan.steps if step.sql]
    has_concurrent = any("CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"online plan: concurrent={has_concurrent} not_valid={has_not_valid} "
        f"validate={has_validate}"
    )
    # => online plan: concurrent=True not_valid=True validate=True

    await pgm.sync_schema(pool, (TuskStayV2.TuskStay,), version="0001_harden_tusk")


async def distinct_on_and_structured_errors(pool: pg.Pool) -> None:
    # 1. Seed multiple stays per guest, then deduplicate with PostgreSQL SELECT DISTINCT ON.
    t1 = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, 15, 0, tzinfo=UTC)
    await pool.execute(
        pg.insert_many(
            TuskStayV2.TuskStay,
            [
                TuskStayV2.TuskStay(
                    guest_email="jumbo@savanna.org",
                    room_code="T-101",
                    stay_duration=timedelta(days=2),
                    checked_in_at=t1,
                    folio_ref="TUSK-001",
                ),
                TuskStayV2.TuskStay(
                    guest_email="jumbo@savanna.org",
                    room_code="T-204",
                    stay_duration=timedelta(days=3),
                    checked_in_at=t2,
                    folio_ref="TUSK-002",
                ),
                TuskStayV2.TuskStay(
                    guest_email="pip@borneo.org",
                    room_code="T-102",
                    stay_duration=timedelta(days=1),
                    checked_in_at=t1,
                    folio_ref="TUSK-003",
                ),
            ],
        )
    )

    async with pool.trace() as tr:
        latest = await pool.all(
            pg.select(TuskStayV2.TuskStay)
            .distinct(TuskStayV2.TuskStay.guest_email)
            .order_by(
                TuskStayV2.TuskStay.guest_email.asc(),
                TuskStayV2.TuskStay.checked_in_at.desc(),
            )
        )
    summary = ", ".join(f"{r.guest_email}->{r.room_code}" for r in latest)
    print(f"latest stay per guest ({tr.rtts} RTT): {summary}")
    # => latest stay per guest (1 RTT): jumbo@savanna.org->T-204, pip@borneo.org->T-102

    # 2. Structured PostgresError fields expose exact SQLSTATE, table, constraint, and detail.
    try:
        await pool.execute(
            pg.insert(TuskStayV2.TuskStay).values(
                TuskStayV2.TuskStay(
                    guest_email="bram@tundra.org",
                    room_code="T-301",
                    stay_duration=timedelta(seconds=0),
                    checked_in_at=t2,
                    folio_ref="TUSK-004",
                )
            )
        )
    except pg.CheckViolationError as exc:
        print(f"error: sqlstate={exc.sqlstate} table={exc.table_name} ck={exc.constraint_name}")
        # => error: sqlstate=23514 table=tusk_stay ck=ck_tusk_stay_positive_duration


async def run(pool: pg.Pool) -> None:
    await audit_and_scaffold_hostel(pool)
    await distinct_on_and_structured_errors(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
