# Legacy assimilation: audit_schema, scaffold_from_db, Online Plan, DISTINCT ON & PostgresError.
# LEGACY: Tusk Inn (the acquired hostel next door) — shares the legacy hostel domain with Ch. 8.

import asyncio
from datetime import UTC, datetime, timedelta

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from schema import DATABASE_URL

SCHEMA = "ex_assimilating_legacy_hostel"


class BunkStayV1:
    class BunkStay(pg.Table, schema="public"):
        bunk_stay_id: Col[int] = pg.pk(default=pg.identity())
        guest_email: Col[str]
        bunk_code: Col[str]
        stay_duration: Col[timedelta]
        checked_in_at: Col[datetime]

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.guest_email, cls.checked_in_at),)


class BunkStayV2:
    class BunkStay(pg.Table, schema="public"):
        bunk_stay_id: Col[int] = pg.pk(default=pg.identity())
        guest_email: Col[str]
        bunk_code: Col[str]
        stay_duration: Col[timedelta]
        checked_in_at: Col[datetime]
        folio_ref: Col[str | None] = pg.col(
            default=None, unique=True, nulls=pg.enums.UniqueNulls.DISTINCT
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Check(cls.stay_duration > timedelta(0)),
                pg.Index(cls.guest_email, cls.checked_in_at),
            )


async def audit_and_scaffold_hostel(pool: pg.Pool) -> None:
    # 1. Create the Tusk Inn stay log and audit + scaffold it in ASSIMILATE mode.
    await pool.create_all(BunkStayV1.BunkStay)
    report = await pgm.audit_schema(pool)
    scaf = await pgm.scaffold_from_db(
        pool, mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True
    )
    has_table = "class BunkStay(pg.Table):" in scaf.code
    has_interval = "timedelta" in scaf.code
    print(
        f"audit blockers={len(report.blockers)} scaffold: table={has_table} interval={has_interval}"
    )
    # => audit blockers=0 scaffold: table=False interval=True

    # 2. Plan a lock-safe online pass: UNIQUE INDEX CONCURRENTLY + CHECK NOT VALID / VALIDATE.
    plan = await pgm.plan_migration(pool, (BunkStayV2.BunkStay,))
    sqls = [step.sql for step in plan.steps if step.sql]
    has_concurrent = any("CONCURRENTLY" in s for s in sqls)
    has_not_valid = any("NOT VALID" in s for s in sqls)
    has_validate = any("VALIDATE CONSTRAINT" in s for s in sqls)
    print(
        f"online plan: concurrent={has_concurrent} not_valid={has_not_valid} "
        f"validate={has_validate}"
    )
    # => online plan: concurrent=True not_valid=True validate=True

    await pgm.sync_schema(pool, (BunkStayV2.BunkStay,), title="harden_bunk_stay")


async def distinct_on_and_structured_errors(pool: pg.Pool) -> None:
    # 1. Seed multiple stays per guest, then deduplicate with PostgreSQL SELECT DISTINCT ON.
    t1 = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, 15, 0, tzinfo=UTC)
    await pool.execute(
        pg.insert_many(
            BunkStayV2.BunkStay,
            [
                BunkStayV2.BunkStay(
                    guest_email="jumbo@savanna.org",
                    bunk_code="T-101",
                    stay_duration=timedelta(days=2),
                    checked_in_at=t1,
                    folio_ref="TUSK-001",
                ),
                BunkStayV2.BunkStay(
                    guest_email="jumbo@savanna.org",
                    bunk_code="T-204",
                    stay_duration=timedelta(days=3),
                    checked_in_at=t2,
                    folio_ref="TUSK-002",
                ),
                BunkStayV2.BunkStay(
                    guest_email="pip@borneo.org",
                    bunk_code="T-102",
                    stay_duration=timedelta(days=1),
                    checked_in_at=t1,
                    folio_ref="TUSK-003",
                ),
            ],
        )
    )

    async with pool.trace() as tr:
        latest = await pool.all(
            pg.select(BunkStayV2.BunkStay)
            .distinct(BunkStayV2.BunkStay.guest_email)
            .order_by(
                BunkStayV2.BunkStay.guest_email.asc(),
                BunkStayV2.BunkStay.checked_in_at.desc(),
            )
        )
    summary = ", ".join(f"{r.guest_email}->{r.bunk_code}" for r in latest)
    print(f"latest stay per guest ({tr.rtts} RTT): {summary}")
    # => latest stay per guest (1 RTT): jumbo@savanna.org->T-204, pip@borneo.org->T-102

    # 2. Structured PostgresError fields expose exact SQLSTATE, table, constraint, and detail.
    try:
        await pool.execute(
            pg.insert(BunkStayV2.BunkStay).values(
                BunkStayV2.BunkStay(
                    guest_email="bram@tundra.org",
                    bunk_code="T-301",
                    stay_duration=timedelta(seconds=0),
                    checked_in_at=t2,
                    folio_ref="TUSK-004",
                )
            )
        )
    except pg.CheckViolationError as exc:
        print(f"error: sqlstate={exc.sqlstate} table={exc.table_name} ck={exc.constraint_name}")
        # => error: sqlstate=23514 table=bunk_stay ck=ck_leeolrcs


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
